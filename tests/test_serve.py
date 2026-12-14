from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from distill.app import App
from distill.config import ApiKeyConfig
from distill.model import ChangeStatus, Op
from distill.serve.api import create_app
from distill.serve.mcp_server import build_server
from distill.sleep.cycle import run_sleep
from distill.wake.ingest import ingest


@pytest.fixture
def slept_app(app: App) -> App:
    ingest(app)
    run_sleep(app)
    return app


@pytest.fixture
def keys(slept_app: App, monkeypatch: pytest.MonkeyPatch) -> App:
    monkeypatch.setenv("K_STAFF", "staff-key")
    monkeypatch.setenv("K_LEAD", "lead-key")
    slept_app.cfg.serve.api_keys = [
        ApiKeyConfig(name="staff", key_env="K_STAFF", groups=["everyone"]),
        ApiKeyConfig(name="lead", key_env="K_LEAD", groups=["leadership", "reviewers"]),
    ]
    return slept_app


def _h(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


def test_api_requires_auth(keys: App) -> None:
    c = TestClient(create_app(keys))
    assert c.get("/api/units").status_code == 401
    assert c.get("/api/units", headers=_h("wrong")).status_code == 401
    assert c.get("/api/units", headers=_h("staff-key")).status_code == 200


def test_api_filters_by_groups(keys: App) -> None:
    c = TestClient(create_app(keys))
    staff = {u["title"] for u in c.get("/api/units", headers=_h("staff-key")).json()}
    lead = {u["title"] for u in c.get("/api/units", headers=_h("lead-key")).json()}
    assert "Globex acquisition talks" not in staff
    assert "Globex acquisition talks" in lead
    secret = next(u for u in c.get("/api/units", headers=_h("lead-key")).json()
                  if u["title"] == "Globex acquisition talks")
    assert c.get(f"/api/units/{secret['id']}", headers=_h("staff-key")).status_code == 404


def test_api_review_flow(keys: App) -> None:
    c = TestClient(create_app(keys))
    pending = c.get("/api/changes", headers=_h("lead-key")).json()
    sup = next(ch for ch in pending if ch["op"] == "SUPERSEDE")
    # Staff can read the queue but not decide.
    assert c.post(f"/api/changes/{sup['id']}/approve", json={},
                  headers=_h("staff-key")).status_code == 403
    r = c.post(f"/api/changes/{sup['id']}/approve", json={"note": "confirmed with finance"},
               headers=_h("lead-key"))
    assert r.status_code == 200 and r.json()["status"] == "applied"
    again = c.post(f"/api/changes/{sup['id']}/approve", json={}, headers=_h("lead-key"))
    assert again.status_code == 409
    unit = next(u for u in c.get("/api/units", headers=_h("staff-key")).json()
                if u["title"] == "Travel meal reimbursement limit")
    detail = c.get(f"/api/units/{unit['id']}", headers=_h("staff-key")).json()
    assert "$75" in detail["body"] and "$50" in detail["history"][0]["body"]



def test_review_shows_where_the_evidence_lives(keys: App) -> None:
    c = TestClient(create_app(keys))
    sup = next(ch for ch in c.get("/api/changes", headers=_h("lead-key")).json()
               if ch["op"] == "SUPERSEDE")
    shown = c.get(f"/api/pending/{sup['id']}", headers=_h("lead-key")).json()
    sources = shown["proposed"]["sources"]
    assert sources and all(s["uri"] for s in sources)

def test_api_edit_before_approve(keys: App) -> None:
    c = TestClient(create_app(keys))
    contra = next(ch for ch in c.get("/api/changes", headers=_h("lead-key")).json()
                  if ch["op"] == "CONTRADICT")
    body = "The Enterprise plan costs $45 per seat per month (confirmed by Sales Ops)."
    c.post(f"/api/changes/{contra['id']}/approve", json={"body": body}, headers=_h("lead-key"))
    units = c.get("/api/search?q=Enterprise%20plan%20price", headers=_h("staff-key")).json()
    current = [u for u in units if u["title"] == "Enterprise plan price"]
    assert len(current) == 1 and current[0]["body"] == body


def test_api_ask_and_flag(keys: App) -> None:
    c = TestClient(create_app(keys))
    a = c.post("/api/ask", json={"question": "How do I deploy billing?"},
               headers=_h("staff-key")).json()
    assert a["answered"] and a["citations"]
    f = c.post("/api/flags", json={"what_is_wrong": "Deploys now need two approvals",
                                   "suggested_update": "Billing deploys need two approvals."},
               headers=_h("staff-key"))
    assert f.status_code == 200
    sigs = c.get("/api/signals", headers=_h("lead-key")).json()
    assert any(s["text"] == "Deploys now need two approvals" for s in sigs)


def test_no_auth_local_admin(slept_app: App) -> None:
    c = TestClient(create_app(slept_app, no_auth=True, local_admin=True))
    me = c.get("/api/me").json()
    assert me["reviewer"]
    assert "Globex acquisition talks" in {u["title"] for u in c.get("/api/units").json()}
    c2 = TestClient(create_app(slept_app, no_auth=True, local_admin=False))
    assert not c2.get("/api/me").json()["reviewer"]
    assert "Globex acquisition talks" not in {u["title"] for u in c2.get("/api/units").json()}


def test_web_page_served(slept_app: App) -> None:
    c = TestClient(create_app(slept_app, no_auth=True))
    r = c.get("/")
    assert r.status_code == 200 and "<title>distill</title>" in r.text
    # The single-page fallback stays reachable whichever UI is at "/".
    assert c.get("/classic").status_code == 200


def test_web_app_routes(slept_app: App) -> None:
    from importlib import resources

    if not (resources.files("distill.serve") / "web" / "index.html").is_file():
        pytest.skip("web app not built (cd web && npm run export)")
    c = TestClient(create_app(slept_app, no_auth=True))
    # Every page is a static file; routes without the slash redirect to it.
    for page in ("/review/", "/graph/", "/unit/", "/knowledge/", "/ask/"):
        assert c.get(page).status_code == 200, page
    assert c.get("/review", follow_redirects=False).status_code in (301, 307)
    # The router's segment prefetches resolve (the export step writes their flat names).
    assert c.get("/review/__next.review.__PAGE__.txt").status_code == 200
    # The API is matched before the static mount, and unknown API paths stay JSON 404s.
    assert c.get("/api/me").headers["content-type"].startswith("application/json")
    assert c.get("/api/nope").json() == {"detail": "Not Found"}


def _call(server, name: str, args: dict) -> object:  # type: ignore[no-untyped-def]
    res = asyncio.run(server.call_tool(name, args))
    if hasattr(res, "structuredContent") and res.structuredContent is not None:
        sc = res.structuredContent
        return sc.get("result", sc) if isinstance(sc, dict) else sc
    blocks = getattr(res, "content", None) or (res[0] if isinstance(res, tuple) else res)
    texts = [getattr(b, "text", "") for b in blocks]
    parsed = [json.loads(t) if t.strip().startswith(("{", "[")) else t for t in texts]
    if len(parsed) == 1 and not isinstance(parsed[0], dict | str):
        return parsed[0]
    return parsed if len(parsed) != 1 else parsed[0]


def test_mcp_tools(slept_app: App) -> None:
    server = build_server(slept_app)
    names = {t.name for t in asyncio.run(server.list_tools())}
    assert {"search_knowledge", "ask", "get_unit", "get_brief", "list_skills",
            "flag_knowledge"} <= names
    hits = _call(server, "search_knowledge", {"query": "deploy billing"})
    hits = hits if isinstance(hits, list) else [hits]
    assert any("billing" in h["title"].lower() for h in hits)  # type: ignore[union-attr]
    secret = _call(server, "search_knowledge", {"query": "Globex acquisition"})
    secret = secret if isinstance(secret, list) else [secret]
    assert all("Globex" not in str(h) for h in secret)
    skills = _call(server, "list_skills", {})
    skills = skills if isinstance(skills, list) else [skills]
    assert any(s["title"] == "Deploying the billing service" for s in skills)  # type: ignore[index,union-attr]
    flagged = _call(server, "flag_knowledge", {"what_is_wrong": "ARR column renamed",
                                               "suggested_update": "ARR is in arr_usd_v2."})
    assert flagged["status"].startswith("recorded")  # type: ignore[index]


def _list(x: object) -> list:  # type: ignore[type-arg]
    return x if isinstance(x, list) else [x]


def test_mcp_agents_can_see_the_whole_catalogue_within_their_access(slept_app: App) -> None:
    public = build_server(slept_app)
    names = {t.name for t in asyncio.run(public.list_tools())}
    assert {"list_topics", "browse_topic", "list_knowledge", "whats_new",
            "find_experts"} <= names

    topics = _list(_call(public, "list_topics", {}))
    by_topic = {t["topic"]: t for t in topics}  # type: ignore[index]
    assert by_topic and all(t["units"] > 0 for t in topics)  # type: ignore[index]
    page = _call(public, "list_knowledge", {"limit": 3})
    assert page["total"] > 3 and len(page["units"]) == 3  # type: ignore[index]
    everything = _call(public, "list_knowledge", {"limit": 200})
    titles = {u["title"] for u in everything["units"]}  # type: ignore[index]
    assert "Deploying the billing service" in titles and "Globex acquisition talks" not in titles
    first = next(iter(by_topic))
    browsed = _call(public, "browse_topic", {"topic": first})
    assert browsed["units"] and all(first in u["topics"] for u in browsed["units"])  # type: ignore[index]
    assert "knowledge digest" in str(_call(public, "whats_new", {"days": 30}))

    # A trusted agent, registered with wider groups, reads the private knowledge too.
    trusted = build_server(slept_app, ["leadership"], name="exec-assistant")
    all_t = {u["title"] for u in _call(trusted, "list_knowledge", {"limit": 200})["units"]}  # type: ignore[index]
    assert "Globex acquisition talks" in all_t and titles <= all_t
    _call(trusted, "flag_knowledge", {"what_is_wrong": "Offsite date moved"})
    flag = next(s for s in slept_app.index.signals() if s.text == "Offsite date moved")
    assert flag.reporter == "exec-assistant" and flag.acl == ["leadership"]


def test_api_catalogue(keys: App) -> None:
    c = TestClient(create_app(keys))
    staff = c.get("/api/topics", headers=_h("staff-key")).json()
    lead = c.get("/api/topics", headers=_h("lead-key")).json()
    assert sum(t["units"] for t in lead) > sum(t["units"] for t in staff)
    t = staff[0]["topic"]
    assert c.get(f"/api/topics/{t}", headers=_h("staff-key")).json()["units"]
    assert c.get("/api/catalog", headers=_h("staff-key"), params={"limit": 2}).json()["total"] > 2


def test_exports(slept_app: App, tmp_path: Path) -> None:
    from distill.export import export_jsonl, export_skills
    from distill.train.dream_export import export_dream

    n = export_skills(slept_app, tmp_path / "skills")
    assert n >= 2
    skill = (tmp_path / "skills" / "deploying-the-billing-service" / "SKILL.md").read_text()
    assert skill.startswith("---\nname: deploying-the-billing-service")
    rows = export_jsonl(slept_app, tmp_path / "units.jsonl")
    lines = (tmp_path / "units.jsonl").read_text(encoding="utf-8").splitlines()
    assert rows == len(lines) and all("Globex" not in ln for ln in lines)
    d = export_dream(slept_app, tmp_path / "dream.jsonl")
    assert d > 0
    first = json.loads((tmp_path / "dream.jsonl").read_text(encoding="utf-8").splitlines()[0])
    assert [m["role"] for m in first["messages"]] == ["system", "user", "assistant"]
    assert "Globex" not in (tmp_path / "dream.jsonl").read_text(encoding="utf-8")


def test_review_queue_counts_in_status(slept_app: App) -> None:
    from distill.eval.metrics import collect

    m = collect(slept_app)
    assert m["review_queue"]["contradictions"] == 1
    assert m["review_queue"]["supersessions"] == 1
    assert m["units_by_status"]["active"] > 5
    pending = slept_app.index.changes(status=ChangeStatus.PENDING)
    assert {c.op for c in pending if c.needs_review} >= {Op.SUPERSEDE, Op.CONTRADICT}


def _fail_next_accept(loop: asyncio.AbstractEventLoop) -> None:
    """Make the server's next accept fail the way a client that drops mid-handshake makes it
    fail on Windows (WinError 64), whichever kind of asyncio loop it is."""
    err = OSError(22, "The specified network name is no longer available")
    proactor = getattr(loop, "_proactor", None)
    if proactor is not None:
        real_accept = proactor.accept
        state = {"failed": False}

        def accept(sock):  # type: ignore[no-untyped-def]
            if state["failed"]:
                return real_accept(sock)
            state["failed"] = True
            fut = loop.create_future()
            fut.set_exception(err)
            return fut

        proactor.accept = accept
        return
    if not hasattr(loop, "_accept_connection"):
        pytest.skip("not an asyncio loop whose accept can be made to fail (uvloop?)")
    real = loop._accept_connection  # type: ignore[attr-defined]
    failed: list[bool] = []

    def accept_connection(*a, **kw):  # type: ignore[no-untyped-def]
        if not failed:
            failed.append(True)
            raise err
        return real(*a, **kw)

    loop._accept_connection = accept_connection  # type: ignore[attr-defined]


def test_the_server_keeps_listening_after_an_accept_fails() -> None:
    """One failed accept used to close the listening socket on Windows: the factory kept
    curating while every connection to it was refused until a restart."""
    from distill.serve.loop import event_loop

    loop = event_loop()
    errors: list[str] = []
    loop.set_exception_handler(lambda _l, ctx: errors.append(str(ctx.get("message"))))
    _fail_next_accept(loop)

    async def handle(r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        w.write(b"ok")
        await w.drain()
        w.close()

    async def main() -> list[bytes]:
        server = await asyncio.start_server(handle, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        got = []
        for _ in range(2):
            r, w = await asyncio.wait_for(asyncio.open_connection("127.0.0.1", port), 5)
            got.append(await asyncio.wait_for(r.read(), 5))
            w.close()
        server.close()
        return got

    try:
        assert loop.run_until_complete(main()) == [b"ok", b"ok"]
    finally:
        loop.close()
