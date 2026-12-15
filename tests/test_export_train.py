"""The OKF export and the LoRA trainer's data handling and adoption gate."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from distill.app import App
from distill.export import export_okf
from distill.model import ChangeStatus, Op
from distill.sleep.cycle import run_sleep
from distill.sleep.review import approve
from distill.train.lora import (
    ADOPT,
    NOT_ENOUGH_DATA,
    REJECT,
    EvalScores,
    LoraSettings,
    encode,
    gate,
    load_rows,
    split_rows,
)
from distill.wake.ingest import ingest


def _front(path: Path) -> tuple[dict[str, Any], str]:
    text = path.read_text(encoding="utf-8")
    _, front, body = text.split("---\n", 2)
    return yaml.safe_load(front), body


def test_okf_bundle(app: App, tmp_path: Path) -> None:
    ingest(app)
    run_sleep(app)
    sup = next(c for c in app.index.changes(status=ChangeStatus.PENDING) if c.op == Op.SUPERSEDE)
    approve(app, sup.id, "finance-lead")

    out = tmp_path / "okf"
    n = export_okf(app, out, include_history=True)
    assert n > 0
    root, listing = _front(out / "index.md")
    assert root["okf_version"] == "0.3" and "Acme" in root["title"]
    assert "](playbooks/" in listing or "](facts/" in listing

    concepts = {p: _front(p) for p in out.rglob("*.md") if p.name not in ("index.md", "log.md")}
    assert len(concepts) == n
    for front, _ in concepts.values():
        assert front["type"]  # the one key OKF requires
        assert front["status"] in ("stable", "draft", "deprecated")
        assert all("resource" in s for s in front.get("sources", []))
    # Private knowledge is not exported to an everyone-readable bundle.
    assert not any("leadership" in f.get("x-distill-acl", []) for f, _ in concepts.values())

    meal = {p: f for p, (f, _) in concepts.items() if f["title"] ==
            "Travel meal reimbursement limit"}
    current = next(f for f in meal.values() if f["status"] == "stable")
    old = next(f for f in meal.values() if f["status"] == "deprecated")
    assert old["superseded_by"].startswith("/facts/")
    assert (out / old["superseded_by"].lstrip("/")).exists()
    # Human approval is a verification event; an auto-applied unit has none (unverified).
    assert current["verified"][0]["by"] == "human:finance-lead"
    assert "verified" not in old
    _, body = concepts[next(p for p, f in meal.items() if f["status"] == "stable")]
    assert "[^s1]:" in body and "Sources: [^s1]" in body
    assert (out / "log.md").read_text(encoding="utf-8").startswith("# Change log")


class _Tok:
    """A stand-in tokenizer: one token per word, role markers as tokens."""

    def apply_chat_template(self, messages: list[dict[str, str]], add_generation_prompt: bool =
                            False, tokenize: bool = True) -> list[int]:
        ids: list[int] = []
        for m in messages:
            ids += [1, len(m["role"])] + [hash(w) % 1000 + 10 for w in m["content"].split()]
        return [*ids, 1, 9] if add_generation_prompt else ids


def test_encode_masks_prompt() -> None:
    msgs = [{"role": "user", "content": "how do we deploy"},
            {"role": "assistant", "content": "run make deploy billing"}]
    ids, labels = encode(_Tok(), msgs, 512)
    assert len(ids) == len(labels)
    learned = [t for t in labels if t != -100]
    assert 0 < len(learned) <= 2 + 4  # only the answer (and its role marker) is learned
    ids_short, labels_short = encode(_Tok(), msgs, 5)
    assert len(ids_short) == len(labels_short) == 5


def test_split_holds_out_whole_questions(tmp_path: Path) -> None:
    rows = []
    for i in range(10):
        for _ in range(2):  # the same question twice: both copies must land on one side
            rows.append({"messages": [{"role": "system", "content": "s"},
                                      {"role": "user", "content": f"Q{i}?"},
                                      {"role": "assistant", "content": f"A{i}"}]})
    p = tmp_path / "d.jsonl"
    p.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
    train, held = split_rows(load_rows(p), 0.2, seed=1)
    assert len(held) == 4 and len(train) == 16
    assert not {r[1]["content"] for r in held} & {r[1]["content"] for r in train}
    assert split_rows(load_rows(p)[:4], 0.5, 0)[1] == []  # too few questions to hold any out


def _s(trained: float, held: float, general: float, n_held: int = 20) -> EvalScores:
    return EvalScores(trained, held, general, 40, n_held, 6)


@pytest.mark.parametrize(("base", "adapted", "verdict"), [
    (_s(0.0, 0.0, 1.0), _s(0.8, 0.4, 1.0), ADOPT),
    (_s(0.0, 0.0, 1.0), _s(0.8, 0.4, 5 / 6), ADOPT),            # one general miss is noise
    (_s(0.0, 0.0, 1.0), _s(0.3, 0.4, 1.0), REJECT),             # learned too little
    (_s(0.6, 0.0, 1.0), _s(0.6, 0.4, 1.0), REJECT),             # learned nothing new
    (_s(0.0, 0.1, 1.0), _s(0.9, 0.2, 1.0), REJECT),             # memorized, no real gain
    (_s(0.0, 0.0, 1.0), _s(0.9, 0.4, 0.5), REJECT),             # forgot
    (_s(0.0, 0.0, 1.0), _s(0.8, 0.4, 1.0, n_held=8), NOT_ENOUGH_DATA),
    # The trial on a real factory: 6 of 40 memorized, nothing on unseen phrasings.
    (_s(0.0, 0.0, 1.0, n_held=14), _s(0.15, 0.0, 1.0, n_held=14), REJECT),
])
def test_adoption_gate(base: EvalScores, adapted: EvalScores, verdict: str) -> None:
    got, reasons = gate(base, adapted, LoraSettings(base_model="m"))
    assert got == verdict
    assert len(reasons) == 4
    assert all(r.startswith(("pass: ", "fail: ")) for r in reasons)
    if verdict != ADOPT:
        assert any(r.startswith("fail: ") for r in reasons)


def test_adoption_gate_thresholds_are_settings() -> None:
    loose = LoraSettings(base_model="m", min_trained=0.1, min_held_out_gain=0.0, min_held_out=10)
    assert gate(_s(0.0, 0.0, 1.0, 14), _s(0.15, 0.0, 1.0, 14), loose)[0] == ADOPT
