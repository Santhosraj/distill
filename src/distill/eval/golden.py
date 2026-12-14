"""Golden-set evaluation.

The golden set has two parts:

* ``golden.yaml`` (next to distill.yaml): questions with known answers, written by the team;
* **approved corrections**: every flag whose fix a reviewer approved adds the corrected unit's
  question and answer (its rehearsal probe), for as long as that unit stays active. A mistake
  someone took the trouble to report is the kind most worth checking again.

Two measurements:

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
from ..model import ChangeStatus, UnitStatus
from ..serve.answer import answer
from ..sleep.rehearse import ensure_probes, judge


class GoldenItem(BaseModel):
    question: str
    expected: str
    groups: list[str] = Field(default_factory=list)
    origin: str = "golden.yaml"
    """Where the item came from: ``golden.yaml``, or ``flag <signal id>``."""


def load_golden(app: App) -> list[GoldenItem]:
    """The team's questions from ``golden.yaml``; none if there is no such file."""
    path = app.cfg.resolve(app.cfg.golden_path)
    if not path.exists():
        return []
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or []
    return [GoldenItem.model_validate(r) for r in raw]


def from_flags(app: App) -> list[GoldenItem]:
    """One item per flag whose fix a reviewer approved, while the corrected unit is active:
    its rehearsal probe's question, with the probe's answer as the expected one, asked as
    the unit's audience. Probes are written here for units approved outside a sleep."""
    found: dict[str, tuple[str, list[str]]] = {}
    units = []
    for c in app.index.changes(status=ChangeStatus.APPLIED):
        if not c.signal_id or c.unit is None or c.unit.id in found:
            continue
        u = app.index.unit(c.unit.id)
        if u is None or u.status != UnitStatus.ACTIVE or not u.acl:
            continue
        found[u.id] = (c.signal_id, list(u.acl))
        units.append(u)
    ensure_probes(app, units)
    items = []
    for uid, (signal_id, acl) in found.items():
        p = app.index.probe_for(uid)
        if p is not None:
            items.append(GoldenItem(question=p["question"], expected=p["answer"], groups=acl,
                                    origin=f"flag {signal_id}"))
    return items


def golden_set(app: App) -> list[GoldenItem]:
    """``golden.yaml`` plus approved corrections, without repeating a question."""
    out: dict[str, GoldenItem] = {}
    for g in [*load_golden(app), *from_flags(app)]:
        out.setdefault(" ".join(g.question.lower().split()), g)
    if not out:
        raise ConfigError(
            f"no golden set: add questions with expected answers to "
            f"{app.cfg.resolve(app.cfg.golden_path)}, or approve a fix that came from a flag")
    return list(out.values())


def run_accuracy(app: App, groups: Sequence[str], *, use_briefs: bool = True,
                 record: bool = True) -> dict[str, Any]:
    items: list[dict[str, Any]] = []
    for g in golden_set(app):
        a = answer(app, g.question, g.groups or list(groups), use_briefs=use_briefs, log=False)
        v = judge(app, g.question, g.expected, a.text)
        items.append({"question": g.question, "expected": g.expected, "answer": a.text,
                      "origin": g.origin,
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
