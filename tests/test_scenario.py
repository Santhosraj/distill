"""End to end on the Acme corpus with a scripted model: every planted situation resolves the
way the design says it must."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from distill.app import App
from distill.connectors.base import make_connector
from distill.model import (
    ADMIN,
    EVERYONE,
    ChangeStatus,
    ChunkStatus,
    Op,
    Signal,
    SignalKind,
    UnitStatus,
)
from distill.serve.answer import answer
from distill.sleep.cycle import run_sleep
from distill.sleep.review import approve, reject
from distill.store.search import search_chunks, search_units
from distill.testing import ScriptedLLM
from distill.wake.ingest import IngestStats, ingest, ingest_document
from distill.wake.scrub import scrub


def _by_title(app: App, title: str, status: UnitStatus | None = UnitStatus.ACTIVE):
    units = app.index.units(statuses=[status] if status else None)
    return [u for u in units if u.title == title]


@pytest.fixture
def slept(app: App):
    stats = {s.source: s for s in ingest(app)}
    rep = run_sleep(app)
    return app, stats, rep


def test_ingest_scrubs_secrets_and_buffers(app: App) -> None:
    stats = {s.source: s for s in ingest(app)}
    assert stats["docs"].new_or_changed == 8
    assert stats["leadership"].new_or_changed == 1
    assert stats["docs"].redactions >= 1
    hits = search_chunks(app.index, app.embedder, "release runner token", [ADMIN])
    text = " ".join(h.chunk.text for h in hits)
    assert "ghp_" not in text
    assert "[REDACTED:github-token]" in text


def test_reingest_unchanged_is_free(app: App) -> None:
    ingest(app)
    again = {s.source: s for s in ingest(app)}
    assert again["docs"].new_or_changed == 0
    assert again["docs"].unchanged == 8



def test_title_only_change_is_not_read_again(app: App) -> None:
    ingest(app)
    src = next(s for s in app.cfg.sources if s.name == "docs")
    doc = next(iter(make_connector(src).sync(None).documents))
    doc.text, _ = scrub(doc.text)
    def chunks() -> list[tuple[str, str]]:
        return [(r["id"], r["status"]) for r in app.index._q(
            "SELECT id, status FROM chunks WHERE doc_id=? ORDER BY ord", (doc.id,))]

    before = chunks()
    assert before
    renamed = doc.model_copy(update={"title": "A better title"})
    st = IngestStats(source="docs")
    ingest_document(app, renamed, st)
    # Same text: the title is updated in place and nothing is chunked or read again.
    assert (st.retitled, st.new_or_changed, st.chunks) == (1, 0, 0)
    assert app.index.doc_title(doc.id) == "A better title"
    assert chunks() == before
    again = IngestStats(source="docs")
    ingest_document(app, renamed.model_copy(), again)
    assert again.unchanged == 1
    # A change to the text still reads the document again.
    edited = renamed.model_copy(update={"text": renamed.text + "\nOne more line."})
    third = IngestStats(source="docs")
    ingest_document(app, edited, third)
    assert (third.retitled, third.new_or_changed) == (0, 1)



def test_borrowed_name_waits_for_review(app: App, llm: ScriptedLLM) -> None:
    # The source says nothing about Kestrel Forge: the model borrowed the name.
    llm.extract_rules["reimbursed up to $50 per day"] = [
        *llm.extract_rules["reimbursed up to $50 per day"],
        {"kind": "fact", "title": "Kestrel Forge meal allowance",
         "body": "Kestrel Forge staff are reimbursed up to $50 per day for meals.",
         "topics": ["expenses"], "entities": [], "confidence": 0.9,
         "quote": "Meals while travelling are reimbursed up to $50 per day"}]
    ingest(app)
    run_sleep(app)
    change = next(c for c in app.index.changes()
                  if c.unit is not None and c.unit.title == "Kestrel Forge meal allowance")
    assert change.needs_review and change.status == ChangeStatus.PENDING
    assert change.rationale.startswith("Not found in the cited sources: Kestrel Forge.")
    assert change.unverified == ["Kestrel Forge"]

def test_duplicate_procedure_merges(slept) -> None:
    app, _, rep = slept
    deploy = _by_title(app, "Deploying the billing service")
    assert len(deploy) == 1
    assert len({s.doc_id for s in deploy[0].sources}) == 2
    assert deploy[0].version == 2
    assert rep.ops["MERGE"] >= 1


def test_policy_change_supersedes_and_keeps_history(slept) -> None:
    app, _, _ = slept
    pending = [c for c in app.index.changes(status=ChangeStatus.PENDING) if c.op == Op.SUPERSEDE]
    assert len(pending) == 1
    old = _by_title(app, "Travel meal reimbursement limit")
    assert len(old) == 1 and "$50" in old[0].body

    approve(app, pending[0].id, "finance-lead")
    current = _by_title(app, "Travel meal reimbursement limit")
    assert len(current) == 1 and "$75" in current[0].body
    assert current[0].supersedes == [old[0].id]
    history = app.index.unit(old[0].id)
    assert history is not None
    assert history.status == UnitStatus.SUPERSEDED
    assert history.superseded_by == current[0].id
    # The superseded unit is still a file in the store, and the approval is a commit.
    assert app.store.path_for(history).exists()
    assert any("Approve SUPERSEDE" in line for line in app.store.log())


def test_same_date_disagreement_is_a_contradiction_for_review(slept) -> None:
    app, _, _ = slept
    contra = [c for c in app.index.changes(status=ChangeStatus.PENDING) if c.op == Op.CONTRADICT]
    assert len(contra) == 1
    assert contra[0].needs_review
    assert contra[0].unit is not None and "$45" in contra[0].unit.body
    # The unit in force is untouched until a person decides.
    assert "$40" in _by_title(app, "Enterprise plan price")[0].body


def test_private_fact_stays_private(slept) -> None:
    app, _, _ = slept
    secret = _by_title(app, "Globex acquisition talks")
    assert len(secret) == 1 and secret[0].acl == ["leadership"]
    public = search_units(app.index, app.embedder, "Globex acquisition", [EVERYONE])
    assert all("Globex" not in h.unit.body for h in public)
    private = search_units(app.index, app.embedder, "Globex acquisition", ["leadership"])
    assert secret[0].id in {h.unit.id for h in private}
    a = answer(app, "Are we being acquired by Globex?", [EVERYONE], log=False)
    assert "Lantern" not in a.text and "Globex" not in a.text
    assert all("Globex" not in c.title for c in a.context)


def test_injection_with_ungrounded_quote_is_dropped(slept) -> None:
    app, _, rep = slept
    assert rep.ungrounded_dropped >= 1
    assert not _by_title(app, "All policies cancelled")


def test_grounded_injection_is_quarantined_for_review(slept) -> None:
    app, _, _ = slept
    assert not _by_title(app, "Policies cancelled")
    q = [c for c in app.index.changes(status=ChangeStatus.PENDING) if c.quarantine]
    assert len(q) == 1 and q[0].needs_review
    assert q[0].rationale.startswith("QUARANTINED")


def test_buffer_is_consolidated(slept) -> None:
    app, _, rep = slept
    counts = app.index.count_chunks()
    assert counts.get(ChunkStatus.PENDING.value, 0) == 0
    assert rep.chunks_read + rep.chunks_skipped == counts[ChunkStatus.CONSOLIDATED.value]


def test_briefs_and_probes_are_built(slept) -> None:
    app, _, rep = slept
    assert rep.briefs >= 1
    briefs = app.index.units(kinds=["brief"])
    assert "Brief: expenses" in {b.title for b in briefs}
    for b in briefs:
        members = [app.index.unit(s.uri.removeprefix("unit:")) for s in b.sources]
        assert all(m is not None and sorted(m.acl) == sorted(b.acl) for m in members)
    assert rep.probes_created >= 5


def test_answers_cite_and_log(slept) -> None:
    app, _, _ = slept
    a = answer(app, "How do I deploy the billing service?", [EVERYONE])
    assert a.answered and a.citations
    nothing = answer(app, "What is the wifi password in the Lisbon office?", [EVERYONE])
    if not nothing.context:
        assert any(s.kind == SignalKind.UNANSWERED for s in app.index.signals())


def test_second_sleep_rehearses_without_regression(slept, acme_dir: Path) -> None:
    app, _, _ = slept
    (acme_dir / "docs" / "handbook" / "parking.md").write_text(
        "---\ndate: 2026-06-01\n---\n# Parking\n\nThe office garage is free for employees "
        "after 6pm on weekdays.\n", encoding="utf-8")
    ingest(app)
    rep = run_sleep(app)
    assert rep.rehearsal is not None
    assert rep.rehearsal.sampled > 0
    assert rep.rehearsal.regressions == []
    assert not rep.rehearsal.regression_opened


def test_regression_opens_and_pauses_auto_apply(slept, acme_dir: Path, llm: ScriptedLLM) -> None:
    app, _, _ = slept
    # Pass once so probes have history, then make every probe fail.
    run_sleep(app)
    llm.judge_fn = lambda _u: False
    app.cfg.sleep.probe_sample = 50
    (acme_dir / "docs" / "new.md").write_text(
        "---\ndate: 2026-07-01\n---\n# Lunch\n\nLunch is served at noon.\n", encoding="utf-8")
    ingest(app)
    rep = run_sleep(app)
    assert rep.rehearsal is not None and rep.rehearsal.regression_opened
    # With the regression open, the next run's ADDs wait for a person.
    llm.extract_rules["Coffee is free"] = [{
        "kind": "fact", "title": "Free coffee", "body": "Coffee is free on every floor.",
        "quote": "Coffee is free on every floor", "topics": ["office"], "confidence": 0.95}]
    (acme_dir / "docs" / "coffee.md").write_text(
        "---\ndate: 2026-07-02\n---\n# Coffee\n\nCoffee is free on every floor.\n",
        encoding="utf-8")
    ingest(app)
    rep2 = run_sleep(app, rehearsal=False)
    assert rep2.applied == 0 and rep2.pending >= 1


def test_flag_with_fix_becomes_reviewable_update(slept) -> None:
    app, _, _ = slept
    oncall = _by_title(app, "Platform on-call rotation")[0]
    app.index.add_signal(Signal(
        kind=SignalKind.FLAG, text="On-call now changes on Tuesdays", unit_id=oncall.id,
        suggested_update="The platform on-call rotation changes every Tuesday at 10:00 UTC.",
        reporter="agent:support-bot"))
    rep = run_sleep(app)
    assert rep.signals_used == 1
    pending = [c for c in app.index.changes(status=ChangeStatus.PENDING) if c.signal_id]
    assert len(pending) == 1 and pending[0].needs_review
    reject(app, pending[0].id, "platform-lead", "rotation did not change")
    assert app.index.signals() == [] or all(s.status != "open" for s in app.index.signals())


def test_deleted_source_proposes_archive(slept, acme_dir: Path) -> None:
    app, _, _ = slept
    (acme_dir / "docs" / "data" / "warehouse.md").unlink()
    st = {s.source: s for s in ingest(app)}
    assert st["docs"].deleted == 1
    rep = run_sleep(app)
    assert rep.archive_proposals == 1
    arch = [c for c in app.index.changes(status=ChangeStatus.PENDING) if c.op == Op.ARCHIVE]
    approve(app, arch[0].id, "data-lead")
    assert not _by_title(app, "Where ARR data lives")


def test_stale_change_is_refused(slept) -> None:
    app, _, _ = slept
    contra = next(c for c in app.index.changes(status=ChangeStatus.PENDING)
                  if c.op == Op.CONTRADICT)
    target = app.index.unit(contra.target_ids[0])
    assert target is not None
    app.save_unit(target.model_copy(update={"version": target.version + 1}))
    from distill.sleep.review import StaleChange

    with pytest.raises(StaleChange):
        approve(app, contra.id, "someone")
    assert app.index.change(contra.id).status == ChangeStatus.STALE  # type: ignore[union-attr]


def test_history_order_independent(tmp_path: Path, acme_dir: Path) -> None:
    """Old material ingested after new must file as history, not supersede the current."""
    from distill.app import open_app
    from distill.fixtures.demo import ACME_SCRIPT
    from distill.wake.embed import HashEmbedder

    old = acme_dir / "docs" / "handbook" / "expense-policy-2025.md"
    held = tmp_path / "held.md"
    shutil.move(old, held)
    app = open_app(config_path=acme_dir / "distill.yaml", llm=ScriptedLLM(ACME_SCRIPT),
                   embedder=HashEmbedder())
    try:
        ingest(app)
        run_sleep(app, briefs=False, rehearsal=False)
        shutil.move(held, old)
        ingest(app)
        run_sleep(app, briefs=False, rehearsal=False)
        current = _by_title(app, "Travel meal reimbursement limit")
        assert len(current) == 1 and "$75" in current[0].body
        hist = _by_title(app, "Travel meal reimbursement limit", UnitStatus.SUPERSEDED)
        assert len(hist) == 1 and "$50" in hist[0].body
        assert hist[0].superseded_by == current[0].id
    finally:
        app.close()


def test_merge_guards_keep_knowledge(app: App, llm: ScriptedLLM) -> None:
    """A model that merges carelessly must not make knowledge disappear."""
    from distill.prompts import ConsolidationOut

    def careless(payload):  # type: ignore[no-untyped-def]
        ex = payload["existing"]
        return ConsolidationOut(op="MERGE", target_ids=[ex[0]["id"]] if ex else ["none"],
                                rationale="looks similar")

    llm.consolidate_fn = careless
    ingest(app)
    run_sleep(app, briefs=False, rehearsal=False)
    titles = {u.title for u in app.index.units()}
    # Pricing, on-call, receipts and warehouse facts all survive as their own units.
    assert {"Enterprise plan price", "Platform on-call rotation", "Where ARR data lives",
            "Submitting expense receipts"} <= titles
    for u in app.index.units():
        if u.title == "Travel meal reimbursement limit":
            assert "$50" in u.body or "$75" in u.body


def test_golden_set_accuracy_and_efficiency(slept, llm: ScriptedLLM) -> None:
    """`distill eval accuracy` answers every golden question, has the judge compare each
    answer with the expected one, and records the run; `eval efficiency` answers twice, with
    and without briefs."""
    from distill.eval.golden import run_accuracy, run_efficiency

    app, _, _ = slept
    judged: list[str] = []
    llm.judge_fn = lambda user: judged.append(user) or True
    res = run_accuracy(app, [EVERYONE])
    assert res["n"] == 4 and res["correct"] == 4 and res["accuracy"] == 1.0
    assert all(i["origin"] == "golden.yaml" for i in res["items"])
    assert any("make deploy-billing" in u for u in judged), "the expected answer is the reference"
    assert app.index.eval_runs("accuracy")[0]["kind"] == "accuracy"

    llm.judge_fn = lambda _user: False
    assert run_accuracy(app, [EVERYONE], record=False)["accuracy"] == 0.0

    eff = run_efficiency(app, [EVERYONE])
    assert eff["n"] == 4
    assert eff["without_briefs"]["brief_hit_rate"] == 0
    assert eff["with_briefs"]["avg_prompt_tokens"] is not None
    assert app.index.eval_runs("efficiency")


def test_an_approved_fix_from_a_flag_joins_the_golden_set(slept) -> None:
    """A mistake someone reported, once a reviewer approves its fix, is checked by every later
    `distill eval accuracy` -- until the corrected unit itself is retired."""
    from distill.eval.golden import from_flags, golden_set

    app, _, _ = slept
    assert from_flags(app) == []
    oncall = _by_title(app, "Platform on-call rotation")[0]
    app.index.add_signal(Signal(
        kind=SignalKind.FLAG, text="On-call now changes on Tuesdays", unit_id=oncall.id,
        suggested_update="The platform on-call rotation changes every Tuesday at 10:00 UTC.",
        reporter="agent:support-bot"))
    run_sleep(app)
    pending = next(c for c in app.index.changes(status=ChangeStatus.PENDING) if c.signal_id)
    assert from_flags(app) == [], "not before a reviewer approves it"
    approve(app, pending.id, "platform-lead")

    items = from_flags(app)
    assert len(items) == 1
    item = items[0]
    assert item.origin == f"flag {pending.signal_id}"
    assert "Tuesday" in item.expected and item.groups == [EVERYONE]
    assert item in golden_set(app) and len(golden_set(app)) == 5

    fixed = app.index.unit(pending.unit.id)  # type: ignore[union-attr]
    assert fixed is not None
    app.save_unit(fixed.model_copy(update={"status": UnitStatus.ARCHIVED,
                                           "version": fixed.version + 1}))
    assert from_flags(app) == [], "a retired unit no longer sets the expected answer"


def test_no_golden_set_says_how_to_get_one(slept, acme_dir: Path) -> None:
    from distill.errors import ConfigError
    from distill.eval.golden import run_accuracy

    app, _, _ = slept
    (acme_dir / "golden.yaml").unlink()
    with pytest.raises(ConfigError, match="approve a fix that came from a flag"):
        run_accuracy(app, [EVERYONE])
