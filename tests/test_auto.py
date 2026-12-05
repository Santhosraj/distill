"""The factory running itself, agents over MCP/HTTP, and the people's inbox."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from distill.app import App
from distill.auto import (
    Automation,
    FactoryBusy,
    FactoryState,
    factory_lock,
    last_scheduled,
    plan,
)
from distill.config import ApiKeyConfig, AutoConfig
from distill.model import Signal, SignalKind, UnitStatus
from distill.serve.api import create_app
from distill.sleep.cycle import run_sleep
from distill.wake.ingest import ingest

NOW = datetime(2026, 11, 24, 15, 0, tzinfo=UTC)


def _st(**kw: object) -> FactoryState:
    base: dict[str, object] = dict(now=NOW, last_ingest=NOW, last_sleep=NOW - timedelta(hours=3),
                                   pending_chunks=0, open_fixes=0, has_units=True)
    base.update(kw)
    return FactoryState(**base)  # type: ignore[arg-type]


def test_plan_ingests_on_interval() -> None:
    cfg = AutoConfig(ingest_every_minutes=10, sleep_at=None)
    assert plan(cfg, _st(last_ingest=None))[0]
    assert plan(cfg, _st(last_ingest=NOW - timedelta(minutes=11)))[0]
    assert not plan(cfg, _st(last_ingest=NOW - timedelta(minutes=3)))[0]


def test_plan_sleep_triggers() -> None:
    cfg = AutoConfig(sleep_at=None, sleep_when_buffer=100, sleep_when_flags=3,
                     min_minutes_between_sleeps=60)
    assert plan(cfg, _st())[1] is None
    assert "chunks" in (plan(cfg, _st(pending_chunks=150))[1] or "")
    assert "corrections" in (plan(cfg, _st(open_fixes=3))[1] or "")
    # Not twice within the floor, even with a full buffer...
    assert plan(cfg, _st(pending_chunks=500, last_sleep=NOW - timedelta(minutes=20)))[1] is None
    # ...except for a brand-new factory, which should not wait to have any knowledge at all.
    assert plan(cfg, _st(has_units=False, pending_chunks=5,
                         last_sleep=NOW - timedelta(minutes=1)))[1] == "first knowledge"


def test_plan_nightly() -> None:
    cfg = AutoConfig(sleep_at="02:00")
    slot = last_scheduled(cfg, NOW)
    assert slot is not None and slot <= NOW.astimezone() and NOW.astimezone() - slot < timedelta(days=1)
    assert plan(cfg, _st(last_sleep=slot - timedelta(hours=1)))[1] == "nightly"
    assert plan(cfg, _st(last_sleep=slot + timedelta(minutes=5)))[1] is None
    # An empty factory has nothing to sleep on.
    assert plan(cfg, _st(last_sleep=None, has_units=False))[1] is None


def test_sleep_at_validated() -> None:
    assert AutoConfig(sleep_at="2:5").sleep_at == "02:05"
    with pytest.raises(ValueError):
        AutoConfig(sleep_at="25:00")


def test_factory_lock_is_exclusive(app: App) -> None:
    with (factory_lock(app, "sleep"), pytest.raises(FactoryBusy, match="sleep"),
          factory_lock(app, "ingest")):
        pass
    with factory_lock(app, "ingest"):   # released
        pass


def test_automation_runs_the_factory_without_commands(app: App) -> None:
    told: list[str] = []
    auto = Automation(app, notify=told.append)
    done = auto.tick()
    # A new factory ingests and, having no knowledge yet, sleeps straight away.
    assert done == ["ingest", "sleep: first knowledge"]
    assert sum(app.index.count_units().values()) > 5
    assert app.index.count_chunks().get("pending", 0) == 0
    # The contradiction and the supersession wait for a person -- and people are told.
    assert told and "need a person's decision" in told[0]
    assert "contradiction" in told[0] and "replacement" in told[0]
    # Nothing new: the next tick does nothing but (once due) re-ingest.
    assert auto.tick() == []
    s = auto.status()
    assert s["last_sleep"]["ok"] and s["buffer"] == 0


def test_automation_reports_a_failing_source_once(app: App) -> None:
    app.cfg.sources[0].path = app.cfg.root / "does-not-exist"
    told: list[str] = []
    auto = Automation(app, notify=told.append)
    auto._ingest()
    auto._ingest()
    failures = [t for t in told if "failed" in t]
    assert len(failures) == 1 and app.cfg.sources[0].name in failures[0]


def test_requested_sleep_runs_ahead_of_schedule(app: App) -> None:
    ingest(app)
    run_sleep(app)
    auto = Automation(app, notify=lambda _t: None)
    app.index.add_signal(Signal(kind=SignalKind.FLAG, text="Deploys need two approvals",
                                suggested_update="Billing deploys need two approvals.",
                                reporter="coding-agent"))
    assert not any(d.startswith("sleep") for d in auto.tick())   # one flag: not yet
    auto.request("sleep")
    assert "sleep: requested" in auto.tick()


# -- agents over MCP/HTTP ---------------------------------------------------------------------

@pytest.fixture
def served(app: App, monkeypatch: pytest.MonkeyPatch) -> App:
    ingest(app)
    run_sleep(app)
    monkeypatch.setenv("K_CODER", "coder-key")
    monkeypatch.setenv("K_EXEC", "exec-key")
    monkeypatch.setenv("K_REVIEW", "review-key")
    app.cfg.serve.api_keys = [
        ApiKeyConfig(name="coding-agent", key_env="K_CODER", groups=["everyone"]),
        ApiKeyConfig(name="exec-assistant", key_env="K_EXEC",
                     groups=["everyone", "leadership"]),
        ApiKeyConfig(name="priya", key_env="K_REVIEW",
                     groups=["everyone", "leadership", "reviewers"]),
    ]
    return app


def _rpc(c: TestClient, key: str | None, method: str, params: dict[str, object],
         rid: int = 1) -> object:
    headers = {"Accept": "application/json, text/event-stream",
               "Content-Type": "application/json", "MCP-Protocol-Version": "2025-06-18"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    r = c.post("/mcp", headers=headers,
               json={"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
    if r.status_code != 200:
        return r.status_code
    return r.json()


def _tool(c: TestClient, key: str, name: str, args: dict[str, object]) -> object:
    res = _rpc(c, key, "tools/call", {"name": name, "arguments": args})
    assert isinstance(res, dict), res
    out = res["result"]
    sc = out.get("structuredContent")
    if sc is not None:
        return sc.get("result", sc)
    import json

    return json.loads(out["content"][0]["text"])


def test_agents_connect_over_http_with_their_own_key(served: App) -> None:
    with TestClient(create_app(served), base_url="http://127.0.0.1:8780") as c:
        assert _rpc(c, None, "tools/list", {}) == 401
        assert _rpc(c, "wrong", "tools/list", {}) == 401
        init = _rpc(c, "coder-key", "initialize", {
            "protocolVersion": "2025-06-18", "capabilities": {},
            "clientInfo": {"name": "test", "version": "1"}})
        assert isinstance(init, dict) and init["result"]["serverInfo"]["name"] == "distill"
        tools = _rpc(c, "coder-key", "tools/list", {})
        assert isinstance(tools, dict)
        assert {"ask", "list_topics", "flag_knowledge"} <= {t["name"] for t in
                                                           tools["result"]["tools"]}

        coder = {u["title"] for u in _tool(c, "coder-key", "list_knowledge",  # type: ignore[index]
                                           {"limit": 200})["units"]}
        boss = {u["title"] for u in _tool(c, "exec-key", "list_knowledge",  # type: ignore[index]
                                          {"limit": 200})["units"]}
        assert "Globex acquisition talks" not in coder and "Globex acquisition talks" in boss

        _tool(c, "exec-key", "flag_knowledge", {"what_is_wrong": "Offsite moved to March"})
        flag = next(s for s in served.index.signals() if s.text == "Offsite moved to March")
        assert flag.reporter == "exec-assistant" and "leadership" in flag.acl

        # The people overseeing the agents see who used what.
        act = c.get("/api/agents", headers={"Authorization": "Bearer review-key"}).json()
        names = {r["name"]: r for r in act["callers"]}
        assert names["coding-agent"]["actions"]["list_knowledge"] == 1
        assert names["exec-assistant"]["flags"] == 1
        assert {k["name"] for k in act["keys"]} >= {"coding-agent", "exec-assistant"}


def test_agents_that_use_rest_are_counted_like_mcp(served: App) -> None:
    coder = {"Authorization": "Bearer coder-key"}
    boss = {"Authorization": "Bearer exec-key"}
    with TestClient(create_app(served), base_url="http://127.0.0.1:8780") as c:
        hits = c.get("/api/search", params={"q": "deploy"}, headers=coder).json()
        assert c.get(f"/api/units/{hits[0]['id']}", headers=coder).status_code == 200
        assert c.post("/api/flags", json={"what_is_wrong": "Deploys moved to Tuesdays"},
                      headers=coder).status_code == 200
        # The web app's own requests are not uses: it polls.
        c.get("/api/search", params={"q": "deploy"}, headers={**boss, "X-Distill": "1"})
        # A tool call forwarded by distill-agent's MCP server counts once, not twice.
        r = c.post("/api/tools/call", headers=boss,
                   json={"name": "search_knowledge", "arguments": {"query": "deploy"}})
        assert r.json()["is_error"] is False

        act = c.get("/api/agents", headers={"Authorization": "Bearer review-key"}).json()
        names = {r["name"]: r for r in act["callers"]}
        assert names["coding-agent"]["actions"] == {
            "search_knowledge": 1, "get_unit": 1, "flag_knowledge": 1}
        assert names["exec-assistant"]["actions"] == {"search_knowledge": 1}


def test_inbox_and_retire(served: App) -> None:
    h = {"Authorization": "Bearer review-key"}
    with TestClient(create_app(served), base_url="http://127.0.0.1:8780") as c:
        box = c.get("/api/inbox", headers=h).json()
        assert box["review"] >= 2
        assert {"CONTRADICT", "SUPERSEDE"} <= set(box["review_by_op"])
        assert box["automatic"], "the sleep applied ADDs on its own; people can check them"
        target = next(a["unit"]["id"] for a in box["automatic"]
                      if a["unit"]["acl"] == ["everyone"] and a["unit"]["status"] == "active")

        # A non-reviewer's retirement waits; a reviewer's applies.
        staff = c.post(f"/api/units/{target}/retire", json={"note": "wrong"},
                       headers={"Authorization": "Bearer coder-key"}).json()
        assert staff.get("needs_review") and staff["status"] == "pending", staff
        done = c.post(f"/api/units/{target}/retire", json={"note": "not ours"}, headers=h).json()
        assert done["status"] == "applied"
        u = served.index.unit(target)
        assert u is not None and u.status == UnitStatus.ARCHIVED

        served.index.add_signal(Signal(kind=SignalKind.UNANSWERED, text="Who approves PTO?",
                                       reporter="coding-agent"))
        gaps = c.get("/api/inbox", headers=h).json()["gaps"]
        sid = next(g["id"] for g in gaps if g["text"] == "Who approves PTO?")
        assert c.post(f"/api/signals/{sid}/dismiss", headers=h).status_code == 200
        assert not any(g["id"] == sid for g in c.get("/api/inbox", headers=h).json()["gaps"])


def test_a_rambling_model_does_not_fail_the_sleep(app: App, monkeypatch: pytest.MonkeyPatch) -> None:
    """Unattended, one runaway reply (a thinking model looping past max_tokens) must cost only
    its own probe or brief -- not the night's sleep."""
    from distill.errors import LLMTruncated

    ingest(app)
    run_sleep(app)                       # creates probes and briefs
    real_text, real_json = app.llm.text, app.llm.json

    def text(role: str, system: str, user: str, **kw: object) -> object:
        if kw.get("purpose") == "answer":
            raise LLMTruncated("output cut off after 4096 tokens")
        return real_text(role, system, user, **kw)  # type: ignore[arg-type]

    def json_(role: str, system: str, user: str, schema: object, **kw: object) -> object:
        if kw.get("purpose") == "brief":
            raise LLMTruncated("output cut off after 4096 tokens")
        return real_json(role, system, user, schema, **kw)  # type: ignore[arg-type]

    monkeypatch.setattr(app.llm, "text", text)
    monkeypatch.setattr(app.llm, "json", json_)
    app.index.add_signal(Signal(kind=SignalKind.FLAG, text="Meal limit is per day",
                                suggested_update="Meals are reimbursed up to $75 per day.",
                                reporter="coding-agent"))
    rep = run_sleep(app)
    assert rep.rehearsal is not None and rep.rehearsal.skipped > 0 and rep.rehearsal.sampled == 0
    assert not rep.rehearsal.regression_opened
    assert app.index.runs(1)[0]["status"] != "failed"
