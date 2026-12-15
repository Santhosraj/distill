"""Sleep stage 4 -- the review gate, and applying, approving and rejecting changes.

Low-risk changes (by default: ADD and MERGE above a confidence bar, from material rather than
from a flag) apply automatically. Everything that alters or retires what the organization
currently believes -- SUPERSEDE, CONTRADICT, ARCHIVE -- waits for a person, as does anything
proposed while a retention regression is open.

Every change pins the versions of the units it was decided against. Applying it after one of
them moved on is refused as *stale*: the decision was made about a unit that no longer
exists in that form, and silently applying it would clobber the newer one.
"""

from __future__ import annotations

from pathlib import Path

import structlog

from ..app import App
from ..errors import ReviewError
from ..model import (
    Change,
    ChangeStatus,
    KnowledgeUnit,
    Op,
    SignalStatus,
    UnitStatus,
    utcnow,
)
from ..wake.traces import TRACE_CONNECTOR

log = structlog.get_logger(__name__)

ALWAYS_REVIEW = {Op.SUPERSEDE, Op.CONTRADICT, Op.ARCHIVE}


class StaleChange(ReviewError):
    pass


def needs_review(app: App, change: Change, regression_open: bool) -> bool:
    if change.op == Op.NOOP:
        return False
    cfg = app.cfg.review
    return (
        change.op in ALWAYS_REVIEW
        or change.signal_id is not None
        or change.quarantine
        or bool(change.unverified)
        or change.depends_on is not None
        or regression_open
        or change.op not in cfg.auto_apply_ops
        or change.confidence < cfg.min_confidence
        or (change.unit is not None and change.unit.kind in cfg.review_kinds)
        or (cfg.traces_need_review and change.unit is not None
            and any(s.connector == TRACE_CONNECTOR for s in change.unit.sources))
    )


def _check_versions(app: App, change: Change) -> None:
    for uid, version in change.target_versions.items():
        cur = app.index.unit(uid)
        if cur is None:
            raise StaleChange(f"{change.id}: target {uid} no longer exists")
        if cur.version != version:
            raise StaleChange(
                f"{change.id}: target {uid} is at version {cur.version}, the change was "
                f"decided against version {version}"
            )
        if change.op != Op.ARCHIVE and cur.status != UnitStatus.ACTIVE:
            raise StaleChange(f"{change.id}: target {uid} is {cur.status.value}")


def apply_change(app: App, change: Change) -> list[Path]:
    """Write a change to the store and index. Does not commit."""
    if change.status != ChangeStatus.PENDING:
        raise ReviewError(f"{change.id} is {change.status.value}, not pending")
    paths: list[Path] = []
    now = utcnow()
    u = change.unit
    if change.op != Op.NOOP:
        _check_versions(app, change)
    if u is None:
        if change.op != Op.NOOP:
            raise ReviewError(f"{change.id}: {change.op.value} carries no unit")
    elif change.op in (Op.ADD, Op.MERGE, Op.UPDATE, Op.ARCHIVE):
        paths.append(app.save_unit(u))
        if change.op in (Op.MERGE, Op.UPDATE, Op.ARCHIVE):
            app.index.deactivate_probes(u.id)
    elif change.op in (Op.SUPERSEDE, Op.CONTRADICT):
        new = u.model_copy(update={"status": UnitStatus.ACTIVE,
                                   "supersedes": list(change.target_ids), "updated_at": now})
        paths.append(app.save_unit(new))
        for tid in change.target_ids:
            old = app.index.unit(tid)
            if old is None:
                continue
            retired = old.model_copy(update={
                "status": UnitStatus.SUPERSEDED, "superseded_by": new.id,
                "version": old.version + 1, "updated_at": now})
            paths.append(app.save_unit(retired))
            app.index.deactivate_probes(tid)
    change.status = ChangeStatus.APPLIED
    change.decided_at = now
    app.index.save_change(change)
    if change.signal_id:
        app.index.set_signal_status(change.signal_id, SignalStatus.CONSUMED)
    return paths


def approve(app: App, change_id: str, by: str, *, body: str | None = None,
            title: str | None = None, note: str | None = None) -> Change:
    change = app.index.change(change_id)
    if change is None:
        raise ReviewError(f"no change {change_id}")
    if change.status != ChangeStatus.PENDING:
        raise ReviewError(f"{change_id} is already {change.status.value}")
    if change.depends_on:
        parent = app.index.change(change.depends_on)
        if parent is None or parent.status != ChangeStatus.APPLIED:
            raise ReviewError(
                f"{change_id} builds on {change.depends_on}, which is not applied yet; "
                "review that one first"
            )
    if change.unit is not None and (body or title):
        change.unit = change.unit.model_copy(update={
            "body": body.strip() if body else change.unit.body,
            "title": title.strip() if title else change.unit.title,
        })
    change.decided_by = by
    change.note = note
    try:
        paths = apply_change(app, change)
    except StaleChange as e:
        change.status = ChangeStatus.STALE
        change.note = str(e)
        change.decided_at = utcnow()
        app.index.save_change(change)
        raise
    app.store.commit(
        f"Approve {change.op.value}: {change.title} ({change.id})\n\nApproved by {by}."
        + (f"\n\n{note}" if note else ""),
        paths,
    )
    return change


def reject(app: App, change_id: str, by: str, note: str | None = None) -> Change:
    change = app.index.change(change_id)
    if change is None:
        raise ReviewError(f"no change {change_id}")
    if change.status != ChangeStatus.PENDING:
        raise ReviewError(f"{change_id} is already {change.status.value}")
    change.status = ChangeStatus.REJECTED
    change.decided_by = by
    change.decided_at = utcnow()
    change.note = note
    app.index.save_change(change)
    if change.signal_id:
        app.index.set_signal_status(change.signal_id, SignalStatus.DISMISSED)
    for child in app.index.dependents(change_id):
        child.status = ChangeStatus.STALE
        child.note = f"depends on rejected change {change_id}"
        child.decided_at = utcnow()
        app.index.save_change(child)
    return change


def describe(app: App, change: Change) -> dict[str, object]:
    """A reviewer-facing view: the proposal next to what it would replace."""
    targets: list[KnowledgeUnit] = [
        u for u in (app.index.unit(t) for t in change.target_ids) if u is not None
    ]
    return {
        "change": change,
        "targets": targets,
        "depends_on": app.index.change(change.depends_on) if change.depends_on else None,
    }
