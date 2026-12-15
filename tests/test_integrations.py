"""Agent traces, the injected context, demand-driven briefs, and the integration surfaces
(client library, tool definitions, MCP instructions per agent, Claude Code plugin hook)."""

from __future__ import annotations

import io
import json
import os
import runpy
import sys
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from distill.app import App
from distill.client import Distill
from distill.config import ApiKeyConfig, SourceConfig
from distill.connectors.traces import AgentTracesConnector
from distill.model import ChangeStatus
from distill.serve.answer import answer
from distill.serve.api import create_app
from distill.serve.context import build_context, promote
from distill.sleep.anticipate import hot_topics
from distill.sleep.cycle import run_sleep
from distill.store.search import search_chunks
from distill.testing import ScriptedLLM
from distill.wake.ingest import ingest
from distill.wake.traces import TRACE_CONNECTOR, condense_claude_code, trace_document

ROOT = Path(__file__).resolve().parents[1]

# A Claude Code session in which the person corrects the agent about the organization.
SESSION = [
    {"type": "user", "isMeta": True, "message": {"role": "user", "content": "<command>x"}},
    {"type": "user", "timestamp": "2026-11-20T10:00:00Z", "message": {
        "role": "user", "content": "Deploy the billing service please."
                                   "<system-reminder>noise</system-reminder>"}},
    {"type": "assistant", "message": {"role": "assistant", "content": [
        {"type": "thinking", "thinking": "private reasoning"},
        {"type": "text", "text": "Deploying with one approval as documented."},
        {"type": "tool_use", "id": "t1", "name": "Bash",
         "input": {"command": "make deploy-billing"}}]}},
    {"type": "user", "message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": "t1", "is_error": True,
         "content": "error: deploy blocked, 2 approvals required"}]}},
    {"type": "user", "message": {"role": "user", "content":
        "Right -- since November billing deploys need two approvals in #platform, not one."}},
    {"type": "assistant", "isSidechain": True, "message": {"role": "assistant",
                                                           "content": "sidechain chatter"}},
]
JSONL = "\n".join(json.dumps(e) for e in SESSION)
CORRECTION = "since November billing deploys need two approvals in #platform, not one"



# Claude Code opens a session with bookkeeping lines before the first message.
PREAMBLE = [{"type": "ai-title", "aiTitle": "Deploy billing", "sessionId": "s1"},
            {"type": "session-owner", "sessionId": "s1", "via": "cli"},
            {"type": "mode", "mode": "default", "sessionId": "s1"}]
JSONL_WITH_PREAMBLE = "\n".join(json.dumps(e) for e in [*PREAMBLE, *SESSION])


@pytest.mark.parametrize("fmt", ["auto", "claude_code"])
def test_transcript_with_preamble_is_read(fmt: str) -> None:
    doc = trace_document(agent="claude-code", session_id="s1", transcript=JSONL_WITH_PREAMBLE,
                         acl=["engineering"], fmt=fmt)
    assert doc is not None and CORRECTION in doc.text
    assert doc.title == "claude-code session: Deploy the billing service please."


def test_agent_traces_connector_reads_settled_sessions(tmp_path: Path) -> None:
    now = time.time()
    for name, age_min in [("settled", 60), ("live", 1), ("old", 60 * 24 * 30)]:
        f = tmp_path / f"{name}.jsonl"
        f.write_text(JSONL_WITH_PREAMBLE, encoding="utf-8")
        os.utime(f, (now - age_min * 60, now - age_min * 60))
    src = SourceConfig(name="cc", type="agent_traces", path=tmp_path, acl=["engineering"],
                       options={"agent": "claude-code", "settle_minutes": 30,
                                "max_age_days": 14})
    docs = list(AgentTracesConnector(src).sync(None).documents)
    assert [d.uri for d in docs] == ["trace:claude-code/settled"]
    assert docs[0].acl == ["engineering"] and CORRECTION in docs[0].text

