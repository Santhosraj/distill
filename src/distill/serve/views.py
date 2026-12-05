"""Read-only views for people: the knowledge graph, a unit's trace, and agent sessions.

Everything is filtered by the reader's groups, like every other read: a node, edge, session
or step a reader could not otherwise see never appears.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

from ..app import App
from ..model import Kind, UnitStatus
from ..people.lifecycle import is_stale, owner_of
from ..wake.acl import visible
from ..wake.traces import TRACE_CONNECTOR

MAX_UNITS = 400


def _utc(iso: str | None) -> str | None:
    """A timestamp in UTC ISO form, so events from git and from the index sort together."""
    from datetime import UTC, datetime

    if not iso:
        return iso
    try:
        d = datetime.fromisoformat(iso)
    except ValueError:
        return iso
    return (d if d.tzinfo else d.replace(tzinfo=UTC)).astimezone(UTC).isoformat()


def _who(s: str | None) -> str | None:
    if not s:
        return None
    s = s.removeprefix("human:").strip()
    return s or None


def graph(app: App, groups: Sequence[str]) -> dict[str, Any]:
    """Units, topics, sources and people as nodes; what links them as edges."""
    units = [u for u in app.index.units(statuses=[UnitStatus.ACTIVE])
             if u.kind != Kind.BRIEF and visible(u.acl, groups)][:MAX_UNITS]
    demand = app.index.demand()
    nodes: dict[str, dict[str, Any]] = {}
    edges: list[dict[str, str]] = []

    def node(nid: str, **attrs: Any) -> None:
        if nid not in nodes:
            nodes[nid] = {"id": nid, **attrs}
        else:
            nodes[nid]["weight"] = nodes[nid].get("weight", 1) + 1

    for u in units:
        node(u.id, type="unit", label=u.title, kind=u.kind.value, stale=is_stale(app, u),
             uses=round(demand.get(u.id, 0.0), 1), weight=1)
        for t in u.topics:
            node(f"topic:{t}", type="topic", label=t, weight=1)
            edges.append({"source": u.id, "target": f"topic:{t}", "kind": "about"})
        seen_src: set[str] = set()
        for s in u.sources:
            key = s.doc_id or s.uri
            if not key or key in seen_src or s.connector == "unit":
                continue
            seen_src.add(key)
            sid = f"source:{key}"
            node(sid, type="source", label=s.title or s.uri, connector=s.connector, weight=1)
            edges.append({"source": u.id, "target": sid, "kind": "cites"})
            author = _who(s.author)
            if author:
                node(f"person:{author}", type="person", label=author, weight=1)
                edges.append({"source": sid, "target": f"person:{author}", "kind": "written by"})
        owner = _who(owner_of(app, u))
        if owner:
            node(f"person:{owner}", type="person", label=owner, weight=1)
            edges.append({"source": u.id, "target": f"person:{owner}", "kind": "owned by"})
    ids = {u.id for u in units}
    for u in units:
        for old in u.supersedes:
            if old in ids:
                edges.append({"source": u.id, "target": old, "kind": "replaces"})
    unique = {(e["source"], e["target"], e["kind"]): e for e in edges}
    return {"nodes": list(nodes.values()), "edges": list(unique.values()),
            "counts": {t: sum(1 for n in nodes.values() if n["type"] == t)
                       for t in ("unit", "topic", "source", "person")}}


def unit_trace(app: App, unit_id: str, groups: Sequence[str]) -> dict[str, Any] | None:
    """How one unit came to be and how it is used: sources read, the curator's decisions,
    reviews, versions, and agents' use -- as one timeline, oldest first."""
    u = app.index.unit(unit_id)
    if u is None or not visible(u.acl, groups):
        return None
    events: list[dict[str, Any]] = []
    doc_ids = sorted({s.doc_id for s in u.sources if s.doc_id})
    docs: dict[str, Any] = {}
    if doc_ids:
        marks = ",".join("?" * len(doc_ids))   # placeholders only; values are bound
        docs = {r["id"]: r for r in app.index._q(
            f"SELECT id, ingested_at FROM documents WHERE id IN ({marks})",  # noqa: S608
            doc_ids)}
    for s in u.sources:
        d = docs.get(s.doc_id or "")
        events.append({
            "at": (d["ingested_at"] if d else None) or (s.timestamp.isoformat()
                                                        if s.timestamp else None),
            "stage": "read", "title": f"Read {s.title or s.uri}",
            "detail": s.quote, "by": _who(s.author), "connector": s.connector})
    related = [c for c in app.index.changes()
               if (c.unit is not None and c.unit.id == unit_id) or unit_id in c.target_ids]
    runs = {r["id"]: r for r in app.index.runs(200)}
    for c in related:
        run = runs.get(c.run_id)
        events.append({
            "at": c.created_at.isoformat(), "stage": "proposed",
            "title": f"{c.op.value.title()} proposed" + (f" by sleep {c.run_id}" if run else
                                                         " by a person"),
            "detail": c.rationale, "confidence": round(c.confidence, 2),
            "by": c.unit.generated_by if c.unit else None,
            "held": c.needs_review})
        if c.decided_at is not None and c.status.value in ("applied", "rejected", "stale"):
            events.append({
                "at": c.decided_at.isoformat(),
                "stage": "decided" if c.decided_by else "applied",
                "title": (f"{'Approved' if c.status.value == 'applied' else 'Rejected'} by "
                          f"{c.decided_by}") if c.decided_by else "Applied automatically",
                "detail": c.note or "", "by": c.decided_by})
    for commit in app.store.history(u):
        events.append({"at": _utc(commit.get("at") or commit["date"]), "stage": "version",
                       "title": commit["message"], "detail": commit["commit"]})
    hits = app.index._q(
        "SELECT caller, how, COUNT(*) AS n, MIN(ts) AS first, MAX(ts) AS last FROM hits "
        "WHERE unit_id=? GROUP BY caller, how ORDER BY last DESC", (unit_id,))
    usage = [{"by": r["caller"], "how": r["how"], "n": int(r["n"]), "first": r["first"],
              "last": r["last"]} for r in hits]
    if usage:
        events.append({"at": min(x["first"] for x in usage), "stage": "used",
                       "title": "First used by " + usage[-1]["by"], "detail": ""})
    for e in events:
        e["at"] = _utc(e.get("at"))
    # Git keeps whole seconds; within one second, the pipeline's own order decides.
    order = {"read": 0, "proposed": 1, "applied": 2, "decided": 2, "version": 3, "used": 4}
    events.sort(key=lambda e: (str(e.get("at") or "")[:19], order.get(e["stage"], 9)))
    return {"unit": {"id": u.id, "title": u.title, "kind": u.kind.value, "version": u.version},
            "events": events, "usage": usage}


