"""The human side: provenance, authoring, ownership and freshness, digest, experts -- and
their surfaces in the API and the Slack bot."""

from __future__ import annotations

from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from distill.app import App
from distill.config import ApiKeyConfig
from distill.errors import ReviewError
from distill.model import ADMIN, EVERYONE, ChangeStatus, Kind, Op, UnitStatus, utcnow
from distill.people.authoring import edit_unit, write_unit
from distill.people.digest import build_digest
from distill.people.experts import find_experts
from distill.people.lifecycle import is_stale, owner_of, stale_units, verify
from distill.serve.answer import gather_context
from distill.serve.api import create_app
from distill.serve.slackbot import respond
from distill.sleep.cycle import run_sleep
from distill.sleep.review import approve
from distill.wake.ingest import ingest


@pytest.fixture
def slept(app: App) -> App:
    ingest(app)
    run_sleep(app)
    return app


def _unit(app: App, title: str):  # type: ignore[no-untyped-def]
    return next(u for u in app.index.units() if u.title == title)


def test_units_record_what_produced_them_and_who_wrote_the_sources(slept: App) -> None:
    deploy = _unit(slept, "Deploying the billing service")
    assert deploy.generated_by == "scripted-fast"
    assert {s.author for s in deploy.sources} == {"Marco Silva, Platform"}
    brief = next(u for u in slept.index.units(kinds=[Kind.BRIEF.value]))
    assert brief.generated_by == "scripted-strong"


def test_experts_come_from_the_knowledge_and_respect_access(slept: App) -> None:
    top = find_experts(slept, "how do I deploy billing", [EVERYONE])
    assert top and top[0].name == "Marco Silva, Platform"
    assert top[0].roles.get("wrote") and "Deploying the billing service" in top[0].units
    public = find_experts(slept, "Globex acquisition", [EVERYONE])
    assert "CEO office" not in {e.name for e in public}
    assert "CEO office" in {e.name for e in find_experts(slept, "Globex acquisition",
                                                          ["leadership"])}


def test_reviewer_writes_apply_others_wait(slept: App) -> None:
    c = write_unit(slept, author="ana", groups=["everyone", "reviewers"],
                   title="Office wifi", body="The guest wifi password rotates every Monday.",
                   topics=["office"])
    assert c.status == ChangeStatus.APPLIED and not c.needs_review
    u = slept.index.unit(c.unit.id if c.unit else "")
    assert u is not None and u.generated_by == "human:ana" and u.owner == "ana"
    assert u.sources[0].connector == "human" and u.verified_by == "ana"
    assert any("ADD by ana" in line for line in slept.store.log())

    pending = write_unit(slept, author="bo", groups=["everyone"], title="Parking",
                         body="Visitor parking is on level 2.")
    assert pending.needs_review and pending.status == ChangeStatus.PENDING
    assert slept.index.unit(pending.unit.id if pending.unit else "") is None
    approve(slept, pending.id, "ana")
    assert slept.index.unit(pending.unit.id if pending.unit else "") is not None

    with pytest.raises(ReviewError, match="groups they belong to"):
        write_unit(slept, author="bo", groups=["everyone"], title="x", body="y",
                   acl=["leadership"])


def test_edit_makes_a_new_version_with_history(slept: App) -> None:
    before = _unit(slept, "Deploying the billing service")
    c = edit_unit(slept, before.id, author="marco", groups=[ADMIN],
                  body=before.body + "\nAlways post in #deploys first.", note="new rule")
    assert c.op == Op.UPDATE and c.status == ChangeStatus.APPLIED
    after = slept.index.unit(before.id)
    assert after is not None and after.version == before.version + 1
    assert after.generated_by == "human:marco" and "#deploys" in after.body
    assert len(slept.store.history(after)) >= 2
    with pytest.raises(ReviewError, match="nothing changed"):
        edit_unit(slept, before.id, author="marco", groups=[ADMIN], body=after.body)
    with pytest.raises(ReviewError):  # a stale edit: someone else's version moved on
        stale = c.model_copy(update={"id": "ch_x", "status": ChangeStatus.PENDING})
        from distill.sleep.review import apply_change
        apply_change(slept, stale)


def test_ownership_staleness_and_verification(slept: App) -> None:
    deploy = _unit(slept, "Deploying the billing service")
    assert owner_of(slept, deploy) == "Marco Silva, Platform"  # most sources' author
    slept.cfg.lifecycle.topic_owners = {"deploys": "platform-team"}
    if "deploys" in deploy.topics:
        assert owner_of(slept, deploy) == "platform-team"

    later = utcnow() + timedelta(days=400)
    stale = {s.unit.id for s in stale_units(slept, [ADMIN], now=later)}
    assert deploy.id in stale
    decisions = [u for u in slept.index.units() if u.kind == Kind.DECISION]
    assert not {u.id for u in decisions} & stale  # decisions do not go stale
    assert not stale_units(slept, [ADMIN])  # nothing is stale today

    verify(slept, deploy.id, by="marco", groups=[ADMIN])
    v = slept.index.unit(deploy.id)
    assert v is not None and v.verified_by == "marco" and v.version == deploy.version
    assert any("Verified by marco" in line for line in slept.store.log())