def test_condense_keeps_people_actions_and_failures_only() -> None:
    turns, started = condense_claude_code(JSONL.splitlines())
    text = "\n".join(turns)
    assert started is not None and started.year == 2026
    assert "USER: Deploy the billing service please." in text
    assert "AGENT used Bash" in text and "TOOL ERROR (Bash): error: deploy blocked" in text
    assert "USER: Right -- since November" in text
    for gone in ("noise", "private reasoning", "sidechain chatter", "<command>"):
        assert gone not in text
    assert trace_document(agent="a", session_id="s", transcript=json.dumps(
        {"type": "assistant", "message": {"role": "assistant", "content": "hi"}}),
        acl=["everyone"]) is None, "no person in it: nothing to learn"


@pytest.fixture
def keyed(app: App, monkeypatch: pytest.MonkeyPatch) -> App:
    ingest(app)
    run_sleep(app)
    monkeypatch.setenv("K_CODER", "coder-key")
    monkeypatch.setenv("K_EXEC", "exec-key")
    app.cfg.serve.api_keys = [
        ApiKeyConfig(name="claude-code", key_env="K_CODER", groups=["everyone"]),
        ApiKeyConfig(name="exec-assistant", key_env="K_EXEC", groups=["everyone", "leadership"]),
    ]
    return app


def _client(app: App, key: str) -> Distill:
    http = TestClient(create_app(app), base_url="http://127.0.0.1:8780")
    return Distill(key=key, http=http)


def test_traces_are_learned_from_but_never_served_and_always_reviewed(
        keyed: App, llm: ScriptedLLM) -> None:
    llm.extract_rules[CORRECTION] = [{
        "kind": "fact", "title": "Billing deploy approvals",
        "body": "Since November, billing service deploys need two approvals in #platform.",
        "quote": CORRECTION, "topics": ["deploys"], "confidence": 0.9}]
    kb = _client(keyed, "coder-key")
    r = kb.send_trace("sess-1", JSONL, format="claude_code")
    assert r["status"] == "queued" and r["chunks"] >= 1
    assert kb.send_trace("sess-1", JSONL)["status"] == "unchanged"

    # The raw transcript is material for the curator only.
    raw = search_chunks(keyed.index, keyed.embedder, "billing deploys approvals", ["*"], k=20)
    assert (raw and all(h.chunk.connector != TRACE_CONNECTOR for h in raw)) or not raw

    rep = run_sleep(keyed)
    learned = [c for c in keyed.index.changes(status=ChangeStatus.PENDING)
               if c.unit is not None and c.unit.title == "Billing deploy approvals"]
    assert learned and learned[0].needs_review, "what a session yields waits for a person"
    assert learned[0].unit is not None
    src = learned[0].unit.sources[0]
    assert src.connector == TRACE_CONNECTOR and src.author == "claude-code"
    assert rep.errors == []


def test_agent_only_evidence_from_a_trace_is_weaker(keyed: App, llm: ScriptedLLM) -> None:
    """What only the agent said or did ranks below what a person stated in the session."""
    def cand(title: str, quote: str) -> dict[str, Any]:
        return {"kind": "fact", "title": title, "body": f"{title}: as the session showed.",
                "quote": quote, "topics": ["deploys"], "confidence": 0.9}

    llm.extract_rules["Deploying with one approval"] = [
        cand("Approval rule per agent", "Deploying with one approval as documented"),
        cand("Approval rule per person", CORRECTION)]
    _client(keyed, "coder-key").send_trace("sess-2", JSONL)
    run_sleep(keyed)
    conf = {c.unit.title: c.confidence for c in keyed.index.changes(status=ChangeStatus.PENDING)
            if c.unit is not None and c.unit.title.startswith("Approval rule")}
    assert conf["Approval rule per agent"] < conf["Approval rule per person"]


def test_injected_context_is_per_reader_small_and_promoted_by_use(keyed: App) -> None:
    for q in ["How do I deploy billing?", "How do I deploy the billing service?",
              "What is the travel meal limit?"]:
        answer(keyed, q, ["everyone"], reporter="claude-code")
    answer(keyed, "What is the Globex codename?", ["leadership"], reporter="exec-assistant")
    chosen = promote(keyed)
    assert chosen, "cited units are promoted at sleep"

    public = build_context(keyed, ["everyone"])
    lead = build_context(keyed, ["everyone", "leadership"])
    assert "## Most used" in public and "Deploying the billing service" in public
    assert "Globex" not in public
    assert len(public) <= keyed.cfg.context.max_chars
    assert len(build_context(keyed, ["everyone"], max_chars=600)) <= 600
    assert "## Topics" in lead

    # Open questions are listed, so agents say "not written down" instead of guessing.
    answer(keyed, "Who approves parental leave?", ["everyone"], reporter="claude-code")
    assert "Who approves parental leave?" in build_context(keyed, ["everyone"])


