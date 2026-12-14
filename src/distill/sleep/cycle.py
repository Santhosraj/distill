"""One sleep: the curator's scheduled pass over everything that arrived since the last one.

    triage -> extract -> consolidate -> review gate -> prune -> anticipate -> rehearse

Work is committed batch by batch: a batch's changes are applied or queued and its chunks
marked consolidated together, so a crash loses at most the batch in flight -- and since
extraction is cached, re-running it costs no new model calls for the batches already read.
A server that is down aborts the run; a batch the model cannot answer in valid JSON is left
in the buffer for the next run and reported.

Every sleep finishes, however slow the model:

* reading stops starting new batches after ``sleep.max_minutes`` (at least one batch is
  always read); what is left stays in the buffer for the next sleep, and this one goes on to
  briefs, promotion and rehearsal;
* a candidate the model cannot place (a reply that timed out or made no sense) goes to
  review as an addition instead of ending the run;
* rehearsal writes at most ``sleep.max_probes_per_run`` probes, so the backlog fills over
  several sleeps instead of taking one over.
"""

from __future__ import annotations

import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import structlog

from ..app import App
from ..errors import LLMError, ReviewError
from ..llm import is_outage
from ..model import Candidate, Change, ChangeStatus, ChunkStatus, Op, SignalStatus, new_id
from ..serve.context import promote
from .anticipate import hot_topics, refresh_briefs
from .consolidate import Consolidator
from .extract import candidates_from_signals, extract_adaptive
from .prune import prune
from .rehearse import REGRESSION_KEY, RehearsalReport, ensure_probes, probe_queue, rehearse
from .review import apply_change, needs_review
from .triage import plan_batches

log = structlog.get_logger(__name__)

Progress = Callable[[str], None]


@dataclass
class SleepReport:
    run_id: str
    batches: int = 0
    chunks_read: int = 0
    chunks_skipped: int = 0
    chunks_left: int = 0
    """Planned for this sleep but left in the buffer when its reading time ran out."""
    stopped_for_time: bool = False
    undecided: int = 0
    """Candidates the model could not place, sent to review as additions."""
    candidates: int = 0
    ungrounded_dropped: int = 0
    signals_used: int = 0
    ops: Counter[str] = field(default_factory=Counter)
    applied: int = 0
    pending: int = 0
    archive_proposals: int = 0
    stale_units: int = 0
    briefs: int = 0
    promoted: int = 0
    probes_created: int = 0
    rehearsal: RehearsalReport | None = None
    commit: str | None = None
    errors: list[str] = field(default_factory=list)

    def stats(self) -> dict[str, Any]:
        d = {k: v for k, v in self.__dict__.items() if k not in {"rehearsal", "ops"}}
        d["ops"] = dict(self.ops)
        if self.rehearsal is not None:
            d["rehearsal"] = {**self.rehearsal.__dict__, "pass_rate": self.rehearsal.pass_rate}
        return d


