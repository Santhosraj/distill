"""Sleep stage 6 -- rehearsal: check that consolidating new knowledge did not lose old knowledge.

SLEEP guards against catastrophic forgetting by rehearsing on self-generated examples. The
context-level analogue: every active unit gets a *probe* -- a question whose answer is that
unit. After a sleep, a sample of probes for units the run did *not* touch are asked through
the normal answer path and judged. If units the run never edited stop being answerable, the
new material is crowding them out of retrieval or confusing the answerer: that is
forgetting, and it is measured rather than assumed.

A regression above the configured threshold opens a flag that routes every later change to
review until a person clears it (``distill review clear-regression``).
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field

import structlog

from ..app import App
from ..errors import LLMError
from ..llm import is_outage
from ..model import ADMIN, Kind, KnowledgeUnit, UnitStatus, new_id
from ..prompts import JUDGE_SYSTEM, PROBE_SYSTEM, JudgeOut, ProbeOut
from ..serve.answer import answer

log = structlog.get_logger(__name__)

REGRESSION_KEY = "regression_open"


@dataclass
class RehearsalReport:
    sampled: int = 0
    passed: int = 0
    previously_passing: int = 0
    regressions: list[str] = field(default_factory=list)
    regression_rate: float = 0.0
    regression_opened: bool = False
    skipped: int = 0
    """Probes the model could not answer or judge in a usable form this time."""

    @property
    def pass_rate(self) -> float:
        return self.passed / self.sampled if self.sampled else 0.0


def probe_queue(app: App, touched: set[str], limit: int) -> list[KnowledgeUnit]:
    """The units to write probes for in one sleep, at most ``limit``: those it changed, then
    active units with no current probe, newest first. A slow model writes a few each night
    instead of spending a sleep on hundreds; the backlog fills over time."""
    current = {(p["unit_id"], p["unit_version"]) for p in app.index.active_probes()}

    def wanted(u: KnowledgeUnit) -> bool:
        return (u.kind != Kind.BRIEF and u.status == UnitStatus.ACTIVE
                and (u.id, u.version) not in current)

    out: dict[str, KnowledgeUnit] = {}
    for uid in sorted(touched):
        u = app.index.unit(uid)
        if u is not None and wanted(u) and len(out) < limit:
            out[u.id] = u
    if len(out) < limit:
        backlog = sorted(app.index.units(statuses=[UnitStatus.ACTIVE]),
                         key=lambda u: u.updated_at, reverse=True)
        for u in backlog:
            if len(out) >= limit:
                break
            if u.id not in out and wanted(u):
                out[u.id] = u
    return list(out.values())


def ensure_probes(app: App, units: list[KnowledgeUnit]) -> int:
    made = 0
    for u in units:
        if u.kind == Kind.BRIEF:
            continue
        p = app.index.probe_for(u.id)
        if p is not None and p["unit_version"] == u.version:
            continue
        try:
            out = app.llm.json("fast", PROBE_SYSTEM, f"Title: {u.title}\n\n{u.body}",
                               ProbeOut, purpose="probe")
        except LLMError as e:
            log.warning("probe generation failed", unit=u.id, error=str(e))
            continue
        app.index.add_probe(new_id("pr"), u.id, u.version, out.question, out.answer)
        made += 1
    return made


def judge(app: App, question: str, reference: str, candidate: str) -> JudgeOut:
    return app.llm.json(
        "fast", JUDGE_SYSTEM,
        f"Question: {question}\n\nReference answer: {reference}\n\nCandidate answer: {candidate}",
        JudgeOut, purpose="judge",
    )


def rehearse(app: App, run_id: str, touched: set[str]) -> RehearsalReport:
    rep = RehearsalReport()
    probes = []
    for p in app.index.active_probes():
        if p["unit_id"] in touched:
            continue
        u = app.index.unit(p["unit_id"])
        if u is not None and u.status == "active" and u.version == p["unit_version"]:
            probes.append(p)
    rng = random.Random(run_id)  # noqa: S311 -- sampling, not security
    sample = rng.sample(probes, min(app.cfg.sleep.probe_sample, len(probes)))
    for p in sample:
        try:
            ans = answer(app, p["question"], [ADMIN], log=False)
            verdict = judge(app, p["question"], p["answer"], ans.text)
        except LLMError as e:
            # One rambling or malformed reply says nothing about retention; skip the probe.
            # An unreachable server does fail the run (and is retried).
            if is_outage(e):
                raise
            rep.skipped += 1
            log.warning("probe skipped", probe=p["id"], error=str(e))
            continue
        prev = app.index.last_probe_result(p["id"])
        app.index.add_probe_result(run_id, p["id"], verdict.correct, verdict.reason[:500])
        rep.sampled += 1
        rep.passed += int(verdict.correct)
        if prev is True:
            rep.previously_passing += 1
            if not verdict.correct:
                rep.regressions.append(p["id"])
    if rep.previously_passing:
        rep.regression_rate = len(rep.regressions) / rep.previously_passing
        if rep.regression_rate > app.cfg.sleep.retention_drop_threshold:
            app.index.set_meta(REGRESSION_KEY, run_id)
            rep.regression_opened = True
            log.warning("retention regression", run=run_id, rate=rep.regression_rate)
    return rep
