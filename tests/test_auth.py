"""Sign-in instead of keys: the OAuth flow agent platforms run, the access rules, the
upstream identity checks, and web sessions."""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from fastapi.testclient import TestClient

from distill.app import App
from distill.auth import identity
from distill.auth.identity import Identity, SignInError
from distill.auth.server import access_for
from distill.config import AuthConfig, GroupRule, SignInProvider
from distill.serve.api import create_app
from distill.sleep.cycle import run_sleep
from distill.wake.ingest import ingest

BASE = "http://127.0.0.1:8780"
REDIRECT = "http://127.0.0.1:9999/callback"


@pytest.fixture
def signed(app: App) -> App:
    ingest(app)
    run_sleep(app)
    app.cfg.auth = AuthConfig(sign_in=[SignInProvider(type="local")],
                              owners=["owner@acme.com"], allow_domains=["acme.com"])
    return app


def _client(app: App, **kw: Any) -> TestClient:
    return TestClient(create_app(app, **kw), base_url=BASE, client=("127.0.0.1", 50000),
                      follow_redirects=False)


def _pkce() -> tuple[str, str]:
    v = secrets.token_urlsafe(48)
    return v, base64.urlsafe_b64encode(hashlib.sha256(v.encode()).digest()).rstrip(b"=").decode()


def _sign_in(c: TestClient) -> dict[str, Any]:
    """What Claude Code / claude.ai / Codex do on their own when the person clicks Connect."""
    # 1. An unauthenticated MCP request says where sign-in is.
    r = c.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
               headers={"Accept": "application/json, text/event-stream"})
    assert r.status_code == 401
    challenge = r.headers["www-authenticate"]
    assert "resource_metadata=" in challenge
    meta_url = challenge.split('resource_metadata="')[1].rstrip('"')
    # 2. Discovery.
    resource = c.get(urlparse(meta_url).path).json()
    assert resource["resource"] == f"{BASE}/mcp"
    server = c.get("/.well-known/oauth-authorization-server").json()
    assert server["issuer"].rstrip("/") == BASE and "S256" in server["code_challenge_methods_supported"]
    # 3. Dynamic client registration.
    reg = c.post(urlparse(server["registration_endpoint"]).path, json={
        "redirect_uris": [REDIRECT], "token_endpoint_auth_method": "none",
        "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"],
        "client_name": "test-client"}).json()
    # 4. Authorize with PKCE -> sign in -> back to the client with a code.
    verifier, challenge_s = _pkce()
    r = c.get(urlparse(server["authorization_endpoint"]).path, params={
        "response_type": "code", "client_id": reg["client_id"], "redirect_uri": REDIRECT,
        "code_challenge": challenge_s, "code_challenge_method": "S256", "state": "xyz",
        "scope": "distill", "resource": f"{BASE}/mcp"})
    assert r.status_code in (302, 307), r.text
    r = c.get(urlparse(r.headers["location"]).path + "?" + urlparse(r.headers["location"]).query)
    assert r.status_code == 302 and r.headers["location"].startswith("/auth/local")
    page = c.get(r.headers["location"])
    assert page.status_code == 200 and "owner@acme.com" in page.text
    req = parse_qs(urlparse(r.headers["location"]).query)["req"][0]
    back = c.post("/auth/local", data={"req": req})
    assert back.status_code == 302 and back.headers["location"].startswith(REDIRECT)
    q = parse_qs(urlparse(back.headers["location"]).query)
    assert q["state"] == ["xyz"]
    # 5. Exchange the code.
    tok = c.post(urlparse(server["token_endpoint"]).path, data={
        "grant_type": "authorization_code", "code": q["code"][0], "redirect_uri": REDIRECT,
        "client_id": reg["client_id"], "code_verifier": verifier,
        "resource": f"{BASE}/mcp"}).json()
    assert tok["access_token"].startswith("dat_") and tok["refresh_token"].startswith("drt_")
    # The code works once.
    again = c.post(urlparse(server["token_endpoint"]).path, data={
        "grant_type": "authorization_code", "code": q["code"][0], "redirect_uri": REDIRECT,
        "client_id": reg["client_id"], "code_verifier": verifier})
    assert again.status_code == 400
    return {"token": tok, "client_id": reg["client_id"], "server": server}


