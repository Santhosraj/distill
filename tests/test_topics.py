"""One topic name per subject: no kind names or placeholders, one spelling per subject, and
the organization's own aliases -- for new knowledge and, with `distill topics tidy`, for what
already exists."""

from __future__ import annotations

from pathlib import Path

from distill.app import App
from distill.config import TopicsConfig
from distill.model import Change, ChangeStatus, Kind, KnowledgeUnit, Op, UnitStatus
from distill.prompts import EXTRACT_SYSTEM
from distill.sleep.anticipate import brief_id
from distill.sleep.cycle import run_sleep
from distill.testing import ScriptedLLM
from distill.topics import TopicNamer, tidy_topics
from distill.wake.ingest import ingest


def test_kind_names_and_placeholders_are_not_topics() -> None:
    n = TopicNamer(TopicsConfig())
    assert n.names(["Fact", "procedure", "data_access", "Glossary", "decisions", "misc"]) == []
    assert n.names(["fact", "Expenses"]) == ["expenses"]


def test_one_spelling_per_subject_the_one_in_use() -> None:
    n = TopicNamer(TopicsConfig(), known=["dashboards", "vendor", "policy"])
    assert n.names(["dashboard"]) == ["dashboards"]
    assert n.names(["Vendors", "vendor"]) == ["vendor"]
    assert n.names(["policies"]) == ["policy"]
    assert n.names(["test-certificates"]) == ["test-certificates"]   # new: kept as given
    assert n.names(["test-certificate"]) == ["test-certificates"]    # ...and now in use
    assert n.names(["process", "status", "analysis"]) == ["process", "status", "analysis"]


def test_the_organizations_aliases_and_ignores() -> None:
    cfg = TopicsConfig(aliases={"law": "legal", "Purchasing": "procurement"}, ignore=["data"])
    n = TopicNamer(cfg)
    assert n.names(["Law", "purchasing", "data", "pricing"]) == ["legal", "procurement",
                                                                 "pricing"]


def test_the_extraction_prompt_asks_for_the_subject_not_the_kind() -> None:
    assert '"fact"' in EXTRACT_SYSTEM and "Never the kind of knowledge" in EXTRACT_SYSTEM


def test_new_knowledge_is_named_by_the_rules(app: App, llm: ScriptedLLM,
                                             acme_dir: Path) -> None:
    ingest(app)
    run_sleep(app)
    assert "expenses" in app.index.all_topics()
    llm.extract_rules["Hotel stays are capped"] = [{
        "kind": "fact", "title": "Hotel stay cap", "body": "Hotel stays are capped at $200.",
        "quote": "Hotel stays are capped at $200 per night", "topics": ["Fact", "Expense"],
        "confidence": 0.9, "effective_date": None}]
    (acme_dir / "docs" / "hotels.md").write_text(
        "# Hotels\n\nHotel stays are capped at $200 per night.\n", encoding="utf-8")
    ingest(app)
    run_sleep(app)
    hotel = next(u for u in app.index.units() if u.title == "Hotel stay cap")
    assert hotel.topics == ["expenses"]


def _unit(uid: str, topics: list[str], **kw: object) -> KnowledgeUnit:
    return KnowledgeUnit(id=uid, kind=Kind.FACT, title=f"Unit {uid}", body=f"Body of {uid}.",
                         topics=topics, confidence=0.9, **kw)  # type: ignore[arg-type]


def test_tidy_shows_then_applies_the_rules_to_existing_knowledge(app: App) -> None:
    for i in range(3):
        app.save_unit(_unit(f"ku_dash{i}", ["dashboards"]))
    app.save_unit(_unit("ku_one", ["dashboard", "fact"], version=4))
    app.save_unit(_unit("ku_kindonly", ["glossary"]))
    app.save_unit(_unit("ku_fine", ["pricing"]))
    app.save_unit(KnowledgeUnit(id=brief_id("fact", ("everyone",)), kind=Kind.BRIEF,
                                title="Brief: fact", body="...", topics=["fact"]))
    pending = Change(run_id="run_x", op=Op.ADD, unit=_unit("ku_new", ["Dashboard"]),
                     rationale="r", confidence=0.9, needs_review=True)
    app.index.save_change(pending)

    dry = tidy_topics(app, apply=False)
    assert dry.units == 2 and dry.untopiced == 1
    assert dry.renamed[("dashboard", "dashboards")] == 1
    assert dry.dropped == {"fact": 1, "glossary": 1}
    assert dry.changes == 1 and dry.briefs_archived == 1
    assert app.index.unit("ku_one").topics == ["dashboard", "fact"], "a dry run writes nothing"  # type: ignore[union-attr]

    tidy_topics(app, apply=True)
    one = app.index.unit("ku_one")
    assert one is not None and one.topics == ["dashboards"]
    assert one.version == 4, "metadata only: pending decisions about it do not go stale"
    assert "dashboards" in app.store.path_for(one).read_text(encoding="utf-8")
    assert app.index.unit("ku_kindonly").topics == []  # type: ignore[union-attr]
    assert app.index.unit("ku_fine").topics == ["pricing"]  # type: ignore[union-attr]
    assert app.index.change(pending.id).unit.topics == ["dashboards"]  # type: ignore[union-attr]
    brief = app.index.unit(brief_id("fact", ("everyone",)))
    assert brief is not None and brief.status == UnitStatus.ARCHIVED
    assert app.index.changes(status=ChangeStatus.PENDING)
    assert tidy_topics(app, apply=False).units == 0, "nothing left to tidy"
