"""Weight-level consolidation: LoRA fine-tuning on the dream data, adopted only if it helps.

SLEEP's last step moves knowledge from the short-term store into the weights, and keeps the
result only if rehearsal shows nothing was forgotten. This module does that for an
open-weight Hugging Face model:

1. **data** -- the dream export (probe and brief Q&A grounded in curated units), split by
   question into a training set and a held-out set of phrasings the model never trains on;
2. **train** -- a LoRA adapter, loss only on the assistant's answer tokens;
3. **gate** -- base and adapted model answer, *without any retrieved context*, (a) the
   training questions, (b) the held-out questions and (c) a small set of general questions
   that have nothing to do with the organization. The curator's LLM judges every answer
   against its reference. The adapter is recommended for adoption only if it learned most
   of the training questions (a), got clearly better on phrasings it never saw (b) -- a model
   that only repeats its training answers is worse than looking them up -- and did not
   forget general ability beyond a tolerance (c), the catastrophic-forgetting check. With
   too few held-out questions to tell, the verdict is "not enough data", never "adopt".

Weights cannot enforce access control, so train only on what everyone may read: the dream
export already restricts itself to ``everyone`` units by default.

Any open-weight causal language model on the Hugging Face hub works as the base (Qwen,
Llama, Mistral, Gemma, Phi ...); models served only behind an API cannot be trained this way.

Needs ``pip install 'distill[train]'`` (torch, transformers, peft). A 0.5B-1.5B model trains
on a 4 GB GPU; a CPU works for small data and small models, slowly.
"""

from __future__ import annotations

import json
import random
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from ..errors import DistillError

Messages = list[dict[str, str]]

GENERAL_PROBES: list[tuple[str, str]] = [
    ("What is the capital of France?", "Paris"),
    ("What is 12 multiplied by 12?", "144"),
    ("Which gas do plants take in from the air for photosynthesis?", "Carbon dioxide"),
    ("Who wrote the play Romeo and Juliet?", "William Shakespeare"),
    ("How many days are there in a leap year?", "366"),
    ("At sea level, at what temperature in Celsius does water boil?", "100 degrees Celsius"),
]


@dataclass
class LoraSettings:
    base_model: str = "Qwen/Qwen2.5-0.5B-Instruct"
    epochs: int = 3
    learning_rate: float = 2e-4
    rank: int = 16
    alpha: int = 32
    dropout: float = 0.05
    max_len: int = 512
    grad_accum: int = 4
    eval_fraction: float = 0.2
    max_new_tokens: int = 160
    general_drop_tolerance: float = 0.17
    """Share of general questions the adapter may newly fail before it is rejected (one in
    six by default: small models are noisy)."""
    min_trained: float = 0.5
    """Accuracy the adapter must reach on the questions it trained on."""
    min_held_out_gain: float = 0.2
    """How much better than the base model it must do on held-out phrasings."""
    min_held_out: int = 20
    """Fewer held-out questions than this cannot show generalization: not enough data."""
    seed: int = 0


@dataclass
class EvalScores:
    trained: float = 0.0
    held_out: float = 0.0
    general: float = 0.0
    n_trained: int = 0
    n_held_out: int = 0
    n_general: int = 0


@dataclass
class TrainReport:
    settings: LoraSettings
    adapter_dir: str
    train_examples: int
    held_out_examples: int
    losses: list[float] = field(default_factory=list)
    base: EvalScores | None = None
    adapted: EvalScores | None = None
    adopt: bool | None = None
    verdict: str | None = None
    """``adopt``, ``reject`` or ``not_enough_data``."""
    reasons: list[str] = field(default_factory=list)


# -- data ------------------------------------------------------------------------------------------

def load_rows(path: Path) -> list[Messages]:
    rows: list[Messages] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            msgs = json.loads(line)["messages"]
            if msgs and msgs[-1]["role"] == "assistant":
                rows.append(msgs)
    return rows


def split_rows(rows: Sequence[Messages], fraction: float, seed: int
               ) -> tuple[list[Messages], list[Messages]]:
    """Hold out a share of *questions* (never a question that also appears in training)."""
    by_q: dict[str, list[Messages]] = {}
    for r in rows:
        by_q.setdefault(r[-2]["content"].strip().lower(), []).append(r)
    questions = sorted(by_q)
    random.Random(seed).shuffle(questions)  # noqa: S311 -- data split, not security
    n_out = int(len(questions) * fraction) if len(questions) >= 5 else 0
    held = [r for q in questions[:n_out] for r in by_q[q]]
    train = [r for q in questions[n_out:] for r in by_q[q]]
    return train, held