def run_sleep(
    app: App,
    *,
    max_chunks: int | None = None,
    briefs: bool = True,
    rehearsal: bool = True,
    progress: Progress | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> SleepReport:
    say = progress or (lambda _m: None)
    run_id = new_id("run")
    rep = SleepReport(run_id=run_id)
    # Only one curator runs at a time (the factory lock), so a run still marked running was
    # cut short by a restart or a crash.
    app.index.interrupt_runs()
    app.index.start_run(run_id)
    started = clock()
    budget = app.cfg.sleep.max_minutes
    regression_open = app.index.get_meta(REGRESSION_KEY) is not None
    cons = Consolidator(app, run_id)
    touched_topics: set[str] = set()
    touched_units: set[str] = set()

    def handle(cand: Candidate) -> None:
        try:
            change: Change = cons.decide(cand)
            change.needs_review = needs_review(app, change, regression_open)
        except LLMError as e:
            if is_outage(e):
                raise
            log.warning("consolidation undecided; held for review", title=cand.title,
                        error=str(e))
            change = cons.undecided(cand, str(e))
            change.needs_review = True
            rep.undecided += 1
        rep.ops[change.op.value] += 1
        if change.op == Op.NOOP:
            change.status = ChangeStatus.APPLIED
            app.index.save_change(change)
        elif change.needs_review:
            app.index.save_change(change)
            rep.pending += 1
        else:
            app.index.save_change(change)
            try:
                apply_change(app, change)
            except ReviewError as e:
                change.status = ChangeStatus.STALE
                change.note = str(e)
                app.index.save_change(change)
                rep.errors.append(str(e))
                return
            rep.applied += 1
            if change.unit is not None:
                touched_units.add(change.unit.id)
                touched_topics.update(change.unit.topics)
        cons.record(change)

    try:
        plan = plan_batches(app, max_chunks)
        app.index.set_chunk_status(plan.skipped, ChunkStatus.CONSOLIDATED)
        rep.chunks_skipped = len(plan.skipped)
        say(f"triage: {sum(len(b) for b in plan.batches)} chunks in {len(plan.batches)} batches, "
            f"{len(plan.skipped)} skipped as trivial")

        for i, batch in enumerate(plan.batches, 1):
            if i > 1 and budget is not None and clock() - started >= budget * 60:
                rep.stopped_for_time = True
                rep.chunks_left = sum(len(b) for b in plan.batches[i - 1:])
                say(f"extract: reading time ({budget:g} min) is up; {rep.chunks_left} chunks "
                    "wait for the next sleep")
                break
            say(f"extract: batch {i}/{len(plan.batches)} ({len(batch)} chunks)")
            try:
                cands, dropped = extract_adaptive(app, batch, say)
            except LLMError as e:
                if is_outage(e):
                    raise
                rep.errors.append(f"batch {i}: {e}")
                continue
            rep.ungrounded_dropped += dropped
            rep.candidates += len(cands)
            for cand in cands:
                handle(cand)
            app.index.set_chunk_status([c.id for c in batch], ChunkStatus.CONSOLIDATED)
            rep.batches += 1
            rep.chunks_read += len(batch)

        signal_cands = candidates_from_signals(app, app.index.signals(SignalStatus.OPEN))
        if signal_cands:
            say(f"signals: {len(signal_cands)} flags with suggested updates")
        for cand, sig in signal_cands:
            handle(cand)
            if sig.status == SignalStatus.OPEN:
                app.index.set_signal_status(sig.id, SignalStatus.CONSUMED)
            rep.signals_used += 1

        pr = prune(app, run_id)
        rep.archive_proposals = len(pr.archive_proposals)
        rep.stale_units = pr.stale_units
        rep.pending += rep.archive_proposals

        rep.commit = app.store.commit(
            f"Sleep {run_id}: {rep.applied} applied, {rep.pending} for review\n\n"
            + ", ".join(f"{k} {v}" for k, v in sorted(rep.ops.items()))
        )

        if briefs:
            # Precompute where things changed *and* where the questions are.
            wanted = touched_topics | hot_topics(app)
            if wanted:
                say(f"anticipate: refreshing briefs for {len(wanted)} topics "
                    f"({len(wanted - touched_topics)} for demand)")
                rep.briefs = len(refresh_briefs(app, wanted))
                app.store.commit(f"Sleep {run_id}: refresh {rep.briefs} topic briefs")

        # Promote the most-used knowledge into every agent session's injected context.
        rep.promoted = len(promote(app))

        if rehearsal:
            say("rehearse: generating probes and checking retention")
            rep.probes_created = ensure_probes(
                app, probe_queue(app, touched_units, app.cfg.sleep.max_probes_per_run))
            rep.rehearsal = rehearse(app, run_id, touched_units)
    except Exception as e:
        rep.errors.append(f"{type(e).__name__}: {e}")
        app.index.finish_run(run_id, "failed", rep.stats())
        app.store.commit(f"Sleep {run_id} (partial, failed)")
        raise
    app.index.finish_run(run_id, "ok" if not rep.errors else "ok_with_errors", rep.stats())
    return rep
