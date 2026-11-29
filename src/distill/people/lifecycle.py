"""Ownership and freshness: knowledge rots unless someone stands behind it.

Every unit has an *owner* -- set explicitly, inherited from its topic (``lifecycle.topic_owners``)
or, failing both, the person who wrote most of its sources. A unit is *fresh since* the last
time anything corroborated it: a person verifying it, or new material restating it (which the
curator merges in as a source). Past its kind's review interval it is *due*, and shows up in
its owner's stale queue, the digest, and -- as a caveat -- in answers that rely on it.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from ..app import App
from ..errors import ReviewError
from ..model import Kind, KnowledgeUnit, UnitStatus, utcnow
from ..wake.acl import visible

_MACHINE_SOURCES = {"unit", "signal"}


def review_interval(app: App, unit: KnowledgeUnit) -> int | None:
    if unit.review_every_days is not None:
        return unit.review_every_days or None
    table = app.cfg.lifecycle.review_every_days
    return table.get(unit.kind.value, table.get("default"))


def fresh_since(unit: KnowledgeUnit) -> datetime:
    """When the unit was last corroborated: verified by a person, or restated by a source."""
    dates = [unit.created_at]
    if unit.last_verified is not None:
        dates.append(unit.last_verified)
    dates += [s.timestamp for s in unit.sources
              if s.timestamp is not None and s.connector not in _MACHINE_SOURCES]
    return max(dates)


def due_at(app: App, unit: KnowledgeUnit) -> datetime | None:
    days = review_interval(app, unit)
    return fresh_since(unit) + timedelta(days=days) if days else None


def is_stale(app: App, unit: KnowledgeUnit, now: datetime | None = None) -> bool:
    due = due_at(app, unit)
    return due is not None and due <= (now or utcnow())


def owner_of(app: App, unit: KnowledgeUnit) -> str | None:
    if unit.owner:
        return unit.owner
    for t in unit.topics:
        if t in app.cfg.lifecycle.topic_owners:
            return app.cfg.lifecycle.topic_owners[t]
    authors = Counter(s.author for s in unit.sources
                      if s.author and s.connector not in _MACHINE_SOURCES)
    return authors.most_common(1)[0][0] if authors else None


@dataclass
class StaleItem:
    unit: KnowledgeUnit
    owner: str | None
    fresh_since: datetime
    overdue_days: int


def stale_units(app: App, groups: Sequence[str], *, owner: str | None = None,
                now: datetime | None = None) -> list[StaleItem]:
    now = now or utcnow()
    out: list[StaleItem] = []
    for u in app.index.units(statuses=[UnitStatus.ACTIVE]):
        if u.kind == Kind.BRIEF or not visible(u.acl, groups):
            continue
        due = due_at(app, u)
        if due is None or due > now:
            continue
        who = owner_of(app, u)
        if owner is not None and who != owner:
            continue
        out.append(StaleItem(u, who, fresh_since(u), (now - due).days))
    return sorted(out, key=lambda s: -s.overdue_days)


def _update(app: App, unit_id: str, groups: Sequence[str], message: str,
            **changes: object) -> KnowledgeUnit:
    cur = app.index.unit(unit_id)
    if cur is None or not visible(cur.acl, groups):
        raise ReviewError(f"no unit {unit_id}")
    if cur.status != UnitStatus.ACTIVE:
        raise ReviewError(f"{unit_id} is {cur.status.value}")
    # Stewardship is metadata: it does not make a new version of the knowledge itself.
    unit = cur.model_copy(update=changes)
    path = app.save_unit(unit)
    app.store.commit(f"{message}: {unit.title} ({unit.id})", [path])
    return unit


def verify(app: App, unit_id: str, *, by: str, groups: Sequence[str],
           note: str | None = None) -> KnowledgeUnit:
    """A person confirms the unit is still true as written."""
    return _update(app, unit_id, groups, f"Verified by {by}" + (f" ({note})" if note else ""),
                   last_verified=utcnow(), verified_by=by)


def set_owner(app: App, unit_id: str, owner: str, *, by: str,
              groups: Sequence[str]) -> KnowledgeUnit:
    return _update(app, unit_id, groups, f"Owner set to {owner} by {by}", owner=owner)
