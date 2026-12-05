"""A deterministic stand-in for the LLM, for tests and offline demos of the pipeline.

``ScriptedLLM`` answers each purpose with a rule:

* **extract** -- scripted candidates keyed by a substring of a chunk. Each script entry names
  the verbatim quote, so the grounding check runs for real.
* **consolidate** -- a title-based heuristic (or a function you pass): same title and same
  body is MERGE; same title, different body, newer evidence is SUPERSEDE; same title,
  different body, same date is CONTRADICT; otherwise ADD.
* **brief / probe / judge / answer** -- simple, faithful transformations of their input.

It never calls a network and records how many calls each purpose received.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Callable
from typing import Any, TypeVar

from pydantic import BaseModel

from .llm import Role, TextResult
from .prompts import (
    BriefOut,
    BriefQA,
    ConsolidationOut,
    JudgeOut,
    ProbeOut,
)

T = TypeVar("T", bound=BaseModel)

_CHUNK = re.compile(r"\[(C\d+)\][^\n]*\n(?:\[WARNING[^\n]*\]\n)?<<<\n(.*?)\n>>>", re.S)


def _norm_title(t: str) -> str:
    return " ".join(t.lower().split())


def default_consolidate(payload: dict[str, Any]) -> ConsolidationOut:
    cand = payload["candidate"]
    for ex in payload["existing"]:
        if _norm_title(ex["title"]) != _norm_title(cand["title"]):
            continue
        if " ".join(ex["body"].split()) == " ".join(cand["body"].split()):
            return ConsolidationOut(op="MERGE", target_ids=[ex["id"]], rationale="same statement")
        cd, ed = cand.get("evidence_date"), ex.get("evidence_date")
        if cd and ed and cd > ed:
            return ConsolidationOut(op="SUPERSEDE", target_ids=[ex["id"]],
                                    rationale="newer statement of the same thing")
        if cd and ed and cd < ed:
            return ConsolidationOut(op="SUPERSEDE", target_ids=[ex["id"]],
                                    rationale="(deliberately wrong direction, for the guard)")
        return ConsolidationOut(op="CONTRADICT", target_ids=[ex["id"]],
                                rationale="same subject, different claim, same date")
    return ConsolidationOut(op="ADD", target_ids=["none"], rationale="new subject")


class ScriptedLLM:
    def __init__(
        self,
        extract: dict[str, list[dict[str, Any]]] | None = None,
        consolidate: Callable[[dict[str, Any]], ConsolidationOut] | None = None,
        judge: Callable[[str], bool] | None = None,
        assistant: Callable[[str], dict[str, Any]] | None = None,
    ) -> None:
        self.extract_rules = extract or {}
        self.consolidate_fn = consolidate or default_consolidate
        self.judge_fn = judge or (lambda _user: True)
        # The operator agent: given the turn's prompt, the next step as a dict
        # ({"action": ..., "args": {...}, "message": ...}).
        self.assistant_fn = assistant or (lambda _user: {"action": "reply", "message": "ok"})
        self.calls: Counter[str] = Counter()

    def json(self, role: Role, system: str, user: str, schema: type[T], *, purpose: str,
             cache: bool = True, max_tokens: int | None = None) -> T:
        self.calls[purpose] += 1
        out: BaseModel
        if purpose == "assistant":
            return schema.model_validate(self.assistant_fn(user))
        if purpose == "extract":
            cands: list[dict[str, Any]] = []
            for label, text in _CHUNK.findall(user):
                for needle, scripted in self.extract_rules.items():
                    if needle in text:
                        for s in scripted:
                            c = {k: v for k, v in s.items() if k != "quote"}
                            c["evidence"] = [{"chunk": label, "quote": s["quote"]}]
                            cands.append(c)
            return schema.model_validate({"candidates": cands})
        if purpose == "consolidate":
            out = self.consolidate_fn(json.loads(user))
        elif purpose == "brief":
            ids = re.findall(r"^\[([^\]]+)\]", user, re.M)
            titles = re.findall(r"^\[[^\]]+\] \([^)]*\) (.+)$", user, re.M)
            out = BriefOut(summary="Topic summary: " + "; ".join(titles),
                           questions=[BriefQA(question=f"What about {t}?", answer=t,
                                              unit_ids=[i]) for i, t in zip(ids, titles,
                                                                            strict=False)])
        elif purpose == "probe":
            title = user.split("\n", 1)[0].removeprefix("Title: ")
            body = user.split("\n\n", 1)[1] if "\n\n" in user else title
            out = ProbeOut(question=f"What do we know about {title.lower()}?", answer=body)
        elif purpose == "judge":
            out = JudgeOut(correct=self.judge_fn(user), reason="scripted")
        else:
            raise ValueError(f"ScriptedLLM has no rule for purpose {purpose!r}")
        return schema.model_validate(out.model_dump())

    def model_id(self, role: Role, purpose: str) -> str:
        return f"scripted-{role}"

    def text(self, role: Role, system: str, user: str, *, purpose: str,
             cache: bool = False) -> TextResult:
        self.calls[purpose] += 1
        m = re.search(r"\[1\] [A-Z]+[^\n]*\n(.+?)(?:\n\n\[\d+\]|\n\nQuestion:)", user, re.S)
        if not m:
            return TextResult(text="I don't know.", prompt_tokens=len(user) // 4,
                              completion_tokens=3)
        first = m.group(1).strip().split("\n")[0]
        return TextResult(text=f"{first} [1]", prompt_tokens=len(user) // 4,
                          completion_tokens=len(first) // 4)