def test_answers_flag_stale_knowledge(slept: App) -> None:
    deploy = _unit(slept, "Deploying the billing service")
    old = deploy.model_copy(update={
        "created_at": utcnow() - timedelta(days=900),
        "sources": [s.model_copy(update={"timestamp": utcnow() - timedelta(days=900)})
                    for s in deploy.sources]})
    slept.save_unit(old)
    assert is_stale(slept, old)
    _, blocks = gather_context(slept, "how do I deploy the billing service", [ADMIN],
                               use_briefs=False)
    assert any("NOT RE-CONFIRMED" in b and "Deploying the billing" in b for b in blocks)


def test_digest_is_per_reader(slept: App) -> None:
    sup = next(c for c in slept.index.changes(status=ChangeStatus.PENDING)
               if c.op == Op.SUPERSEDE)
    approve(slept, sup.id, "finance-lead")
    public = build_digest(slept, [EVERYONE]).to_markdown("Acme")
    assert "## What changed" in public and "replaces *Travel meal reimbursement limit*" in public
    assert "## New knowledge" in public and "Deploying the billing service" in public
    assert "Globex" not in public
    assert "Globex" in build_digest(slept, ["leadership"]).to_markdown("Acme")
    assert "## Waiting for a reviewer" in public and "CONTRADICT" in public
    assert "scripted-fast" in public  # what produced the period's knowledge


def test_api_people_endpoints(slept: App, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("K_STAFF", "staff-key")
    monkeypatch.setenv("K_LEAD", "lead-key")
    slept.cfg.serve.api_keys = [
        ApiKeyConfig(name="sam", key_env="K_STAFF", groups=["everyone"]),
        ApiKeyConfig(name="lee", key_env="K_LEAD", groups=["leadership", "reviewers"]),
    ]
    c = TestClient(create_app(slept))
    staff, lead = {"Authorization": "Bearer staff-key"}, {"Authorization": "Bearer lead-key"}

    r = c.post("/api/units", headers=staff, json={"title": "Desk booking",
                                                   "body": "Book desks in the Robin app."})
    assert r.status_code == 200 and r.json()["needs_review"]
    r = c.post("/api/units", headers=lead, json={"title": "Board dates",
                                                  "body": "The board meets in March.",
                                                  "acl": ["leadership"]})
    assert r.status_code == 200 and r.json()["status"] == "applied"
    assert c.post("/api/units", headers=staff, json={
        "title": "x", "body": "y", "acl": ["leadership"]}).status_code == 409

    deploy = _unit(slept, "Deploying the billing service")
    u = c.get(f"/api/units/{deploy.id}", headers=staff).json()
    assert u["steward"]["owner"] == "Marco Silva, Platform" and not u["steward"]["stale"]
    assert u["commits"]
    assert c.post(f"/api/units/{deploy.id}/verify", headers=staff, json={}).status_code == 403
    assert c.post(f"/api/units/{deploy.id}/verify", headers=lead, json={}).status_code == 200
    r = c.patch(f"/api/units/{deploy.id}", headers=staff, json={"body": "Just push to main."})
    assert r.json()["needs_review"]  # a non-reviewer's correction waits

    assert "knowledge digest" in c.get("/api/digest", headers=staff).text
    names = [e["name"] for e in c.get("/api/experts", params={"q": "deploy billing"},
                                      headers=staff).json()]
    assert names[0] == "Marco Silva, Platform"
    assert c.get("/api/stale", headers=staff).json() == []


def test_slack_bot_routes_to_people(slept: App) -> None:
    who = respond(slept, "who knows about billing deploys?", [EVERYONE], "slack:U1")
    assert "Marco Silva" in who
    dig = respond(slept, "digest 30", [EVERYONE], "slack:U1")
    assert dig.startswith("*Acme knowledge digest*")
    ans = respond(slept, "How do I deploy the billing service?", [EVERYONE], "slack:U1")
    assert "[1]" in ans


def test_superseded_units_cannot_be_edited(slept: App) -> None:
    sup = next(c for c in slept.index.changes(status=ChangeStatus.PENDING)
               if c.op == Op.SUPERSEDE)
    approve(slept, sup.id, "finance-lead")
    old = next(u for u in slept.index.units(statuses=[UnitStatus.SUPERSEDED]))
    with pytest.raises(ReviewError, match="superseded"):
        edit_unit(slept, old.id, author="x", groups=[ADMIN], body="new")