def test_mcp_instructions_are_the_context_built_for_each_agent(keyed: App) -> None:
    answer(keyed, "How do I deploy billing?", ["everyone"], reporter="claude-code")
    answer(keyed, "Globex acquisition codename?", ["leadership"], reporter="exec-assistant")
    promote(keyed)
    headers = {"Accept": "application/json, text/event-stream",
               "Content-Type": "application/json", "MCP-Protocol-Version": "2025-06-18"}
    init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": "2025-06-18", "capabilities": {},
        "clientInfo": {"name": "t", "version": "1"}}}
    with TestClient(create_app(keyed), base_url="http://127.0.0.1:8780") as c:
        def instructions(key: str) -> str:
            r = c.post("/mcp", headers={**headers, "Authorization": f"Bearer {key}"},
                       json=init)
            return str(r.json()["result"]["instructions"])

        coder, boss = instructions("coder-key"), instructions("exec-key")
    assert coder.startswith("# Acme knowledge") and "flag_knowledge" in coder
    assert "Deploying the billing service" in coder
    assert "Globex" not in coder and "Globex" in boss
    assert len(coder) <= 4096, "Claude Code cuts server instructions at 4,096 characters"


def test_briefs_follow_demand(keyed: App, llm: ScriptedLLM) -> None:
    """Briefs are rebuilt where questions arrive that the current brief does not serve --
    and the questions actually asked are put to the model."""
    assert hot_topics(keyed) == set()
    for q in ["What is the travel meal limit?", "Meal limit when travelling?"]:
        answer(keyed, q, ["everyone"], reporter="claude-code")   # served by the brief
    assert hot_topics(keyed) == set(), "demand the brief already meets"
    for q in ["How do I submit expense receipts?", "Expense receipts deadline?"]:
        answer(keyed, q, ["everyone"], reporter="claude-code", use_briefs=False)
    assert hot_topics(keyed) == {"expenses"}
    before = llm.calls["brief"]
    rep = run_sleep(keyed)              # nothing new to read: rebuilt for demand only
    assert rep.briefs >= 1 and llm.calls["brief"] > before
    assert "expenses" not in hot_topics(keyed), "met until new unserved questions arrive"


def test_client_library_and_tool_definitions(keyed: App) -> None:
    kb = _client(keyed, "coder-key")
    assert kb.context().startswith("# Acme knowledge")
    openai = kb.tools("openai")
    anthropic = kb.tools("anthropic")
    names = {t["function"]["name"] for t in openai}
    assert {"ask", "search_knowledge", "flag_knowledge", "list_topics"} <= names
    assert all(set(t) == {"name", "description", "input_schema"} for t in anthropic)
    assert all(t["input_schema"]["type"] == "object" for t in anthropic)

    a = kb.call("ask", {"question": "How do I deploy billing?"})
    assert a["answered"] and a["citations"]
    hits = kb.call("search_knowledge", {"query": "Globex acquisition"})
    assert all("Globex" not in json.dumps(h) for h in hits)
    assert kb.call("nope", {})["error"].startswith("unknown tool")
    assert "bad arguments" in kb.call("ask", {"q": "x"})["error"]
    f = kb.call("flag_knowledge", {"what_is_wrong": "Office moved to floor 3"})
    assert f["status"].startswith("recorded")
    assert any(s.reporter == "claude-code" for s in keyed.index.signals())


def test_keyless_local_agent_reads_public_only(keyed: App) -> None:
    c = TestClient(create_app(keyed, no_auth=True, local_admin=True))
    me = c.get("/api/me", headers={"X-Agent-Name": "script"}).json()
    assert me["name"] == "script" and not me["reviewer"] and "*" not in me["groups"]


