"""Every sleep finishes, however slow or unreliable the model: reading has a time budget, a
candidate the model cannot place goes to review instead of ending the run, probes are
written a few at a time, and a run cut short by a restart is not left marked as running."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from distill.app import App
from distill.auto import FactoryState, plan
from distill.config import AutoConfig
from distill.errors import LLMError, LLMTruncated
from distill.model import ChangeStatus
from distill.prompts import ConsolidationOut
from distill.sleep.cycle import run_sleep
from distill.testing import ScriptedLLM, default_consolidate
from distill.wake.ingest import ingest


def _clock(*times: float) -> Iterator[float]:
    """Readings of a clock in seconds; the last one repeats."""
    yield from times
    while True:
        yield times[-1]


def test_reading_stops_when_its_time_is_up_and_the_sleep_still_finishes(app: App) -> None:
    app.cfg.sleep.batch_chars = 300          # several small batches
    app.cfg.sleep.max_minutes = 1
    ingest(app)
    # Start at 0 s; before batch 2 it is 10 s (go on); before batch 3, 70 s (stop).
    ticks = _clock(0, 10, 70)
    rep = run_sleep(app, clock=lambda: next(ticks))

    assert rep.batches == 2 and rep.stopped_for_time
    assert rep.chunks_left > 0
    assert app.index.count_chunks().get("pending", 0) == rep.chunks_left
    assert rep.rehearsal is not None, "briefs, promotion and rehearsal still run"
    assert app.index.runs(1)[0]["status"] == "ok"

    app.cfg.sleep.max_minutes = None         # the next sleep picks up where this one stopped
    rest = run_sleep(app)
    assert not rest.stopped_for_time and rest.chunks_read == rep.chunks_left
    assert app.index.count_chunks().get("pending", 0) == 0


def test_at_least_one_batch_is_read_even_with_no_time(app: App) -> None:
    app.cfg.sleep.batch_chars = 300
    app.cfg.sleep.max_minutes = 0
    ingest(app)
    rep = run_sleep(app)
    assert rep.batches == 1 and rep.stopped_for_time


def test_a_model_reply_that_times_out_holds_the_candidate_for_review(
        app: App, llm: ScriptedLLM) -> None:
    def stuck(payload: dict[str, Any]) -> ConsolidationOut:
        if "75" in payload["candidate"]["body"]:
            raise LLMTruncated("the model was still generating after 240s (llm.deadline_s)")
        return default_consolidate(payload)

    llm.consolidate_fn = stuck
    ingest(app)
    rep = run_sleep(app)

    assert rep.undecided >= 1
    held = [c for c in app.index.changes(status=ChangeStatus.PENDING)
            if "could not compare" in c.rationale]
    assert held and all(c.needs_review and c.op.value == "ADD" for c in held)
    assert any("75" in (c.unit.body if c.unit else "") for c in held), "nothing is lost"
    assert rep.rehearsal is not None and app.index.runs(1)[0]["status"] == "ok"


def test_a_model_server_that_is_down_still_ends_the_run(app: App, llm: ScriptedLLM) -> None:
    ingest(app)
    run_sleep(app)                            # units exist, so consolidation calls the model

    def down(_payload: dict[str, Any]) -> ConsolidationOut:
        raise LLMError("cannot reach provider 'default' at http://localhost:11434/v1")

    llm.consolidate_fn = down
    (app.cfg.resolve(app.cfg.sources[0].path) / "late.md").write_text(  # type: ignore[arg-type]
        "# Meals\n\nMeals while travelling are reimbursed up to $75 per day.\n",
        encoding="utf-8")
    ingest(app)
    with pytest.raises(LLMError, match="cannot reach"):
        run_sleep(app)
    assert app.index.runs(1)[0]["status"] == "failed"


def test_probes_are_written_a_few_per_sleep_until_every_unit_has_one(app: App) -> None:
    app.cfg.sleep.max_probes_per_run = 3
    ingest(app)
    first = run_sleep(app)
    assert first.probes_created == 3
    second = run_sleep(app)                   # nothing new to read: the backlog is next
    assert second.probes_created == 3
    assert len(app.index.active_probes()) == 6


def test_a_run_cut_short_by_a_restart_is_marked_interrupted(app: App) -> None:
    app.index.start_run("run_died_with_its_process")
    ingest(app)
    run_sleep(app)
    status = {r["id"]: r["status"] for r in app.index.runs(5)}
    assert status["run_died_with_its_process"] == "interrupted"


def test_a_failed_sleep_is_not_retried_every_few_minutes() -> None:
    now = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)
    cfg = AutoConfig(sleep_at=None, sleep_when_buffer=20, min_minutes_between_sleeps=2,
                     retry_failed_after_minutes=30)

    def st(minutes_ago: float, failed: bool) -> FactoryState:
        return FactoryState(now=now, last_ingest=now, pending_chunks=500, open_fixes=0,
                            has_units=True, last_sleep=now - timedelta(minutes=minutes_ago),
                            last_sleep_failed=failed)

    assert plan(cfg, st(5, failed=False))[1], "after a good sleep, the buffer triggers again"
    assert plan(cfg, st(5, failed=True))[1] is None, "after a failed one, wait"
    assert plan(cfg, st(31, failed=True))[1], "then try again"
