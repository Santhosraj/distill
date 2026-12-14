"""Sleep stage 5 -- anticipation: precompute topic briefs and likely questions.

This is sleep-time compute (Lin et al., 2025) applied to an organization: while nobody is
asking, re-represent each topic that changed into a compact briefing plus the questions
people are likely to ask and their answers. At question time the brief is retrieved first,
so most answers need one small context instead of re-deriving the topic from a dozen units.

A brief is built per (topic, audience): units are grouped by their exact access list and a
brief only ever summarises units sharing one, so a brief can never reveal a private unit to
the readers of a public one.

A topic with more units than fit the model's context window is briefed from its most used and
newest units (:func:`brief_budget`), and the brief says how many of the topic's units it covers.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta
from typing import Any

import structlog

from ..app import App
from ..errors import ConfigError, LLMError
from ..llm import is_outage
from ..model import Kind, KnowledgeUnit, SourceRef, UnitStatus, sha256, utcnow
from ..prompts import BRIEF_SYSTEM, BriefOut

log = structlog.get_logger(__name__)

_NON_BRIEF = [k.value for k in Kind if k != Kind.BRIEF]


def brief_id(topic: str, acl: tuple[str, ...]) -> str:
    return "br_" + sha256(f"{topic}|{','.join(acl)}")[:12]


_RESERVED_TOKENS = 1536   # the instructions, the questions asked, and the answer
_CHARS_PER_TOKEN = 3      # conservative for English prose; code and ids run denser


def brief_budget(app: App) -> int:
    """Characters of unit text one brief prompt may carry: ``sleep.brief_max_chars``, or
    what fits the brief model's context window beside the instructions and the answer."""
    if app.cfg.sleep.brief_max_chars:
        return app.cfg.sleep.brief_max_chars
    llm = app.cfg.llm
    try:
        num_ctx = llm.provider(llm.models[llm.role_for("strong", "brief")].provider).num_ctx
    except ConfigError:   # no model named (a scripted model in tests): the default server's
        num_ctx = llm.num_ctx
    return max(2000, (num_ctx - _RESERVED_TOKENS) * _CHARS_PER_TOKEN)


def _entry(u: KnowledgeUnit) -> str:
    d = u.newest_source_date()
    return (f"[{u.id}] ({u.kind.value}" + (f", as of {d:%Y-%m-%d}" if d else "")
            + f") {u.title}\n{u.body}")


def _fit(units: list[KnowledgeUnit], demand: dict[str, float],
         budget: int) -> list[tuple[KnowledgeUnit, str]]:
    """The units that fit ``budget``, most used first, then newest: a topic too big for one
    prompt is briefed from what people actually reach for. One oversized unit is cut rather
    than leaving the brief empty."""
    def newest(u: KnowledgeUnit) -> float:
        d = u.newest_source_date()
        return d.timestamp() if d else 0.0

    ranked = sorted(units, key=lambda u: (-demand.get(u.id, 0.0), -newest(u), u.id))
    chosen: list[tuple[KnowledgeUnit, str]] = []
    used = 0
    for u in ranked:
        text = _entry(u)
        if used + len(text) + 2 > budget:
            if chosen:
                continue          # a smaller unit further down may still fit
            text = text[: budget - 1] + "…"
        chosen.append((u, text))
        used += len(text) + 2
    return sorted(chosen, key=lambda c: c[0].id)


def _answered_questions(app: App) -> list[dict[str, Any]]:
    since = utcnow() - timedelta(days=app.cfg.context.window_days)
    return [q for q in app.index.questions(since) if q["answered"] and q["units"]]


def _brief_units(app: App) -> dict[str, set[str]]:
    """Brief id -> the ids of the units it summarizes."""
    return {b.id: {s.uri.removeprefix("unit:") for s in b.sources if s.uri.startswith("unit:")}
            for b in app.index.units(kinds=[Kind.BRIEF.value])}


def _asked_about(questions: list[dict[str, Any]], unit_ids: set[str],
                 briefs: dict[str, set[str]], *, after: datetime | None = None,
                 unmet_by: str | None = None) -> list[str]:
    """Questions answered from these units only (citing a brief counts as citing what it
    summarizes), so their text may appear in a brief for the same readers. With
    ``unmet_by``, only questions that brief did not serve. Newest first, deduplicated."""
    out: dict[str, str] = {}
    for q in questions:
        if after is not None and q["ts"] <= after.isoformat():
            continue
        if unmet_by is not None and unmet_by in q["units"]:
            continue
        cited: set[str] = set()
        for i in q["units"]:
            cited |= briefs.get(i, {i})
        if cited and cited <= unit_ids:
            out.setdefault(" ".join(q["question"].lower().split()), q["question"].strip())
    return list(out.values())