def test_claude_code_plugin_hook_sends_the_session(tmp_path: Path,
                                                   monkeypatch: pytest.MonkeyPatch) -> None:
    transcript = tmp_path / "abc.jsonl"
    transcript.write_text(JSONL, encoding="utf-8")
    sent: list[Any] = []

    class Resp:
        status = 200

        def __enter__(self) -> Resp:
            return self

        def __exit__(self, *_a: object) -> None:
            return None

    def fake_urlopen(req: Any, timeout: float = 0) -> Resp:
        sent.append(req)
        return Resp()

    import urllib.request
    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setenv("DISTILL_URL", "http://kb.example:8780")
    monkeypatch.setenv("DISTILL_KEY", "k1")
    hook = ROOT / "src/distill/integrations/claude_code/plugins/distill/hooks/send_trace.py"

    def run(cwd: str) -> None:
        event = {"session_id": "abc", "transcript_path": str(transcript), "cwd": cwd,
                 "hook_event_name": "SessionEnd", "reason": "other"}
        monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(event)))
        runpy.run_path(str(hook), run_name="__main__")

    run(str(tmp_path))
    assert len(sent) == 1
    req = sent[0]
    assert req.full_url == "http://kb.example:8780/api/traces"
    assert req.get_header("Authorization") == "Bearer k1"
    body = json.loads(req.data)
    assert body["session_id"] == "abc" and body["format"] == "claude_code"

    monkeypatch.setenv("DISTILL_TRACE_DIRS", str(tmp_path / "only-here"))
    run(str(tmp_path))
    assert len(sent) == 1, "sessions outside DISTILL_TRACE_DIRS are not sent"
    monkeypatch.setenv("CLAUDE_PLUGIN_OPTION_SEND_SESSIONS", "false")
    monkeypatch.delenv("DISTILL_TRACE_DIRS")
    run(str(tmp_path))
    assert len(sent) == 1, "opted out"


def test_plugin_manifests_are_well_formed() -> None:
    base = ROOT / "src/distill/integrations/claude_code"
    market = json.loads((base / ".claude-plugin/marketplace.json").read_text())
    assert market["plugins"][0]["source"] == "./plugins/distill"
    plugin = base / "plugins/distill"
    assert json.loads((plugin / ".claude-plugin/plugin.json").read_text())["name"] == "distill"
    mcp = json.loads((plugin / ".mcp.json").read_text())["mcpServers"]["distill"]
    assert mcp["type"] == "http" and mcp["url"].endswith("/mcp")
    assert "headers" not in mcp, "the default plugin signs in: no key"
    keyed_plugin = base / "plugins/distill-key"
    kmcp = json.loads((keyed_plugin / ".mcp.json").read_text())["mcpServers"]["distill"]
    assert "Bearer ${user_config.key}" in kmcp["headers"]["Authorization"]
    assert {p["name"] for p in market["plugins"]} == {"distill", "distill-key"}
    # Everything but the manifest and connection is the same in both variants.
    for rel in ["skills/org-knowledge/SKILL.md", "commands/inbox.md", "commands/review.md",
                "hooks/hooks.json", "hooks/send_trace.py", "README.md"]:
        assert (plugin / rel).read_text() == (keyed_plugin / rel).read_text(), rel
    hooks = json.loads((plugin / "hooks/hooks.json").read_text())["hooks"]
    assert hooks["SessionEnd"][0]["hooks"][0]["timeout"] >= 5
    assert (plugin / "skills/org-knowledge/SKILL.md").read_text().startswith("---\nname:")


# -- connecting people's agents ---------------------------------------------------------------

@pytest.fixture
def reviewer_app(keyed: App, monkeypatch: pytest.MonkeyPatch) -> App:
    from distill.config import ApiKeyConfig as K

    monkeypatch.setenv("K_REV", "rev-key")
    keyed.cfg.serve.api_keys.append(K(name="priya", key_env="K_REV",
                                      groups=["everyone", "reviewers"]))
    return keyed


