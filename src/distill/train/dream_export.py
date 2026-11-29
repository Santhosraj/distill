"""The bridge to weight-level consolidation (SLEEP's "dreaming"): synthetic Q&A as SFT data.

Every probe (a question whose answer is a unit) and every anticipated question in a topic
brief is a self-generated training example grounded in curated, cited knowledge. Exported in
the chat-messages JSONL format that common LoRA trainers (TRL's SFTTrainer, Axolotl,
Unsloth) accept, so an open-weight model can be fine-tuned on the organization's knowledge.

Only units readable by ``everyone`` are exported by default: weights cannot enforce access
control, so anything trained in is readable by anyone who can query the model.

Adopt a fine-tuned model only if it passes the same retention probes the context pipeline
does -- the check SLEEP calls rehearsal.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from pathlib import Path

from ..app import App
from ..model import EVERYONE, Kind
from ..wake.acl import visible

_QA = re.compile(r"\*\*Q: (.+?)\*\*\nA: (.+?)(?: \[[^\]]*\])?$", re.M)


def export_dream(app: App, out: Path, groups: Sequence[str] = (EVERYONE,)) -> int:
    system = f"You are {app.cfg.org}'s internal assistant. Answer from {app.cfg.org}'s knowledge."
    rows: list[dict[str, object]] = []
    for p in app.index.active_probes():
        u = app.index.unit(p["unit_id"])
        if u is None or u.status != "active" or not visible(u.acl, groups):
            continue
        rows.append({"messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": p["question"]},
            {"role": "assistant", "content": u.body},
        ], "meta": {"unit_id": u.id, "unit_version": u.version, "source": "probe"}})
    for b in app.index.units(kinds=[Kind.BRIEF.value]):
        if not visible(b.acl, groups):
            continue
        for q, a in _QA.findall(b.body):
            rows.append({"messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": q.strip()},
                {"role": "assistant", "content": a.strip()},
            ], "meta": {"unit_id": b.id, "source": "brief"}})
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    return len(rows)
