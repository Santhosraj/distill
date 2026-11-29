"""Answering a question from the factory, with citations, inside the caller's access.

Retrieval reads in the order the factory prepared things: topic briefs first (precomputed in
sleep), then curated units, then the raw buffer -- material ingested since the last sleep,
which is fresh but unreviewed, and is labelled so in the context and in the answer.

When nothing relevant is visible, the question is recorded as an *unanswered* signal: the
gaps people actually hit are the most valuable input to the next sleep.
"""

from __future__ import annotations

import re
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Literal

from ..app import App
from ..model import Kind, Signal, SignalKind
from ..people.lifecycle import fresh_since, is_stale
from ..prompts import ANSWER_SYSTEM
from ..store.search import search_chunks, search_units

_CITE = re.compile(r"\[(\d+)\]")
_NON_BRIEF = [k.value for k in Kind if k != Kind.BRIEF]


@dataclass
class Citation:
    n: int
    kind: Literal["brief", "unit", "raw"]
    id: str
    title: str
    uri: str | None = None


@dataclass
class Answer:
    question: str
    text: str
    answered: bool
    citations: list[Citation] = field(default_factory=list)
    context: list[Citation] = field(default_factory=list)
    used_brief: bool = False
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    latency_ms: int = 0


def gather_context(
    app: App, question: str, groups: Sequence[str], *, use_briefs: bool = True,
    k_units: int = 6, k_raw: int = 4, k_briefs: int = 2, min_raw_similarity: float = 0.3,
) -> tuple[list[Citation], list[str]]:
    items: list[Citation] = []
    blocks: list[str] = []
    if use_briefs:
        for h in search_units(app.index, app.embedder, question, groups, k=k_briefs,
                              kinds=[Kind.BRIEF.value]):
            items.append(Citation(len(items) + 1, "brief", h.unit.id, h.unit.title))
            blocks.append(f"[{len(items)}] BRIEF {h.unit.title}\n{h.unit.body}")
    for h in search_units(app.index, app.embedder, question, groups, k=k_units,
                          kinds=_NON_BRIEF):
        u = h.unit
        uri = u.sources[0].uri if u.sources else None
        items.append(Citation(len(items) + 1, "unit", u.id, u.title, uri))
        when = u.newest_source_date()
        stale = (f", NOT RE-CONFIRMED SINCE {fresh_since(u):%Y-%m-%d}: may be outdated"
                 if is_stale(app, u) else "")
        blocks.append(
            f"[{len(items)}] UNIT ({u.kind.value}"
            + (f", as of {when:%Y-%m-%d}" if when else "") + stale + f") {u.title}\n{u.body}"
        )
    for ch in search_chunks(app.index, app.embedder, question, groups, k=k_raw):
        if ch.similarity < min_raw_similarity and ch.score < 0.02:
            continue
        c = ch.chunk
        items.append(Citation(len(items) + 1, "raw", c.id, c.doc_title, c.doc_uri))
        dated = f", {c.doc_date:%Y-%m-%d}" if c.doc_date else ""
        blocks.append(f"[{len(items)}] RAW (from {c.doc_title}{dated}, not yet reviewed)\n{c.text}")
    return items, blocks


def answer(
    app: App, question: str, groups: Sequence[str], *, use_briefs: bool = True,
    log: bool = True, reporter: str = "anonymous",
) -> Answer:
    t0 = time.perf_counter()
    items, blocks = gather_context(app, question, groups, use_briefs=use_briefs)
    if not items:
        ans = Answer(question=question, answered=False,
                     text="I don't know: nothing in the knowledge base you can access covers this.")
        if log:
            app.index.add_signal(Signal(kind=SignalKind.UNANSWERED, text=question,
                                        reporter=reporter, acl=list(groups)))
            app.index.log_answer(question, False, 0, 0, None, None,
                                 int((time.perf_counter() - t0) * 1000), False,
                                 caller=reporter)
        return ans
    user = "Context:\n\n" + "\n\n".join(blocks) + f"\n\nQuestion: {question}"
    res = app.llm.text("strong", ANSWER_SYSTEM.format(org=app.cfg.org), user, purpose="answer")
    cited = sorted({int(n) for n in _CITE.findall(res.text) if 0 < int(n) <= len(items)})
    answered = not res.text.lower().lstrip().startswith("i don't know")
    cited_items = [items[n - 1] for n in cited]
    ans = Answer(
        question=question, text=res.text, answered=answered,
        citations=cited_items, context=items,
        used_brief=any(i.kind == "brief" for i in items),
        prompt_tokens=res.prompt_tokens, completion_tokens=res.completion_tokens,
        latency_ms=int((time.perf_counter() - t0) * 1000),
    )
    if log:
        app.index.log_answer(question, ans.used_brief, len(items), len(cited), res.prompt_tokens,
                             res.completion_tokens, ans.latency_ms, answered, caller=reporter,
                             units=[c.id for c in cited_items if c.kind != "raw"])
        app.index.log_hits(reporter, [c.id for c in cited_items if c.kind != "raw"], "cited")
        if not answered:
            app.index.add_signal(Signal(kind=SignalKind.UNANSWERED, text=question,
                                        reporter=reporter, acl=list(groups)))
    return ans
