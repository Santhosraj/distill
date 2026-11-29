"""Golden-set evaluation.

``golden.yaml`` (next to distill.yaml) lists questions with known answers -- seeded by the
team, and grown from flags that were resolved. Two measurements:

* **accuracy** -- answer each question and have the judge compare it with the expected
  answer;
* **efficiency** -- answer each question twice, with and without precomputed topic briefs,
  and compare prompt tokens, latency and accuracy. This is the sleep-time-compute claim
  (Lin et al., 2025: comparable accuracy at a fraction of test-time compute) measured on
  your own organization rather than assumed.
"""

from __future__ import annotations

from collections.abc import Sequence
from statistics import mean
from typing import Any

import yaml
from pydantic import BaseModel, Field

from ..app import App
from ..errors import ConfigError
from ..serve.answer import answer
from ..sleep.rehearse import judge


class GoldenItem(BaseModel):
    question: str
    expected: str
    groups: list[str] = Field(default_factory=list)


def load_golden(app: App) -> list[GoldenItem]:
    path = app.cfg.resolve(app.cfg.golden_path)
    if not path.exists():
        raise ConfigError(f"no golden set at {path}; add questions with expected answers")
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or []
    return [GoldenItem.model_validate(r) for r in raw]


def run_accuracy(app: App, groups: Sequence[str], *, use_briefs: bool = True,
                 record: bool = True) -> dict[str, Any]:
    items: list[dict[str, Any]] = []
    for g in load_golden(app):
        a = answer(app, g.question, g.groups or list(groups), use_briefs=use_briefs, log=False)
        v = judge(app, g.question, g.expected, a.text)
        items.append({"question": g.question, "expected": g.expected, "answer": a.text,
                      "correct": v.correct, "reason": v.reason,
                      "prompt_tokens": a.prompt_tokens, "latency_ms": a.latency_ms,
                      "used_brief": a.used_brief, "citations": len(a.citations)})
    n = len(items)
    correct = sum(i["correct"] for i in items)
    res = {"n": n, "correct": correct, "accuracy": correct / n if n else 0.0,
           "use_briefs": use_briefs, "items": items}
    if record:
        app.index.add_eval_run("accuracy", res)
    return res


def run_efficiency(app: App, groups: Sequence[str]) -> dict[str, Any]:
    with_b = run_accuracy(app, groups, use_briefs=True, record=False)
    without = run_accuracy(app, groups, use_briefs=False, record=False)

    def summary(r: dict[str, Any]) -> dict[str, Any]:
        toks = [i["prompt_tokens"] for i in r["items"] if i["prompt_tokens"] is not None]
        return {"accuracy": r["accuracy"],
                "avg_prompt_tokens": mean(toks) if toks else None,
                "avg_latency_ms": mean(i["latency_ms"] for i in r["items"]) if r["items"] else None,
                "brief_hit_rate": mean(i["used_brief"] for i in r["items"]) if r["items"] else None}

    res = {"with_briefs": summary(with_b), "without_briefs": summary(without), "n": with_b["n"]}
    app.index.add_eval_run("efficiency", res)
    return res