def test_people_issue_and_revoke_keys_for_their_agents(reviewer_app: App) -> None:
    c = TestClient(create_app(reviewer_app), base_url="http://127.0.0.1:8780")
    rev = {"Authorization": "Bearer rev-key"}
    assert c.post("/api/keys", json={"name": "bot"},
                  headers={"Authorization": "Bearer coder-key"}).status_code == 403
    # A reviewer cannot hand out more than they can read themselves.
    r = c.post("/api/keys", json={"name": "spy", "groups": ["leadership"]}, headers=rev)
    assert r.status_code == 409 and "only grant" in r.json()["detail"]
    issued = c.post("/api/keys", json={"name": "support-bot", "groups": ["everyone"]},
                    headers=rev).json()
    secret = issued["key"]
    assert secret.startswith("dk_") and issued["prefix"] == secret[:7]
    me = c.get("/api/me", headers={"Authorization": f"Bearer {secret}"}).json()
    assert me["name"] == "support-bot" and me["groups"] == ["everyone"] and not me["reviewer"]
    stored = (reviewer_app.cfg.data_path / "keys.json").read_text()
    assert secret not in stored, "only the hash is kept"
    listed = c.get("/api/agents", headers=rev).json()["keys"]
    assert any(k["name"] == "support-bot" and k["source"] == "issued" for k in listed)
    assert c.post("/api/keys", json={"name": "support-bot"}, headers=rev).status_code == 409
    assert c.delete("/api/keys/support-bot", headers=rev).status_code == 200
    assert c.get("/api/me", headers={"Authorization": f"Bearer {secret}"}).status_code == 401


def test_connect_guides_cover_the_platforms(reviewer_app: App) -> None:
    from distill.connect import guides

    g = guides("https://kb.acme.io/", "dk_x")
    assert {"claude-code", "claude-desktop", "claude-ai", "cursor", "vscode", "mcp",
            "claude-agent-sdk", "openai-agents", "langchain", "function-calling",
            "rest"} <= set(g)
    assert json.loads(g["cursor"].snippet)["mcpServers"]["distill"]["url"] == \
        "https://kb.acme.io/mcp"
    assert json.loads(g["vscode"].snippet)["servers"]["distill"]["type"] == "http"
    assert "dk_x" in g["claude-ai"].snippet and g["claude-code"].installable
    c = TestClient(create_app(reviewer_app), base_url="http://127.0.0.1:8780")
    d = c.get("/api/connect", headers={"Authorization": "Bearer rev-key"}).json()
    assert d["url"] == "http://127.0.0.1:8780" and len(d["guides"]) >= 11
    assert all(d["placeholder"] in x["snippet"] for x in d["guides"])


def test_claude_desktop_install_keeps_other_servers(tmp_path: Path,
                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    import distill.connect as conn

    cfg = tmp_path / "Claude" / "claude_desktop_config.json"
    cfg.parent.mkdir()
    cfg.write_text(json.dumps({"mcpServers": {"other": {"command": "x"}}, "theme": "dark"}))
    monkeypatch.setattr(conn, "claude_desktop_config_path", lambda *a: cfg)
    conn.install_claude_desktop("https://kb.acme.io", "dk_x", "C:/bin/distill.exe")
    data = json.loads(cfg.read_text())
    assert data["theme"] == "dark" and "other" in data["mcpServers"]
    d = data["mcpServers"]["distill"]
    assert d["args"] == ["mcp", "--url", "https://kb.acme.io"] and d["env"]["DISTILL_KEY"] == "dk_x"
    assert cfg.with_suffix(".json.bak").exists()


def test_stdio_bridge_serves_the_remote_factory_with_the_key(keyed: App) -> None:
    import asyncio

    from distill.serve.mcp_bridge import build_bridge

    answer(keyed, "How do I deploy billing?", ["everyone"], reporter="claude-code")
    promote(keyed)
    kb = _client(keyed, "coder-key")
    bridge = build_bridge(kb)
    assert bridge.instructions and bridge.instructions.startswith("# Acme knowledge")
    names = {t.name for t in asyncio.run(bridge.list_tools())}
    assert {"ask", "search_knowledge", "flag_knowledge", "list_topics", "get_context"} <= names

    def call(name: str, args: dict[str, Any]) -> str:
        res = asyncio.run(bridge.call_tool(name, args))
        blocks = getattr(res, "content", None) or (res[0] if isinstance(res, tuple) else res)
        return " ".join(getattr(b, "text", "") for b in blocks)

    assert "Deploying the billing service" in call("ask", {"question": "How to deploy billing?"})
    assert "Globex" not in call("search_knowledge", {"query": "Globex acquisition"})
    call("flag_knowledge", {"what_is_wrong": "Bridge flag"})
    assert any(s.text == "Bridge flag" and s.reporter == "claude-code"
               for s in keyed.index.signals())


def test_mcp_behind_a_proxy_accepts_its_public_name_only(keyed: App) -> None:
    keyed.cfg.auto.public_url = "https://kb.acme.io"
    headers = {"Accept": "application/json, text/event-stream",
               "Content-Type": "application/json", "Authorization": "Bearer coder-key"}
    init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": "2025-06-18", "capabilities": {},
        "clientInfo": {"name": "t", "version": "1"}}}
    for base, ok in [("https://kb.acme.io", True), ("http://127.0.0.1:8780", True),
                     ("http://evil.example", False)]:
        with TestClient(create_app(keyed), base_url=base) as c:
            r = c.post("/mcp", headers=headers, json=init)
            assert (r.status_code == 200) is ok, (base, r.status_code)


