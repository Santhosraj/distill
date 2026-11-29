"""Exports: Agent Skills folders for procedures, an Open Knowledge Format bundle, and JSON
Lines for everything.

The skills export writes one folder per active procedure with a ``SKILL.md`` (YAML front
matter ``name`` and ``description``, then the steps and their sources) -- the layout Claude
Code, Deep Agents and other skill-aware agents load directly. Only units readable by
``everyone`` are exported unless ``groups`` says otherwise: an export is a copy that leaves
distill's access control behind.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

import yaml

from .app import App
from .model import EVERYONE, Change, ChangeStatus, Kind, KnowledgeUnit, UnitStatus
from .wake.acl import visible


def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:60] or "skill"


def export_skills(app: App, out: Path, groups: Sequence[str] = (EVERYONE,)) -> int:
    out.mkdir(parents=True, exist_ok=True)
    n = 0
    for u in app.index.units(kinds=[Kind.PROCEDURE.value]):
        if not visible(u.acl, groups):
            continue
        d = out / _slug(u.title)
        d.mkdir(exist_ok=True)
        front = yaml.safe_dump({
            "name": _slug(u.title),
            "description": f"{u.title}. Use when someone needs to: {u.title.lower()}.",
        }, sort_keys=False)
        sources = "\n".join(f"- {s.title or s.uri} ({s.uri})" for s in u.sources)
        (d / "SKILL.md").write_text(
            f"---\n{front}---\n\n# {u.title}\n\n{u.body}\n\n## Sources\n\n{sources}\n\n"
            f"_Exported from distill unit {u.id} v{u.version}._\n",
            encoding="utf-8",
        )
        n += 1
    return n


def export_jsonl(app: App, out: Path, include_history: bool = False,
                 groups: Sequence[str] = (EVERYONE,)) -> int:
    statuses = None if include_history else [UnitStatus.ACTIVE]
    n = 0
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8") as f:
        for u in app.index.units(statuses=statuses):
            if visible(u.acl, groups):
                f.write(json.dumps(u.model_dump(mode="json"), ensure_ascii=False) + "\n")
                n += 1
    return n


# -- Open Knowledge Format -----------------------------------------------------------------------

OKF_VERSION = "0.3"
_OKF_TYPES = {
    Kind.FACT: ("Fact", "facts"),
    Kind.PROCEDURE: ("Playbook", "playbooks"),
    Kind.DATA_ACCESS: ("Data Access Guide", "data-access"),
    Kind.DECISION: ("Decision", "decisions"),
    Kind.GLOSSARY: ("Glossary Term", "glossary"),
    Kind.BRIEF: ("Topic Brief", "briefs"),
}
_OKF_STATUS = {UnitStatus.ACTIVE: "stable", UnitStatus.DRAFT: "draft",
               UnitStatus.SUPERSEDED: "deprecated", UnitStatus.ARCHIVED: "deprecated"}


def _iso(d: datetime | None) -> str | None:
    return d.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ") if d is not None else None


def _description(body: str) -> str:
    text = " ".join(line.strip("#-*> ").strip() for line in body.splitlines() if line.strip())
    first = re.split(r"(?<=[.!?])\s", text, maxsplit=1)[0]
    return first[:200]


def _okf_concept(u: KnowledgeUnit, paths: dict[str, str],
                 reviews: list[Change]) -> str:
    okf_type, _ = _OKF_TYPES[u.kind]
    front: dict[str, object] = {
        "type": okf_type,
        "title": u.title,
        "description": _description(u.body),
    }
    if u.topics:
        front["tags"] = list(u.topics)
    front["status"] = _OKF_STATUS[u.status]
    if u.superseded_by and u.superseded_by in paths:
        front["superseded_by"] = "/" + paths[u.superseded_by]
    producer = u.generated_by or "distill"
    front["generated"] = {"by": producer if producer.startswith("human:")
                          else f"distill ({producer})", "at": _iso(u.updated_at)}
    verified = [{"by": f"human:{c.decided_by}", "at": _iso(c.decided_at)}
                for c in reviews if c.decided_by and c.decided_at]
    if u.verified_by and u.last_verified and not any(
            v["by"] == f"human:{u.verified_by}" and v["at"] == _iso(u.last_verified)
            for v in verified):
        verified.append({"by": f"human:{u.verified_by}", "at": _iso(u.last_verified)})
    if verified:
        front["verified"] = verified
    if u.sources:
        front["sources"] = [
            {k: v for k, v in {"id": f"s{i}", "resource": s.uri, "title": s.title,
                               "last_modified": _iso(s.timestamp)}.items() if v}
            for i, s in enumerate(u.sources, 1)
        ]
    front.update({
        "x-distill-id": u.id, "x-distill-version": u.version,
        "x-distill-confidence": round(u.confidence, 2), "x-distill-acl": list(u.acl),
    })
    if u.entities:
        front["x-distill-entities"] = list(u.entities)
    if u.supersedes:
        front["x-distill-supersedes"] = ["/" + paths[s] for s in u.supersedes if s in paths]
    body = f"# {u.title}\n\n{u.body.strip()}\n"
    if u.sources:
        refs = " ".join(f"[^s{i}]" for i in range(1, len(u.sources) + 1))
        notes = "\n".join(
            f"[^s{i}]: {s.title or s.uri}" + (f' -- "{s.quote.strip()}"' if s.quote else "")
            for i, s in enumerate(u.sources, 1))
        body += f"\nSources: {refs}\n\n{notes}\n"
    return "---\n" + yaml.safe_dump(front, sort_keys=False, allow_unicode=True) + "---\n\n" + body


def export_okf(app: App, out: Path, include_history: bool = False,
               groups: Sequence[str] = (EVERYONE,)) -> int:
    """Write an Open Knowledge Format v0.3 bundle: one Markdown concept per unit, filed by
    kind, with a root ``index.md`` (bundle metadata and a listing) and ``log.md`` (the
    knowledge repository's history).

    distill's fields map onto OKF's: kind -> ``type``, topics -> ``tags``, status ->
    ``stable``/``draft``/``deprecated``, sources -> ``sources`` with footnote attribution,
    human approvals -> ``verified`` events by ``human:<reviewer>``. Units that were applied
    without a reviewer carry no ``verified`` event, so OKF readers see them as unverified --
    which is what they are. The rest goes in ``x-distill-*`` keys."""
    statuses = None if include_history else [UnitStatus.ACTIVE]
    units = [u for u in app.index.units(statuses=statuses) if visible(u.acl, groups)]
    paths: dict[str, str] = {}
    taken: set[str] = set()
    for u in sorted(units, key=lambda u: (u.kind.value, u.title.lower(), u.id)):
        folder = _OKF_TYPES[u.kind][1]
        name = f"{folder}/{_slug(u.title)}.md"
        if name in taken:
            name = f"{folder}/{_slug(u.title)}-{u.id.split('_')[-1]}.md"
        taken.add(name)
        paths[u.id] = name
    reviews: dict[str, list[Change]] = {}
    for c in app.index.changes(status=ChangeStatus.APPLIED):
        if c.unit is not None and c.decided_by:
            reviews.setdefault(c.unit.id, []).append(c)
    out.mkdir(parents=True, exist_ok=True)
    for u in units:
        p = out / paths[u.id]
        p.parent.mkdir(parents=True, exist_ok=True)
        mine = [c for c in reviews.get(u.id, [])
                if c.unit is not None and c.unit.version == u.version]
        p.write_text(_okf_concept(u, paths, mine), encoding="utf-8")

    index_front = yaml.safe_dump({
        "okf_version": OKF_VERSION, "title": f"{app.cfg.org} knowledge",
        "description": f"Curated knowledge of {app.cfg.org}, exported by distill.",
    }, sort_keys=False, allow_unicode=True)
    listing: list[str] = []
    for kind, (okf_type, _folder) in _OKF_TYPES.items():
        mine_units = sorted((u for u in units if u.kind == kind), key=lambda u: u.title.lower())
        if not mine_units:
            continue
        listing.append(f"\n## {okf_type}s\n")
        listing += [f"- [{u.title}]({paths[u.id]})" + ("" if u.status == UnitStatus.ACTIVE
                                                       else f" ({u.status.value})")
                    for u in mine_units]
    (out / "index.md").write_text(
        f"---\n{index_front}---\n\n# {app.cfg.org} knowledge\n" + "\n".join(listing) + "\n",
        encoding="utf-8")
    history = app.store.log(200)
    if history:
        (out / "log.md").write_text("# Change log\n\n" + "\n".join(f"- {h}" for h in history)
                                    + "\n", encoding="utf-8")
    return len(units)
