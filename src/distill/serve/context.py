"""The injected layer: what every agent session starts with.

In Anthropic's memory hierarchy the top layer is *injected context* -- loaded into every
session, small (it is paid for every time, and a wrong line in it is carried into every
session), and shaped offline by *dreaming*, which promotes what matters into it. Here:

* **promotion happens at sleep** (:func:`promote`): the units agents and people used most
  over ``context.window_days`` -- cited in answers, fetched, found -- are promoted; the rest
  stay one tool call away. The set is fixed between sleeps, so the injected text is stable
  through the day (good for prompt caches) and changes only when the curator has thought.
* **it is per reader** (:func:`build_context`): rendered for the groups of the agent asking,
  so a promoted leadership unit never reaches a public agent's context.
* **it says what is not known**: the open questions nothing answers, so agents say so (and
  name whom to ask) instead of guessing.

Delivered as the MCP server's instructions (which clients such as Claude Code load at session
start), as ``GET /api/context`` for any other platform, and by ``distill context``.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from datetime import timedelta

from ..app import App
from ..model import Kind, KnowledgeUnit, SignalKind, SignalStatus, UnitStatus, utcnow
from ..people.lifecycle import is_stale
from ..wake.acl import visible
from . import catalog

PROMOTED_KEY = "context_promoted"

USAGE = (
    "This is {org}'s curated knowledge: every unit cites its sources, has an owner, and is "
    "reviewed and kept current. Before answering anything specific to {org} (policies, prices, "
    "systems, data, how things are done), check it: `ask` for a cited answer, "
    "`search_knowledge` / `get_unit` for detail, `get_brief` or `browse_topic` for a whole "
    "topic, `list_topics` for what exists. Do not guess. If something here is wrong, missing "
    "or outdated, call `flag_knowledge` with the correct version and where you learned it -- "
    "a curator fixes it; you do not edit. If nothing is written down, say so and use "
    "`find_experts` to name who might know."
)


def promote(app: App) -> list[str]:
    """Choose the units injected into every session until the next sleep: the most used,
    active, non-brief units. Called by the sleep; returns the chosen ids."""
    cfg = app.cfg.context
    since = utcnow() - timedelta(days=cfg.window_days)
    demand = app.index.demand(since)
    chosen: list[str] = []
    for uid, _score in sorted(demand.items(), key=lambda kv: -kv[1]):
        u = app.index.unit(uid)
        if u is None or u.status != UnitStatus.ACTIVE or u.kind == Kind.BRIEF:
            continue
        chosen.append(uid)
        if len(chosen) >= cfg.promote * 3:   # spare, for readers who cannot see some
            break
    app.index.set_meta(PROMOTED_KEY, json.dumps({"at": utcnow().isoformat(), "ids": chosen}))
    return chosen


def promoted(app: App) -> list[str]:
    raw = app.index.get_meta(PROMOTED_KEY)
    return list(json.loads(raw).get("ids", [])) if raw else []


_STEP = re.compile(r"^\(?\d{1,2}[.)]\s+")


def _first_sentence(text: str, n: int = 170) -> str:
    line = next((ln.strip("#-*> ").strip() for ln in text.splitlines() if ln.strip()), "")
    line = _STEP.sub("", line)   # "1. Merge your change ..." -> "Merge your change ..."
    cut = line.find(". ")
    s = line[: cut + 1] if 0 < cut < n else line
    return s if len(s) <= n else s[: n - 1] + "…"


def _unit_line(app: App, u: KnowledgeUnit) -> str:
    warn = " (not re-confirmed lately; may be outdated)" if is_stale(app, u) else ""
    return f"- **{u.title}**: {_first_sentence(u.body)}{warn} `{u.id}`"


def build_context(app: App, groups: Sequence[str], *, max_chars: int | None = None) -> str:
    """The injected context for a reader with ``groups``, within ``context.max_chars``."""
    cfg = app.cfg.context
    limit = max_chars or cfg.max_chars
    org = app.cfg.org
    head = [f"# {org} knowledge", "", USAGE.format(org=org)]

    sections: list[list[str]] = []
    hot = [u for u in (app.index.unit(i) for i in promoted(app))
           if u is not None and u.status == UnitStatus.ACTIVE and visible(u.acl, groups)]
    if hot:
        sections.append(["", "## Most used", "",
                         *[_unit_line(app, u) for u in hot[: cfg.promote]]])

    topics = catalog.topic_index(app, groups)
    if topics:
        lines = ["", "## Topics (details via `browse_topic` / `get_brief`)", ""]
        for t in topics:
            kinds = ", ".join(f"{n} {k.replace('_', ' ')}" for k, n in t["kinds"].items())
            stale = f", {t['stale']} need re-confirming" if t.get("stale") else ""
            lines.append(f"- {t['topic']}: {kinds}{'; brief ready' if t['has_brief'] else ''}"
                         f"{stale}")
        sections.append(lines)

    gaps = [s for s in app.index.signals(SignalStatus.OPEN)
            if s.kind == SignalKind.UNANSWERED and visible(s.acl, groups)][: cfg.gaps]
    if gaps:
        sections.append(["", "## Asked before, not written down yet (do not guess)", "",
                         *[f"- {s.text[:160]}" for s in gaps]])

    out = "\n".join(head)
    if len(out) > limit:
        return out[: limit - 1] + "…"
    for sec in sections:
        piece = "\n".join(sec)
        if len(out) + len(piece) > limit:
            # Fit as many lines of this section as there is room for, then stop.
            for line in sec:
                if len(out) + len(line) + 1 > limit - 40:
                    out += "\n- … (more via `list_topics`)"
                    return out
                out += "\n" + line
            return out
        out += piece
    return out