def test_generic_tool_endpoints_serve_any_platform(keyed: App) -> None:
    """GET /api/tools + POST /api/tools/call: what distill-agent's MCP bridge (and any
    non-MCP platform) uses, so tools are defined once, on the server."""
    c = TestClient(create_app(keyed), base_url="http://127.0.0.1:8780")
    h = {"Authorization": "Bearer coder-key"}
    mcp_tools = c.get("/api/tools", params={"format": "mcp"}, headers=h).json()
    assert {"ask", "search_knowledge", "flag_knowledge", "get_context"} <= \
        {t["name"] for t in mcp_tools}
    assert all(t["inputSchema"]["type"] == "object" for t in mcp_tools)
    assert c.get("/api/tools", params={"format": "nope"}, headers=h).status_code == 422

    def call(name: str, **args: Any) -> dict[str, Any]:
        r: dict[str, Any] = c.post("/api/tools/call", headers=h,
                                   json={"name": name, "arguments": args}).json()
        return r

    a = call("ask", question="How do I deploy billing?")
    assert not a["is_error"] and a["result"]["citations"]
    assert "Globex" not in json.dumps(call("search_knowledge", query="Globex acquisition"))
    assert call("get_context")["result"].startswith("# Acme knowledge")
    assert call("ask")["is_error"] and "missing argument" in call("ask")["result"]
    assert call("get_unit", unit_id="ku_nope")["is_error"]
    assert call("nope")["is_error"]
    assert not call("flag_knowledge", what_is_wrong="Tools endpoint flag")["is_error"]
    assert any(s.text == "Tools endpoint flag" and s.reporter == "claude-code"
               for s in keyed.index.signals())


# -- running the factory from Claude Code, Codex, or the terminal -----------------------------

def _mcp_init(c: TestClient, key: str) -> dict[str, str]:
    return {"Accept": "application/json, text/event-stream", "Content-Type": "application/json",
            "Authorization": f"Bearer {key}", "MCP-Protocol-Version": "2025-06-18"}