def test_agent_platform_signs_in_without_any_key(signed: App) -> None:
    with _client(signed) as c:
        s = _sign_in(c)
        h = {"Authorization": f"Bearer {s['token']['access_token']}"}
        me = c.get("/api/me", headers=h).json()
        assert me["name"] == "owner@acme.com" and me["reviewer"]
        # The MCP endpoint now answers, with the operator tools (owners review).
        r = c.post("/mcp", headers={**h, "Accept": "application/json, text/event-stream",
                                    "MCP-Protocol-Version": "2025-06-18"},
                   json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        assert r.status_code == 200
        assert "approve_change" in {t["name"] for t in r.json()["result"]["tools"]}
        # Refresh rotates both tokens; the old refresh token stops working.
        token_path = urlparse(s["server"]["token_endpoint"]).path
        new = c.post(token_path, data={"grant_type": "refresh_token", "client_id": s["client_id"],
                                       "refresh_token": s["token"]["refresh_token"]}).json()
        assert new["access_token"] != s["token"]["access_token"]
        assert c.post(token_path, data={"grant_type": "refresh_token",
                                        "client_id": s["client_id"],
                                        "refresh_token": s["token"]["refresh_token"]}
                      ).status_code == 400
        assert c.get("/api/me", headers=h).status_code == 401, "the old access token is gone"


def test_signing_in_does_not_need_keys_but_keys_can_be_turned_off(signed: App,
                                                                   monkeypatch: pytest.MonkeyPatch
                                                                   ) -> None:
    _rec, secret = signed.keys.add("script", ["everyone"], by="t", by_groups=["*"])
    with _client(signed) as c:
        assert c.get("/api/me", headers={"Authorization": f"Bearer {secret}"}).status_code == 200
    signed.cfg.auth.keys = False
    with _client(signed) as c:
        r = c.get("/api/me", headers={"Authorization": f"Bearer {secret}"})
        assert r.status_code == 401 and "sign-in" in r.json()["detail"]


def test_local_sign_in_is_only_for_this_computer(signed: App) -> None:
    c = TestClient(create_app(signed), base_url=BASE, client=("10.0.0.7", 5000),
                   follow_redirects=False)
    state = signed.index  # any pending request will do for the check
    del state
    r = c.get("/auth/local", params={"req": "x"})
    assert r.status_code == 403


def test_web_sessions_sign_in_and_resist_cross_site_requests(signed: App) -> None:
    with _client(signed) as c:
        r = c.get("/auth/login", params={"next": "/#/review"})
        r = c.get(r.headers["location"])
        req = parse_qs(urlparse(r.headers["location"]).query)["req"][0]
        r = c.post("/auth/local", data={"req": req})
        assert r.status_code == 302 and r.headers["location"] == "/#/review"
        assert "distill_session" in r.cookies or "distill_session" in c.cookies
        assert c.get("/api/me").json()["name"] == "owner@acme.com"
        # A change sent with only the cookie (as a cross-site form would) is refused.
        assert c.post("/api/flags", json={"what_is_wrong": "x"}).status_code == 403
        assert c.post("/api/flags", json={"what_is_wrong": "x"},
                      headers={"X-Distill": "1"}).status_code == 200
        assert c.get("/auth/login", params={"next": "//evil.example"}).status_code == 302
        info = c.get("/api/auth").json()
        assert info["sign_in"] == ["this computer"] and info["login"] == "/auth/login"


# -- who may sign in -------------------------------------------------------------------------

def _id(email: str, provider: str = "google", hd: str | None = None,
        tenant: str | None = None, verified: bool = True) -> Identity:
    return Identity(email=email, name=email, provider=provider, verified=verified,
                    domain=email.split("@")[1], org_verified_domain=hd, tenant=tenant)


def test_access_rules_for_an_organization() -> None:
    cfg = AuthConfig(
        sign_in=[SignInProvider(type="google", client_id="x"),
                 SignInProvider(type="microsoft", client_id="y", tenant="common")],
        allow_domains=["acme.com"], microsoft_tenants=["tid-acme"],
        groups=[GroupRule(domains=["acme.com"], groups=["staff"]),
                GroupRule(emails=["priya@acme.com"], groups=["reviewers", "leadership"])])
    a = access_for(cfg, _id("sam@acme.com", hd="acme.com"), "reviewers")
    assert a is not None and a.groups == ["everyone", "staff"] and not a.reviewer
    p = access_for(cfg, _id("priya@acme.com", hd="acme.com"), "reviewers")
    assert p is not None and p.reviewer and "leadership" in p.groups
    # A personal Google account using a company address is not a company account.
    assert access_for(cfg, _id("sam@acme.com", hd=None), "reviewers") is None
    assert access_for(cfg, _id("eve@gmail.com"), "reviewers") is None
    assert access_for(cfg, _id("sam@acme.com", hd="acme.com", verified=False), "reviewers") is None
    # Microsoft: only accounts of the named tenant.
    assert access_for(cfg, _id("sam@acme.com", "microsoft", tenant="tid-acme"), "reviewers")
    assert access_for(cfg, _id("sam@acme.com", "microsoft", tenant="tid-other"),
                      "reviewers") is None


def test_access_rules_for_an_individual() -> None:
    cfg = AuthConfig(sign_in=[SignInProvider(type="github", client_id="z")],
                     owners=["me@example.org"])
    me = access_for(cfg, _id("me@example.org", "github"), "reviewers")
    assert me is not None and me.reviewer and "*" in me.groups
    assert access_for(cfg, _id("someone@example.org", "github"), "reviewers") is None


def test_nobody_is_let_in_by_default() -> None:
    cfg = AuthConfig(sign_in=[SignInProvider(type="local")])
    assert access_for(cfg, _id("a@b.com", "local"), "reviewers") is None


# -- the upstream identity checks ------------------------------------------------------------

def _jwt(claims: dict[str, Any]) -> str:
    enc = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).rstrip(b"=").decode()  # noqa: E731
    return f"{enc({'alg': 'RS256'})}.{enc(claims)}.sig"


