"""What the organization learned, changed its mind about, and still doesn't know -- for people.

The digest is how knowledge reaches people who never query it: a periodic summary of new and
updated knowledge, what was superseded (the world changed), what waits for a reviewer, what
has gone stale and whose it is, and the open gaps. It is built per reader: only units and
signals the reader may see are mentioned. Questions people asked are reported as counts
only -- the answer log has no access list, and a question can reveal as much as an answer.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from ..app import App
from ..model import Change, ChangeStatus, Kind, Op, SignalStatus, utcnow
from ..wake.acl import visible
from .lifecycle import StaleItem, stale_units


@dataclass
class Digest:
    since: datetime
    until: datetime
    added: list[Change] = field(default_factory=list)
    updated: list[Change] = field(default_factory=list)
    superseded: list[tuple[str, Change]] = field(default_factory=list)
    """(old title, change that replaced it)."""
    pending: list[Change] = field(default_factory=list)
    contradictions: list[Change] = field(default_factory=list)
    stale: list[StaleItem] = field(default_factory=list)
    gaps: list[str] = field(default_factory=list)
    questions: int = 0
    answered_rate: float | None = None
    producers: Counter[str] = field(default_factory=Counter)
    """Who or what produced this period's knowledge: models and people."""

    def to_markdown(self, org: str) -> str:
        days = max(1, round((self.until - self.since).total_seconds() / 86400))
        out = [f"# {org} knowledge digest", "",
               f"{self.since:%Y-%m-%d} to {self.until:%Y-%m-%d} ({days} days)", ""]

        def section(title: str, lines: list[str], empty: str | None = None) -> None:
            if lines or empty:
                out.extend([f"## {title}", "", *(lines or [empty or ""]), ""])

        section("What changed", [
            f"- **{c.title}** replaces *{old}*" + (f" -- {c.decided_by} approved" if
                                                   c.decided_by else "")
            for old, c in self.superseded])
        section("New knowledge", [f"- {c.title} ({c.unit.kind.value if c.unit else ''})"
                                  for c in self.added], "Nothing new this period.")
        section("Updated", [f"- {c.title}" for c in self.updated])
        section("Waiting for a reviewer", [
            f"- {c.op.value}: {c.title}" + (" (contradiction)" if c.op == Op.CONTRADICT else "")
            for c in self.pending[:15]] + ([f"- ... and {len(self.pending) - 15} more"]
                                          if len(self.pending) > 15 else []))
        section("Needs re-confirming", [
            f"- {s.unit.title} -- owner {s.owner or 'unassigned'}, last confirmed "
            f"{s.fresh_since:%Y-%m-%d}" for s in self.stale[:15]])
        section("Open questions nobody could answer", [f"- {g}" for g in self.gaps[:15]])
        if self.questions:
            rate = f", {self.answered_rate:.0%} answered" if self.answered_rate is not None else ""
            out += ["## Use", "", f"{self.questions} questions asked{rate}.", ""]
        if self.producers:
            made = ", ".join(f"{n} by {who}" for who, n in self.producers.most_common())
            out += ["## Produced by", "", made + ".", ""]
        return "\n".join(out).rstrip() + "\n"


def _when(c: Change) -> datetime:
    return c.decided_at or c.created_at


def build_digest(app: App, groups: Sequence[str], days: int = 7,
                 now: datetime | None = None) -> Digest:
    until = now or utcnow()
    since = until - timedelta(days=days)
    d = Digest(since=since, until=until)

    def mine(c: Change) -> bool:
        return c.unit is not None and visible(c.unit.acl, groups)

    for c in app.index.changes(status=ChangeStatus.APPLIED):
        if not mine(c) or _when(c) < since or (c.unit and c.unit.kind == Kind.BRIEF):
            continue
        if c.op == Op.ADD and c.unit is not None and c.unit.status == "active":
            d.added.append(c)
        elif c.op in (Op.MERGE, Op.UPDATE):
            d.updated.append(c)
        elif c.op in (Op.SUPERSEDE, Op.CONTRADICT):
            olds = [app.index.unit(t) for t in c.target_ids]
            d.superseded += [(o.title, c) for o in olds if o is not None]
        if c.unit is not None and c.unit.generated_by:
            d.producers[c.unit.generated_by] += 1
    for c in app.index.changes(status=ChangeStatus.PENDING):
        if mine(c):
            d.pending.append(c)
            if c.op == Op.CONTRADICT:
                d.contradictions.append(c)
    d.stale = stale_units(app, groups, now=until)
    d.gaps = [s.text for s in app.index.signals(SignalStatus.OPEN)
              if visible(s.acl, groups) and not s.suggested_update]
    use = app.index.answer_summary(since)
    d.questions = int(use.get("n") or 0)
    d.answered_rate = use.get("answered_rate")
    return d
