"""Factory health in one dictionary: what's buffered, known, contested, pending and costing."""

from __future__ import annotations

from typing import Any

from ..app import App
from ..model import ChangeStatus, Op, SignalStatus


def collect(app: App) -> dict[str, Any]:
    pending = app.index.changes(status=ChangeStatus.PENDING)
    review = [c for c in pending if c.needs_review]
    signals = app.index.signals(SignalStatus.OPEN)
    runs = app.index.runs(5)
    last_rehearsal = next(
        (r["stats"].get("rehearsal") for r in runs if r["stats"].get("rehearsal")), None
    )
    return {
        "org": app.cfg.org,
        "documents": app.index.count_documents(),
        "buffer_chunks": app.index.count_chunks(),
        "units_by_status": app.index.count_units(),
        "active_units_by_kind": app.index.count_units_by_kind(),
        "review_queue": {
            "total": len(review),
            "contradictions": sum(c.op == Op.CONTRADICT for c in review),
            "supersessions": sum(c.op == Op.SUPERSEDE for c in review),
            "archive_proposals": sum(c.op == Op.ARCHIVE for c in review),
            "from_flags": sum(c.signal_id is not None for c in review),
        },
        "open_signals": {
            k: sum(s.kind.value == k for s in signals) for k in ("flag", "unanswered", "feedback")
        },
        "retention_regression_open": app.index.get_meta("regression_open"),
        "last_rehearsal": last_rehearsal,
        "freshness_median_hours": app.index.freshness_hours(),
        "answers": app.index.answer_summary(),
        "llm_usage": app.index.usage_summary(),
        "recent_runs": [
            {"id": r["id"], "started_at": r["started_at"], "status": r["status"],
             "applied": r["stats"].get("applied"), "pending": r["stats"].get("pending")}
            for r in runs
        ],
        "knowledge_log": app.store.log(5),
        "evals": [
            {"kind": e["kind"], "ts": e["ts"], **{k: v for k, v in e["stats"].items()
                                                 if k != "items"}}
            for e in app.index.eval_runs(limit=4)
        ],
    }
