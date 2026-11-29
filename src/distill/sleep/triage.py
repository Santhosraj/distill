"""Sleep stage 1 -- triage: decide what the curator reads this run, in what order and groups.

Chunks are read oldest-first. Consolidation compares new candidates against what is already
known, so reading history in order lets "the policy changed" be recognised as a change
(SUPERSEDE) instead of as a conflict between two equally plausible statements.

Small documents are packed together up to the batch budget so a hundred two-line Slack
threads cost a handful of LLM calls, not a hundred.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime

from ..app import App
from ..model import Chunk

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


@dataclass
class Plan:
    batches: list[list[Chunk]] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)


def plan_batches(app: App, limit: int | None = None) -> Plan:
    cfg = app.cfg
    chunks = app.index.pending_chunks(limit or cfg.sleep.max_chunks_per_run)
    plan = Plan()
    keep: list[Chunk] = []
    for c in chunks:
        body = c.text.split("\n", 1)[1] if c.text.startswith("[section:") and "\n" in c.text \
            else c.text
        if len(body.strip()) < cfg.chunk.min_chars:
            plan.skipped.append(c.id)
        else:
            keep.append(c)
    keep.sort(key=lambda c: (c.doc_date or _EPOCH, c.doc_id, c.ord))
    batch: list[Chunk] = []
    size = 0
    for c in keep:
        if batch and size + len(c.text) > cfg.sleep.batch_chars:
            plan.batches.append(batch)
            batch, size = [], 0
        batch.append(c)
        size += len(c.text)
    if batch:
        plan.batches.append(batch)
    return plan