def _ids(encoded: Any) -> Any:
    """``apply_chat_template`` returns ids or, in newer transformers, a mapping holding them."""
    if hasattr(encoded, "keys") and "input_ids" in encoded:
        return encoded["input_ids"]
    return encoded


def encode(tokenizer: Any, messages: Messages, max_len: int) -> tuple[list[int], list[int]]:
    """Token ids and labels for one conversation; only the final answer is learned."""
    prompt = list(_ids(tokenizer.apply_chat_template(messages[:-1], add_generation_prompt=True,
                                                     tokenize=True)))
    full = list(_ids(tokenizer.apply_chat_template(messages, tokenize=True)))
    n = len(prompt) if full[: len(prompt)] == prompt else min(len(prompt), len(full) - 1)
    labels = [-100] * n + full[n:]
    return full[:max_len], labels[:max_len]


ADOPT, REJECT, NOT_ENOUGH_DATA = "adopt", "reject", "not_enough_data"
_EPS = 1e-9


def gate(base: EvalScores, adapted: EvalScores, settings: LoraSettings
         ) -> tuple[str, list[str]]:
    """The adoption verdict and one line per rule, each saying whether it passed."""
    reasons: list[str] = []
    failed = False

    def check(ok: bool, good: str, bad: str) -> None:
        nonlocal failed
        failed = failed or not ok
        reasons.append(("pass: " + good) if ok else ("fail: " + bad))

    check(adapted.trained + _EPS >= settings.min_trained and adapted.trained > base.trained,
          f"learned: {base.trained:.2f} -> {adapted.trained:.2f} on trained questions",
          f"learned too little: {adapted.trained:.2f} on trained questions (base "
          f"{base.trained:.2f}, need {settings.min_trained:.2f})")
    gain = adapted.held_out - base.held_out
    check(gain + _EPS >= settings.min_held_out_gain,
          f"better on unseen phrasings: {base.held_out:.2f} -> {adapted.held_out:.2f}",
          f"no real gain on unseen phrasings: {base.held_out:.2f} -> {adapted.held_out:.2f} "
          f"(need +{settings.min_held_out_gain:.2f})")
    check(base.general - adapted.general <= settings.general_drop_tolerance + _EPS,
          f"general knowledge kept: {base.general:.2f} -> {adapted.general:.2f}",
          f"forgot general knowledge: {base.general:.2f} -> {adapted.general:.2f} "
          f"(tolerance {settings.general_drop_tolerance:.2f})")
    enough = adapted.n_held_out >= settings.min_held_out
    reasons.append(
        f"pass: {adapted.n_held_out} held-out questions" if enough else
        f"fail: not enough held-out questions: {adapted.n_held_out} (need "
        f"{settings.min_held_out}; rehearsal adds probes as the factory runs)")
    if failed:
        return REJECT, reasons
    return (ADOPT if enough else NOT_ENOUGH_DATA), reasons


# -- torch -----------------------------------------------------------------------------------------

def _require() -> tuple[Any, Any, Any]:
    try:
        import peft
        import torch
        import transformers
    except ImportError as e:
        raise DistillError("LoRA training needs torch, transformers and peft: "
                           "pip install 'distill[train]'") from e
    return torch, transformers, peft


def _device(torch: Any) -> tuple[str, Any]:
    if torch.cuda.is_available():
        dtype = torch.bfloat16 if torch.cuda.is_bf16_supported() else torch.float16
        return "cuda", dtype
    return "cpu", torch.float32


