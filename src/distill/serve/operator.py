"""Running the factory: the operations behind every operator surface.

The web app's Inbox and Review pages, the operator tools agents such as Claude Code and Codex
get over MCP (for reviewer keys), the built-in terminal agent and ``distill-agent``'s
commands all call these, so they behave identically: same access rules, same review gate,
same audit trail in git.

An :class:`Actor` is whoever acts: a name, the groups they read as, and whether they review.
Reads are filtered by the actor's groups; decisions need a reviewer.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Protocol

from ..app import App
from ..errors import DistillError
from ..model import (
    ADMIN,
    Change,
    ChangeStatus,
    Kind,
    Op,
    SignalKind,
    SignalStatus,
    utcnow,
)
from ..people.authoring import retire_unit
from ..people.lifecycle import owner_of, stale_units
from ..people.lifecycle import verify as verify_unit
from ..sleep.review import approve, reject
from ..wake.acl import visible


@dataclass
class Actor:
    name: str
    groups: list[str]
    reviewer: bool = False


class AutomationLike(Protocol):
    def status(self) -> dict[str, Any]: ...
    def request(self, job: str) -> None: ...


class NotAllowed(DistillError):
    pass


def actor_for(app: App, name: str, groups: list[str]) -> Actor:
    return Actor(name, list(groups), app.cfg.review.reviewer_group in groups or ADMIN in groups)


def _need_reviewer(actor: Actor) -> None:
    if not actor.reviewer:
        raise NotAllowed("only a reviewer can do that")


def change_visible(app: App, c: Change, groups: list[str]) -> bool:
    if c.unit is not None and not visible(c.unit.acl, groups):
        return False
    for t in c.target_ids:
        u = app.index.unit(t)
        if u is not None and not visible(u.acl, groups):
            return False
    return True


def _short_unit(u: Any) -> dict[str, Any] | None:
    if u is None:
        return None
    return {"id": u.id, "kind": u.kind.value, "title": u.title, "body": u.body,
            "topics": u.topics, "acl": u.acl, "status": u.status.value, "version": u.version,
            "sources": [{"title": s.title or s.uri, "uri": s.uri, "author": s.author,
                         "connector": s.connector,
                         "quote": s.quote[:240]} for s in u.sources[:3]]}


# -- reading ---------------------------------------------------------------------------------

def pending(app: App, actor: Actor) -> list[dict[str, Any]]:
    """Changes waiting for a person, oldest first, numbered for quick reference."""
    out = []
    items = [c for c in app.index.changes(status=ChangeStatus.PENDING)
             if c.needs_review and change_visible(app, c, actor.groups)]
    for n, c in enumerate(items, 1):
        u = c.unit
        src = u.sources[0] if u is not None and u.sources else None
        out.append({"n": n, "id": c.id, "op": c.op.value, "title": u.title if u else "",
                    "why": c.rationale, "confidence": round(c.confidence, 2),
                    "source": (f"{src.connector}: {src.title or src.uri}"
                               + (f" ({src.author})" if src.author else "")) if src else "",
                    "created": c.created_at.isoformat()})
    return out


def resolve_change(app: App, actor: Actor, ref: str) -> Change:
    """A change by id, or by its number in :func:`pending`."""
    ref = str(ref).strip().lstrip("#")
    if ref.isdigit():
        items = pending(app, actor)
        i = int(ref)
        if not 1 <= i <= len(items):
            raise DistillError(f"there is no pending change #{i} ({len(items)} waiting)")
        ref = items[i - 1]["id"]
    c = app.index.change(ref)
    if c is None or not change_visible(app, c, actor.groups):
        raise DistillError(f"no change {ref}")
    return c


def show_change(app: App, actor: Actor, ref: str) -> dict[str, Any]:
    """A change in full: what it proposes, what it would replace, and the evidence."""
    c = resolve_change(app, actor, ref)
    targets = [app.index.unit(t) for t in c.target_ids]
    return {"id": c.id, "op": c.op.value, "status": c.status.value, "why": c.rationale,
            "confidence": round(c.confidence, 2), "needs_review": c.needs_review,
            "proposed": _short_unit(c.unit),
            "current": [_short_unit(t) for t in targets if t is not None]}


def inbox(app: App, actor: Actor, automation: AutomationLike | None = None,
          unit_out: Any = _short_unit) -> dict[str, Any]:
    """Everything waiting for a person: decisions, reports, unanswered questions, stale
    knowledge, and what was applied automatically this week."""
    waiting = [c for c in app.index.changes(status=ChangeStatus.PENDING)
               if c.needs_review and change_visible(app, c, actor.groups)]
    sigs = [s for s in app.index.signals(SignalStatus.OPEN) if visible(s.acl, actor.groups)]
    week = utcnow() - timedelta(days=7)
    auto = [c for c in app.index.changes(status=ChangeStatus.APPLIED)
            if c.op != Op.NOOP and not c.needs_review and c.decided_by is None
            and c.unit is not None and c.unit.kind != Kind.BRIEF
            and c.decided_at is not None and c.decided_at >= week
            and change_visible(app, c, actor.groups)]
    by_op: dict[str, int] = {}
    for c in waiting:
        by_op[c.op.value] = by_op.get(c.op.value, 0) + 1
    return {
        "review": len(waiting),
        "review_by_op": by_op,
        "reports": [s.model_dump(mode="json") for s in sigs if s.kind != SignalKind.UNANSWERED],
        "gaps": [s.model_dump(mode="json") for s in sigs if s.kind == SignalKind.UNANSWERED],
        "stale": len(stale_units(app, actor.groups)),
        "automatic": [{"id": c.id, "op": c.op.value,
                       "at": c.decided_at.isoformat() if c.decided_at else None,
                       "rationale": c.rationale, "unit": unit_out(c.unit) if c.unit else None}
                      for c in sorted(auto, key=lambda c: c.decided_at or week,
                                      reverse=True)[:40]],
        "auto": automation.status() if automation else {"enabled": False},
    }


def factory_status(app: App, automation: AutomationLike | None = None) -> dict[str, Any]:
    from ..eval.metrics import collect

    m = collect(app)
    return {"org": app.cfg.org, "units": m.get("units_by_status"),
            "buffer": m.get("buffer_chunks"), "review_queue": m.get("review_queue"),
            "last_retention_check": m.get("last_rehearsal"),
            "recent_sleeps": m.get("recent_runs", [])[:5],
            "automation": automation.status() if automation else {"enabled": False}}


def list_keys(app: App, actor: Actor) -> list[dict[str, Any]]:
    _need_reviewer(actor)
    return [*({"name": k.name, "groups": k.groups, "source": "config"}
              for k in app.cfg.serve.api_keys),
            *(r.public() for r in app.keys.all() if r.active)]


# -- deciding --------------------------------------------------------------------------------

def approve_change(app: App, actor: Actor, ref: str, note: str | None = None,
                   body: str | None = None) -> dict[str, Any]:
    _need_reviewer(actor)
    c = resolve_change(app, actor, ref)
    done = approve(app, c.id, actor.name, body=body, note=note)
    return {"id": done.id, "status": done.status.value, "op": done.op.value,
            "title": done.unit.title if done.unit else ""}


def reject_change(app: App, actor: Actor, ref: str, note: str | None = None
                  ) -> dict[str, Any]:
    _need_reviewer(actor)
    c = resolve_change(app, actor, ref)
    done = reject(app, c.id, actor.name, note)
    return {"id": done.id, "status": done.status.value, "op": done.op.value,
            "title": done.unit.title if done.unit else ""}


def retire(app: App, actor: Actor, unit_id: str, note: str | None = None) -> dict[str, Any]:
    c = retire_unit(app, unit_id, author=actor.name, groups=actor.groups, note=note)
    return {"id": c.id, "status": c.status.value,
            "result": "retired" if c.status == ChangeStatus.APPLIED else "sent for review"}


def verify(app: App, actor: Actor, unit_id: str, note: str | None = None) -> dict[str, Any]:
    u = app.index.unit(unit_id)
    if u is None or not visible(u.acl, actor.groups):
        raise DistillError(f"no unit {unit_id}")
    if not actor.reviewer and owner_of(app, u) not in {actor.name, *actor.groups}:
        raise NotAllowed("only the unit's owner or a reviewer can confirm it")
    v = verify_unit(app, unit_id, by=actor.name, groups=actor.groups, note=note)
    return {"id": v.id, "title": v.title, "last_verified": str(v.last_verified)}


def dismiss(app: App, actor: Actor, signal_id: str) -> dict[str, Any]:
    _need_reviewer(actor)
    s = next((s for s in app.index.signals(None) if s.id == signal_id), None)
    if s is None or not visible(s.acl, actor.groups):
        raise DistillError(f"no report {signal_id}")
    app.index.set_signal_status(signal_id, SignalStatus.DISMISSED)
    return {"id": signal_id, "status": "dismissed"}


def issue_key(app: App, actor: Actor, name: str, groups: list[str] | None = None,
              note: str = "") -> dict[str, Any]:
    _need_reviewer(actor)
    if any(k.name == name for k in app.cfg.serve.api_keys):
        raise DistillError(f"{name!r} is configured in serve.api_keys")
    rec, secret = app.keys.add(name, groups or ["everyone"], by=actor.name,
                               by_groups=actor.groups, note=note)
    return {**rec.public(), "key": secret}


def revoke_key(app: App, actor: Actor, name: str) -> dict[str, Any]:
    _need_reviewer(actor)
    return app.keys.revoke(name).public()


def run_now(actor: Actor, job: str, automation: AutomationLike | None) -> dict[str, Any]:
    _need_reviewer(actor)
    if job not in ("ingest", "sleep"):
        raise DistillError("job is ingest or sleep")
    if automation is None:
        raise DistillError("the factory is not running its schedule here; use `distill "
                           f"{job}` on the server")
    automation.request(job)
    return {"job": job, "status": "requested"}