def sessions(app: App, groups: Sequence[str], limit: int = 100) -> list[dict[str, Any]]:
    """Agent sessions handed to the curator, newest first, with what each one led to."""
    rows = app.index._q(
        "SELECT id, uri, title, author, ingested_at, acl, metadata, deleted FROM documents "
        "WHERE connector=? ORDER BY ingested_at DESC LIMIT ?", (TRACE_CONNECTOR, limit))
    by_doc: dict[str, list[dict[str, Any]]] = {}
    for c in app.index.changes():
        if c.unit is None:
            continue
        for s in c.unit.sources:
            if s.connector == TRACE_CONNECTOR and s.doc_id:
                by_doc.setdefault(s.doc_id, []).append({
                    "change": c.id, "op": c.op.value, "status": c.status.value,
                    "title": c.unit.title, "unit": c.unit.id})
    out = []
    for r in rows:
        if not visible(json.loads(r["acl"]), groups):
            continue
        chunks: dict[str, int] = {
            str(x["status"]): int(x["n"]) for x in app.index._q(
                "SELECT status, COUNT(*) AS n FROM chunks WHERE doc_id=? GROUP BY status",
                (r["id"],))}
        meta = json.loads(r["metadata"] or "{}")
        out.append({"id": r["id"], "title": r["title"], "agent": r["author"],
                    "session": meta.get("session"), "received": r["ingested_at"],
                    "status": ("read" if chunks.get("consolidated") and not chunks.get("pending")
                               else "waiting for the next sleep" if chunks.get("pending")
                               else "removed" if r["deleted"] else "read"),
                    "learned": by_doc.get(r["id"], [])})
    return out