def train_adapter(settings: LoraSettings, rows: Sequence[Messages], out_dir: Path,
                  progress: Callable[[str], None] = print) -> list[float]:
    torch, transformers, peft = _require()
    torch.manual_seed(settings.seed)
    device, dtype = _device(torch)
    tok = transformers.AutoTokenizer.from_pretrained(settings.base_model)
    model = transformers.AutoModelForCausalLM.from_pretrained(settings.base_model,
                                                              dtype=dtype).to(device)
    model.gradient_checkpointing_enable()
    model.enable_input_require_grads()
    model = peft.get_peft_model(model, peft.LoraConfig(
        r=settings.rank, lora_alpha=settings.alpha, lora_dropout=settings.dropout,
        target_modules="all-linear", task_type="CAUSAL_LM"))
    examples = [encode(tok, r, settings.max_len) for r in rows]
    examples = [e for e in examples if any(t != -100 for t in e[1])]
    if not examples:
        raise DistillError("no usable training examples (are answers longer than max_len?)")
    opt = torch.optim.AdamW([p for p in model.parameters() if p.requires_grad],
                            lr=settings.learning_rate)
    rng = random.Random(settings.seed)  # noqa: S311
    losses: list[float] = []
    model.train()
    for epoch in range(settings.epochs):
        order = list(range(len(examples)))
        rng.shuffle(order)
        total = 0.0
        for step, i in enumerate(order, 1):
            ids, labels = examples[i]
            out = model(input_ids=torch.tensor([ids], device=device),
                        labels=torch.tensor([labels], device=device))
            (out.loss / settings.grad_accum).backward()
            total += float(out.loss.detach())
            if step % settings.grad_accum == 0 or step == len(order):
                opt.step()
                opt.zero_grad()
        losses.append(total / len(order))
        progress(f"epoch {epoch + 1}/{settings.epochs}: loss {losses[-1]:.4f}")
    out_dir.mkdir(parents=True, exist_ok=True)
    model.save_pretrained(str(out_dir))
    tok.save_pretrained(str(out_dir))
    return losses


def generate(settings: LoraSettings, adapter_dir: Path | None, conversations: Sequence[Messages]
             ) -> list[str]:
    """Answers from the base model, or base plus adapter, with no retrieved context."""
    torch, transformers, peft = _require()
    device, dtype = _device(torch)
    tok = transformers.AutoTokenizer.from_pretrained(settings.base_model)
    model = transformers.AutoModelForCausalLM.from_pretrained(settings.base_model,
                                                              dtype=dtype).to(device)
    if adapter_dir is not None:
        model = peft.PeftModel.from_pretrained(model, str(adapter_dir)).to(device)
    model.eval()
    answers: list[str] = []
    for conv in conversations:
        ids = _ids(tok.apply_chat_template(conv, add_generation_prompt=True,
                                           return_tensors="pt"))
        with torch.no_grad():
            out = model.generate(ids.to(device), max_new_tokens=settings.max_new_tokens,
                                 do_sample=False, pad_token_id=tok.eos_token_id)
        answers.append(tok.decode(out[0][ids.shape[1]:], skip_special_tokens=True).strip())
    return answers


# -- the whole loop ------------------------------------------------------------------------------

Judge = Callable[[str, str, str], bool]
"""(question, reference answer, candidate answer) -> correct?"""


def _score(settings: LoraSettings, adapter: Path | None, sets: dict[str, list[Messages]],
           judge: Judge) -> EvalScores:
    s = EvalScores()
    for name, convs in sets.items():
        if not convs:
            continue
        answers = generate(settings, adapter, [c[:-1] for c in convs])
        right = sum(judge(c[-2]["content"], c[-1]["content"], a)
                    for c, a in zip(convs, answers, strict=True))
        setattr(s, name, right / len(convs))
        setattr(s, f"n_{name}", len(convs))
    return s


def run(settings: LoraSettings, data: Path, out_dir: Path, judge: Judge | None,
        progress: Callable[[str], None] = print, max_eval: int = 40) -> TrainReport:
    rows = load_rows(data)
    if not rows:
        raise DistillError(f"{data} holds no training examples; run `distill sleep` first so "
                           "there are probes and briefs to learn from")
    train, held = split_rows(rows, settings.eval_fraction, settings.seed)
    progress(f"{len(train)} training examples, {len(held)} held out; base {settings.base_model}")
    losses = train_adapter(settings, train, out_dir, progress)
    rep = TrainReport(settings=settings, adapter_dir=str(out_dir), train_examples=len(train),
                      held_out_examples=len(held), losses=losses)
    if judge is not None:
        system = train[0][0] if train and train[0][0]["role"] == "system" else None
        general = [[*([system] if system else []), {"role": "user", "content": q},
                    {"role": "assistant", "content": a}] for q, a in GENERAL_PROBES]
        rng = random.Random(settings.seed)  # noqa: S311
        sets = {"trained": rng.sample(train, min(max_eval, len(train))),
                "held_out": held[:max_eval], "general": general}
        progress("rehearsal: base model")
        rep.base = _score(settings, None, sets, judge)
        progress("rehearsal: adapted model")
        rep.adapted = _score(settings, out_dir, sets, judge)
        rep.verdict, rep.reasons = gate(rep.base, rep.adapted, settings)
        rep.adopt = rep.verdict == ADOPT
    (out_dir / "distill_report.json").write_text(
        json.dumps(asdict(rep), indent=2, default=str), encoding="utf-8")
    return rep
