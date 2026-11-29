"""Who knows about this? -- the people behind the knowledge, found from the knowledge itself.

The factory sees who wrote the material its units cite, who owns and verifies units, who
reviews changes to them and who flags problems with them. Searching the units relevant to a
question and weighing those roles gives a ranked list of people to ask -- useful when the
answer is not written down yet, and for routing a knowledge gap to someone who can close it.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field

from ..app import App
from ..model import ChangeStatus, Kind
from ..store.search import search_units
from .lifecycle import owner_of

# How much each kind of involvement says about what someone knows.
WEIGHTS = {"owns": 3.0, "wrote": 2.0, "verified": 1.5, "reviewed": 1.0, "flagged": 0.5}
_NOT_PEOPLE = {"anonymous", "agent", "mcp", ""}


@dataclass
class Expert:
    name: str
    score: float = 0.0
    roles: dict[str, int] = field(default_factory=dict)
    units: list[str] = field(default_factory=list)
    """Titles of the units that make this person relevant."""


def find_experts(app: App, query: str, groups: Sequence[str], k: int = 5,
                 units: int = 12) -> list[Expert]:
    hits = search_units(app.index, app.embedder, query, groups, k=units,
                        kinds=[k.value for k in Kind if k != Kind.BRIEF])
    reviewers: dict[str, list[str]] = defaultdict(list)
    for c in app.index.changes(status=ChangeStatus.APPLIED):
        if c.unit is not None and c.decided_by:
            reviewers[c.unit.id].append(c.decided_by)
    people: dict[str, Expert] = {}

    def credit(name: str | None, role: str, weight: float, title: str) -> None:
        if not name:
            return
        name = name.removeprefix("human:").strip()
        if name.lower() in _NOT_PEOPLE:
            return
        e = people.setdefault(name, Expert(name))
        e.score += WEIGHTS[role] * weight
        e.roles[role] = e.roles.get(role, 0) + 1
        if title not in e.units:
            e.units.append(title)

    for rank, h in enumerate(hits):
        u = h.unit
        w = 1.0 / (1 + rank * 0.3)  # nearer the question, more telling
        credit(owner_of(app, u), "owns", w, u.title)
        if u.verified_by:
            credit(u.verified_by, "verified", w, u.title)
        for s in u.sources:
            role = "flagged" if s.connector == "signal" else "wrote"
            if s.connector != "unit":
                credit(s.author, role, w, u.title)
        for r in set(reviewers.get(u.id, [])):
            credit(r, "reviewed", w, u.title)
    return sorted(people.values(), key=lambda e: -e.score)[:k]
