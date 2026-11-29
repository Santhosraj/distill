"""People writing knowledge directly: a new unit, or a correction to an existing one.

A person's write is a change like any other. It cites its author as its source, records
``human:<name>`` as what produced it, and goes through the review gate: a reviewer's own write
applies at once; anyone else's waits for a reviewer (``lifecycle.human_edits_need_review``).

Access: a new unit may only be written for groups its author belongs to (or ``everyone``), so
nobody can plant knowledge into an audience they are not part of. An edit keeps the unit's
audience; moving knowledge between audiences is a different decision than correcting it.
"""

from __future__ import annotations

from collections.abc import Sequence

from ..app import App
from ..errors import ReviewError
from ..model import (
    ADMIN,
    EVERYONE,
    Change,
    ChangeStatus,
    Kind,
    KnowledgeUnit,
    Op,
    SourceRef,
    UnitStatus,
    new_id,
    utcnow,
)
from ..sleep.review import apply_change
from ..wake import acl as acl_mod
from ..wake.scrub import scrub


def is_reviewer(app: App, groups: Sequence[str]) -> bool:
    return ADMIN in groups or app.cfg.review.reviewer_group in groups


def _source(author: str, note: str | None) -> SourceRef:
    return SourceRef(uri=f"human:{author}", title=f"Written by {author}",
                     quote=(note or "").strip()[:400], timestamp=utcnow(), connector="human",
                     author=author)


def _submit(app: App, change: Change, author: str, groups: Sequence[str]) -> Change:
    change.needs_review = (app.cfg.lifecycle.human_edits_need_review
                           and not is_reviewer(app, groups))
    if change.needs_review:
        app.index.save_change(change)
        return change
    change.decided_by = author
    paths = apply_change(app, change)
    app.store.commit(f"{change.op.value} by {author}: {change.title} ({change.id})", paths)
    return change


def write_unit(
    app: App, *, author: str, groups: Sequence[str], title: str, body: str,
    kind: Kind = Kind.FACT, topics: Sequence[str] = (), acl: Sequence[str] = (EVERYONE,),
    owner: str | None = None, note: str | None = None,
) -> Change:
    title, body = title.strip(), scrub(body)[0].strip()
    if not title or not body:
        raise ReviewError("a unit needs a title and a body")
    acl = acl_mod.normalize(acl) or [EVERYONE]
    if ADMIN not in groups and not set(acl) <= {*groups, EVERYONE}:
        raise ReviewError(f"{author} can only write for groups they belong to "
                          f"({', '.join(sorted({*groups, EVERYONE}))})")
    unit = KnowledgeUnit(
        kind=kind, title=title, body=body,
        topics=[t.strip().lower() for t in topics if t.strip()][:5],
        sources=[_source(author, note)], confidence=0.9, acl=list(acl),
        owner=owner or author, generated_by=f"human:{author}",
        last_verified=utcnow(), verified_by=author,
    )
    change = Change(run_id=new_id("hw"), op=Op.ADD, unit=unit, confidence=0.9,
                    rationale=note or f"written by {author}")
    return _submit(app, change, author, groups)


def edit_unit(
    app: App, unit_id: str, *, author: str, groups: Sequence[str], body: str | None = None,
    title: str | None = None, topics: Sequence[str] | None = None, note: str | None = None,
) -> Change:
    cur = app.index.unit(unit_id)
    if cur is None or not acl_mod.visible(cur.acl, groups):
        raise ReviewError(f"no unit {unit_id}")
    if cur.kind == Kind.BRIEF:
        raise ReviewError(f"{unit_id} is a brief: briefs are rebuilt from units each sleep; "
                          "edit the units instead")
    if cur.status != UnitStatus.ACTIVE:
        raise ReviewError(f"{unit_id} is {cur.status.value}; only active units can be edited")
    new_body = scrub(body)[0].strip() if body is not None else cur.body
    new_title = title.strip() if title else cur.title
    if new_body == cur.body and new_title == cur.title and topics is None:
        raise ReviewError("nothing changed")
    now = utcnow()
    unit = cur.model_copy(update={
        "title": new_title, "body": new_body,
        "topics": [t.strip().lower() for t in topics if t.strip()][:5] if topics is not None
        else cur.topics,
        "sources": [*cur.sources, _source(author, note)],
        "version": cur.version + 1, "updated_at": now, "generated_by": f"human:{author}",
        "last_verified": now, "verified_by": author,
    })
    change = Change(run_id=new_id("hw"), op=Op.UPDATE, unit=unit, target_ids=[cur.id],
                    target_versions={cur.id: cur.version}, confidence=0.9,
                    rationale=note or f"edited by {author}")
    return _submit(app, change, author, groups)


def retire_unit(app: App, unit_id: str, *, author: str, groups: Sequence[str],
                note: str | None = None) -> Change:
    """Take a unit out of circulation (archive it; history keeps it). How a person undoes
    something the factory applied on its own. A reviewer's retirement applies at once."""
    cur = app.index.unit(unit_id)
    if cur is None or not acl_mod.visible(cur.acl, groups):
        raise ReviewError(f"no unit {unit_id}")
    if cur.status != UnitStatus.ACTIVE:
        raise ReviewError(f"{unit_id} is already {cur.status.value}")
    unit = cur.model_copy(update={"status": UnitStatus.ARCHIVED, "version": cur.version + 1,
                                  "updated_at": utcnow()})
    change = Change(run_id=new_id("hw"), op=Op.ARCHIVE, unit=unit, target_ids=[cur.id],
                    target_versions={cur.id: cur.version}, confidence=0.9,
                    rationale=note or f"retired by {author}")
    # Archiving always takes a reviewer, whatever lifecycle.human_edits_need_review says.
    change.needs_review = not is_reviewer(app, groups)
    if change.needs_review:
        app.index.save_change(change)
        return change
    change.decided_by = author
    paths = apply_change(app, change)
    app.store.commit(f"ARCHIVE by {author}: {cur.title} ({change.id})", paths)
    return change


def pending_by(app: App, author: str) -> list[Change]:
    return [c for c in app.index.changes(status=ChangeStatus.PENDING)
            if c.unit is not None and c.unit.generated_by == f"human:{author}"]