def hot_topics(app: App) -> set[str]:
    """Topics whose brief should be rebuilt because of demand, not change: enough questions
    were answered from them since their brief was written (or they have none yet)."""
    questions = _answered_questions(app)
    if not questions:
        return set()
    by_topic = {b.topics[0]: b for b in app.index.units(kinds=[Kind.BRIEF.value]) if b.topics}
    briefs = _brief_units(app)
    hot = set()
    for topic in app.index.all_topics(limit=500):
        units = app.index.units(kinds=_NON_BRIEF, topic=topic)
        if len(units) < app.cfg.sleep.brief_min_units:
            continue
        b = by_topic.get(topic)
        # Demand the brief is not meeting: questions about the topic since it was written
        # that were answered without it.
        asked = _asked_about(questions, {u.id for u in units}, briefs,
                             after=b.updated_at if b else None,
                             unmet_by=b.id if b else None)
        if len(asked) >= app.cfg.sleep.brief_min_questions:
            hot.add(topic)
    return hot


def refresh_briefs(app: App, topics: set[str]) -> list[KnowledgeUnit]:
    """Rebuild the briefs of ``topics``, busiest first: the topics with the most recent
    questions get their briefs before the run's brief budget runs out, and the questions
    actually asked are put to the model so its "likely questions" are the real ones."""
    written: list[KnowledgeUnit] = []
    questions = _answered_questions(app)
    briefs = _brief_units(app)
    budget = brief_budget(app)
    use = app.index.demand(utcnow() - timedelta(days=app.cfg.context.window_days))
    counts = {t: len(app.index.units(kinds=_NON_BRIEF, topic=t)) for t in topics if t}
    demand = {t: len(_asked_about(questions, {u.id for u in app.index.units(
        kinds=_NON_BRIEF, topic=t)}, briefs)) for t in counts}
    for topic in sorted(counts, key=lambda t: (-demand[t], -counts[t], t)):
        if len(written) >= app.cfg.sleep.max_briefs_per_run:
            break
        groups: dict[tuple[str, ...], list[KnowledgeUnit]] = defaultdict(list)
        for u in app.index.units(kinds=_NON_BRIEF, topic=topic):
            groups[tuple(sorted(u.acl))].append(u)
        for acl, units in groups.items():
            bid = brief_id(topic, acl)
            existing = app.index.unit(bid)
            if len(units) < app.cfg.sleep.brief_min_units:
                if existing is not None and existing.status == UnitStatus.ACTIVE:
                    app.save_unit(existing.model_copy(update={
                        "status": UnitStatus.ARCHIVED, "version": existing.version + 1,
                        "updated_at": utcnow()}))
                continue
            total = len(units)
            fitted = _fit(units, use, budget)
            units = [u for u, _ in fitted]
            listing = "\n\n".join(text for _, text in fitted)
            asked = _asked_about(questions, {u.id for u in units}, briefs)[:8]
            partial = len(units) < total
            if partial:
                log.info("brief from part of a large topic", topic=topic, units=len(units),
                         of=total)
            user = f"Topic: {topic}\n\n" + (
                f"This topic has {total} units, too many for one briefing. These are the "
                f"{len(units)} most used and newest. Summarize what they say and do not "
                f"claim to cover the whole topic.\n\n" if partial else "") + (
                f"Units:\n\n{listing}")
            if asked:
                user += ("\n\nQuestions people and agents actually asked about this topic "
                         "recently. Include the ones these units answer among the likely "
                         "questions, in their words:\n" + "\n".join(f"- {q}" for q in asked))
            try:
                out = app.llm.json(
                    "strong", BRIEF_SYSTEM.format(org=app.cfg.org), user, BriefOut,
                    purpose="brief",
                )
            except LLMError as e:
                if is_outage(e):
                    raise
                log.warning("brief skipped; the old one stays", topic=topic, error=str(e))
                continue
            valid = {u.id for u in units}
            qa = "\n\n".join(
                f"**Q: {q.question.strip()}**\nA: {q.answer.strip()}"
                + (f" [{', '.join(i for i in q.unit_ids if i in valid)}]"
                   if any(i in valid for i in q.unit_ids) else "")
                for q in out.questions
            )
            body = out.summary.strip() + (f"\n\n## Likely questions\n\n{qa}" if qa else "")
            if partial:
                body += (f"\n\n_Built from the {len(units)} most used and newest of this "
                         f"topic's {total} units. For anything else, search the topic._")
            brief = KnowledgeUnit(
                id=bid, kind=Kind.BRIEF, title=f"Brief: {topic}", body=body, topics=[topic],
                sources=[SourceRef(uri=f"unit:{u.id}", title=u.title,
                                   timestamp=u.newest_source_date(), connector="unit")
                         for u in units],
                acl=list(acl), confidence=min(u.confidence for u in units),
                version=(existing.version + 1) if existing else 1,
                created_at=existing.created_at if existing else utcnow(),
                generated_by=app.llm.model_id("strong", "brief"),
            )
            app.save_unit(brief)
            written.append(brief)
    return written
