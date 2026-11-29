"""The catalogue: what the knowledge base covers, for a reader who does not know what to ask.

Search answers questions you know to ask. Agents (and people) also need to see the shape of
what exists -- the topics, how much is known about each, whether a brief is ready, what has
gone stale -- and to page through everything they may read. Always within the reader's
access.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from typing import Any

from ..app import App
from ..model import Kind, KnowledgeUnit
from ..people.lifecycle import is_stale, owner_of
from ..wake.acl import visible

UNTAGGED = "(untagged)"


def readable_units(app: App, groups: Sequence[str], kind: str | None = None,
                   topic: str | None = None) -> list[KnowledgeUnit]:
    kinds = [kind] if kind else [k.value for k in Kind if k != Kind.BRIEF]
    units = app.index.units(kinds=kinds, topic=topic if topic != UNTAGGED else None)
    if topic == UNTAGGED:
        units = [u for u in units if not u.topics]
    return [u for u in units if visible(u.acl, groups)]


def unit_summary(app: App, u: KnowledgeUnit) -> dict[str, Any]:
    first = next((ln.strip("#-*> ").strip() for ln in u.body.splitlines() if ln.strip()), "")
    d: dict[str, Any] = {"id": u.id, "kind": u.kind.value, "title": u.title,
                         "topics": u.topics, "summary": first[:200], "owner": owner_of(app, u),
                         "updated": u.updated_at.date().isoformat()}
    if is_stale(app, u):
        d["stale"] = True
    return d


def topic_index(app: App, groups: Sequence[str]) -> list[dict[str, Any]]:
    topics: dict[str, dict[str, Any]] = {}
    for u in readable_units(app, groups):
        for t in u.topics or [UNTAGGED]:
            e = topics.setdefault(t, {"topic": t, "units": 0, "kinds": Counter(),
                                      "updated": "", "stale": 0})
            e["units"] += 1
            e["kinds"][u.kind.value] += 1
            e["updated"] = max(e["updated"], u.updated_at.date().isoformat())
            e["stale"] += int(is_stale(app, u))
    briefs = {t for b in app.index.units(kinds=[Kind.BRIEF.value])
              if visible(b.acl, groups) for t in b.topics}
    return [{**e, "kinds": dict(e["kinds"]), "has_brief": e["topic"] in briefs}
            for e in sorted(topics.values(), key=lambda e: (-e["units"], e["topic"]))]


def topic_page(app: App, groups: Sequence[str], topic: str,
               kind: str | None = None) -> dict[str, Any]:
    topic = topic.strip().lower() if topic != UNTAGGED else topic
    brief = next((b for b in app.index.units(kinds=[Kind.BRIEF.value], topic=topic)
                  if visible(b.acl, groups)), None)
    return {"topic": topic, "brief": brief.body if brief else None,
            "units": [unit_summary(app, u) for u in readable_units(app, groups, kind, topic)]}


def page(app: App, groups: Sequence[str], kind: str | None = None, offset: int = 0,
         limit: int = 50) -> dict[str, Any]:
    units = readable_units(app, groups, kind)
    offset, limit = max(0, offset), max(1, min(limit, 200))
    return {"total": len(units), "offset": offset,
            "units": [unit_summary(app, u) for u in units[offset:offset + limit]]}