def test_google_identity_is_checked(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("G_SECRET", "s")
    p = SignInProvider(type="google", client_id="cid", client_secret_env="G_SECRET")
    good = {"iss": "https://accounts.google.com", "aud": "cid", "nonce": "n1",
            "email": "Sam@Acme.com", "email_verified": True, "hd": "acme.com", "name": "Sam"}

    def make(claims: dict[str, Any]) -> httpx.Client:
        def handler(req: httpx.Request) -> httpx.Response:
            assert b"code_verifier=v1" in req.content
            return httpx.Response(200, json={"id_token": _jwt(claims), "access_token": "a"})
        return httpx.Client(transport=httpx.MockTransport(handler))

    ident = identity.finish(p, "code", "https://kb/auth/callback", "v1", "n1", http=make(good))
    assert ident.email == "sam@acme.com" and ident.org_verified_domain == "acme.com"
    for bad, why in [({**good, "aud": "other"}, "not issued"), ({**good, "nonce": "zz"}, "match"),
                     ({**good, "iss": "https://evil"}, "issuer")]:
        with pytest.raises(SignInError, match=why):
            identity.finish(p, "code", "https://kb/auth/callback", "v1", "n1", http=make(bad))
    url = identity.authorize_url(p, "https://kb/auth/callback", "st", "n1", "ch")
    q = parse_qs(urlparse(url).query)
    assert q["code_challenge_method"] == ["S256"] and q["nonce"] == ["n1"]