def _rpc_ok(c: TestClient, key: str, method: str, params: dict[str, Any]) -> Any:
    r = c.post("/mcp", headers=_mcp_init(c, key),
               json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
    assert r.status_code == 200, r.text
    return r.json()["result"]


def test_reviewers_run_the_factory_from_their_agent(reviewer_app: App) -> None:
    """Claude Code / Codex with a reviewer key get the operator tools; other agents never
    see them, and look-ups are marked read-only so clients only ask before changes."""
    with TestClient(create_app(reviewer_app), base_url="http://127.0.0.1:8780") as c:
        rev = {t["name"]: t for t in _rpc_ok(c, "rev-key", "tools/list", {})["tools"]}
        coder = {t["name"] for t in _rpc_ok(c, "coder-key", "tools/list", {})["tools"]}
        assert {"inbox", "show_change", "approve_change", "issue_key"} <= set(rev)
        assert not coder & {"inbox", "approve_change", "issue_key", "list_pending"}
        assert rev["inbox"]["annotations"]["readOnlyHint"] is True
        assert rev["ask"]["annotations"]["readOnlyHint"] is True
        assert rev["approve_change"]["annotations"]["readOnlyHint"] is False
        assert rev["reject_change"]["annotations"]["destructiveHint"] is True

        def call(key: str, name: str, args: dict[str, Any]) -> Any:
            return _rpc_ok(c, key, "tools/call", {"name": name, "arguments": args})

        box = call("rev-key", "inbox", {})
        assert not box.get("isError") and "pending" in json.dumps(box)
        pending = json.loads(box["content"][0]["text"])["pending"]
        sup = next(p for p in pending if p["op"] == "SUPERSEDE")
        shown = json.loads(call("rev-key", "show_change", {"ref": str(sup["n"])})["content"][0]["text"])
        assert shown["proposed"]["body"] != shown["current"][0]["body"]
        done = call("rev-key", "approve_change", {"ref": sup["id"], "note": "checked"})
        assert json.loads(done["content"][0]["text"])["status"] == "applied"
        # A non-reviewer agent calling an operator tool anyway is refused.
        refused = call("coder-key", "approve_change", {"ref": "1"})
        assert refused["isError"] and "reviewer" in refused["content"][0]["text"]


def test_operator_agent_proposes_changes_and_never_makes_them_itself(
        reviewer_app: App, llm: ScriptedLLM) -> None:
    steps = iter([{"action": "list_pending", "args": {}},
                  {"action": "approve", "args": {"ref": "1", "note": "fine"},
                   "message": "Approve change #1?"}])
    llm.assistant_fn = lambda _user: next(steps)
    rev = {"Authorization": "Bearer rev-key"}
    with TestClient(create_app(reviewer_app), base_url="http://127.0.0.1:8780") as c:
        before = c.get("/api/pending", headers=rev).json()
        r = c.post("/api/assistant", headers=rev,
                   json={"messages": [{"role": "user", "content": "approve the first one"}]}).json()
        assert r["steps"][0]["tool"] == "list_pending" and r["proposal"]["tool"] == "approve"
        assert r["proposal"]["summary"].startswith("Approve ")
        assert c.get("/api/pending", headers=rev).json() == before, "nothing done yet"
        # The person confirms: now it happens.
        done = c.post("/api/assistant/execute", headers=rev,
                      json={"tool": "approve", "args": r["proposal"]["args"]}).json()
        assert done["ok"] and done["result"]["status"] == "applied"
        assert len(c.get("/api/pending", headers=rev).json()) == len(before) - 1
        # A non-reviewer cannot execute changes, whatever the agent proposed.
        assert c.post("/api/assistant/execute", headers={"Authorization": "Bearer coder-key"},
                      json={"tool": "approve", "args": {"ref": "1"}}).status_code == 403


def test_operator_agent_answers_from_lookups(reviewer_app: App, llm: ScriptedLLM) -> None:
    seen: list[str] = []

    def script(user: str) -> dict[str, Any]:
        seen.append(user)
        if "Results so far" not in user:
            return {"action": "inbox", "args": {}}
        return {"action": "reply", "message": "2 decisions are waiting."}

    llm.assistant_fn = script
    with TestClient(create_app(reviewer_app), base_url="http://127.0.0.1:8780") as c:
        r = c.post("/api/assistant", headers={"Authorization": "Bearer rev-key"},
                   json={"messages": [{"role": "user", "content": "what needs me?"}]}).json()
    assert r["reply"] == "2 decisions are waiting." and r["proposal"] is None
    assert "waiting_for_decision" in seen[-1], "the look-up's result reached the model"


def test_operator_agent_stops_looping_and_answers(reviewer_app: App, llm: ScriptedLLM) -> None:
    """A small model that keeps repeating the same look-up is made to answer from it."""
    def script(user: str) -> dict[str, Any]:
        if "Now answer the person" in user:
            return {"action": "reply", "message": "Change #2 came from an agent session."}
        return {"action": "list_pending", "args": {}}

    llm.assistant_fn = script
    with TestClient(create_app(reviewer_app), base_url="http://127.0.0.1:8780") as c:
        r = c.post("/api/assistant", headers={"Authorization": "Bearer rev-key"},
                   json={"messages": [{"role": "user", "content": "which came from a session?"}]})
    body = r.json()
    assert body["reply"] == "Change #2 came from an agent session."
    assert [s["tool"] for s in body["steps"]] == ["list_pending"], "looked up once, not five times"


def test_init_writes_a_working_config(tmp_path: Path) -> None:
    """`distill init` must work: the template holds YAML examples with braces."""
    import structlog
    from typer.testing import CliRunner

    from distill.cli import cli
    from distill.config import load_config

    try:
        r = CliRunner().invoke(cli, ["init", str(tmp_path / "f"), "--org", "Test Co"])
    finally:
        # The CLI points logging at the runner's (now closed) stderr; restore it for the
        # tests that follow.
        structlog.reset_defaults()
    assert r.exit_code == 0, r.output
    cfg = load_config(tmp_path / "f" / "distill.yaml")
    assert cfg.org == "Test Co" and cfg.auto.enabled and not cfg.auth.enabled


def test_sign_in_guides_never_mention_a_key() -> None:
    from distill.connect import KEY_PLACEHOLDER, guides

    g = guides("https://kb.acme.io", sign_in=True)
    for name in ("claude-code", "claude-ai", "codex", "cursor", "vscode", "mcp"):
        text = g[name].snippet + " ".join(g[name].steps)
        assert KEY_PLACEHOLDER not in text and "Bearer" not in text and "--key" not in text, name


def test_init_takes_the_model_you_choose(tmp_path: Path) -> None:
    import structlog
    from typer.testing import CliRunner

    from distill.cli import cli
    from distill.config import load_config

    try:
        r = CliRunner().invoke(cli, ["init", str(tmp_path / "f"), "--model", "phi4-mini"])
    finally:
        structlog.reset_defaults()
    assert r.exit_code == 0, r.output
    cfg = load_config(tmp_path / "f" / "distill.yaml")
    assert cfg.llm.models["strong"].model == "phi4-mini"


def test_version_flag_prints_the_version() -> None:
    from typer.testing import CliRunner

    from distill import __version__
    from distill.cli import cli

    r = CliRunner().invoke(cli, ["--version"])
    assert r.exit_code == 0, r.output
    assert r.output.strip() == f"distill {__version__}"


def test_graph_trace_and_sessions_views(keyed: App, llm: ScriptedLLM) -> None:
    h_pub = {"Authorization": "Bearer coder-key"}
    h_lead = {"Authorization": "Bearer exec-key"}
    with TestClient(create_app(keyed), base_url="http://127.0.0.1:8780") as c:
        g = c.get("/api/graph", headers=h_pub).json()
        labels = {n["label"] for n in g["nodes"]}
        assert "Deploying the billing service" in labels and "Globex acquisition talks" not in labels
        assert g["counts"]["unit"] > 3 and g["counts"]["topic"] >= 1
        ids = {n["id"] for n in g["nodes"]}
        assert all(e["source"] in ids and e["target"] in ids for e in g["edges"])
        assert {"about", "cites"} <= {e["kind"] for e in g["edges"]}
        lead = c.get("/api/graph", headers=h_lead).json()
        assert "Globex acquisition talks" in {n["label"] for n in lead["nodes"]}

        unit = next(n for n in g["nodes"] if n["label"] == "Deploying the billing service")
        answer(keyed, "How do I deploy billing?", ["everyone"], reporter="claude-code",
               use_briefs=False)
        t = c.get(f"/api/units/{unit['id']}/trace", headers=h_pub).json()
        stages = [e["stage"] for e in t["events"]]
        assert stages[0] == "read" and "proposed" in stages and "used" in stages
        assert any(u["by"] == "claude-code" for u in t["usage"])
        secret = next(n for n in lead["nodes"] if n["label"] == "Globex acquisition talks")
        assert c.get(f"/api/units/{secret['id']}/trace", headers=h_pub).status_code == 404

        llm.extract_rules[CORRECTION] = [{
            "kind": "fact", "title": "Billing deploy approvals",
            "body": "Billing service deploys need two approvals in #platform.",
            "quote": CORRECTION, "topics": ["deploys"], "confidence": 0.9}]
        Distill(key="coder-key", http=c).send_trace("sess-9", JSONL)
        run_sleep(keyed)
        sessions = c.get("/api/sessions", headers=h_pub).json()
        s = next(x for x in sessions if x["session"] == "sess-9")
        assert s["agent"] == "claude-code" and s["status"] == "read"
        assert s["learned"] and s["learned"][0]["title"] == "Billing deploy approvals"
