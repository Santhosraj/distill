"""The sign-in pages: choose a provider, come back from it, or sign in locally.

The OAuth endpoints agent platforms call (/authorize, /token, /register, discovery) come from
the MCP SDK; these are the person-facing steps in between, plus web-app sign-in (a cookie
session for people who open the web app).
"""

from __future__ import annotations

import html
import secrets
import time
from typing import Any

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from mcp.server.auth.provider import AuthorizeError

from . import identity
from .identity import Identity, SignInError
from .server import PENDING_TTL, DistillOAuthProvider, h

COOKIE = "distill_session"
LOOPBACK = {"127.0.0.1", "::1", "localhost"}

_PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>{title}</title>
<style>
:root {{ --bg:#f5f2eb; --panel:#fffdf8; --ink:#1c1b18; --muted:#7d786e; --rule:#e2dccf;
        --accent:#1d5a48; --accent-ink:#fbfaf6; }}
@media (prefers-color-scheme: dark) {{ :root {{ --bg:#131311; --panel:#1a1a17; --ink:#ece8df;
        --muted:#8f897d; --rule:#2d2b26; --accent:#7cc2a6; --accent-ink:#0f1f19; }} }}
body {{ margin:0; background:var(--bg); color:var(--ink);
       font:16px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif; }}
main {{ max-width:420px; margin:12vh auto; padding:28px; background:var(--panel);
       border:1px solid var(--rule); border-radius:10px; }}
h1 {{ font:400 26px "Iowan Old Style",Palatino,Georgia,serif; margin:0 0 6px; }}
p {{ color:var(--muted); margin:0 0 18px; }}
a.b, button {{ display:block; width:100%; box-sizing:border-box; text-align:center;
       padding:10px 14px; margin:8px 0; border-radius:7px; border:1px solid var(--rule);
       background:var(--panel); color:var(--ink); text-decoration:none; font:inherit;
       cursor:pointer; }}
.primary {{ background:var(--accent); color:var(--accent-ink); border-color:var(--accent); }}
</style></head><body><main>{body}</main></body></html>"""


def page(title: str, body: str, status: int = 200) -> HTMLResponse:
    return HTMLResponse(_PAGE.format(title=html.escape(title), body=body), status_code=status)


def router(provider: DistillOAuthProvider, org: str) -> APIRouter:
    r = APIRouter()
    cfg = provider.cfg
    callback = f"{provider.issuer}/auth/callback"

    def finish(state: str, ident: Identity) -> Response:
        try:
            url, access, pend = provider.complete(state, ident)
        except AuthorizeError as e:
            return page("Sign-in expired", f"<h1>Sign-in expired</h1><p>{html.escape(str(e))}"
                        "</p>", 400)
        if access is None:
            return page("Not allowed", f"<h1>Not allowed</h1><p>{html.escape(ident.email)} "
                        f"is not allowed to use {html.escape(org)}'s knowledge factory. Ask "
                        "whoever runs it to add your account or your company's domain.</p>",
                        403)
        if not pend.get("web"):
            return RedirectResponse(url, status_code=302)
        token = provider.issue("web", ident, ["distill"], None, refresh=False,
                               ttl_s=cfg.web_session_hours * 3600)
        resp = RedirectResponse(str(pend.get("next") or "/"), status_code=302)
        resp.set_cookie(COOKIE, token.access_token, max_age=cfg.web_session_hours * 3600,
                        httponly=True, samesite="lax",
                        secure=provider.issuer.startswith("https://"))
        return resp

    @r.get("/auth/choose", response_class=HTMLResponse)
    def choose(req: str) -> HTMLResponse:
        if provider.pending(req) is None:
            raise HTTPException(400, "this sign-in expired; start again")
        links = "".join(f'<a class="b" href="/auth/start/{i}?req={html.escape(req)}">Continue '
                        f"with {html.escape(p.label)}</a>" for i, p in enumerate(cfg.sign_in))
        return page(f"Sign in to {org}", f"<h1>Sign in</h1><p>to {html.escape(org)}'s "
                    f"knowledge</p>{links}")

    @r.get("/auth/start/{i}")
    def start(i: int, req: str, request: Request) -> Response:
        pend = provider.pending(req)
        if pend is None:
            raise HTTPException(400, "this sign-in expired; start again")
        p = provider.provider(i)
        if p.type == "local":
            return RedirectResponse(f"/auth/local?req={req}&i={i}", status_code=302)
        verifier, challenge = identity.pkce_pair()
        nonce = secrets.token_urlsafe(16)
        provider.idx.oauth_put("pending", h(req), {**pend, "upstream": {
            "i": i, "verifier": verifier, "nonce": nonce}}, time.time() + PENDING_TTL)
        try:
            return RedirectResponse(identity.authorize_url(p, callback, req, nonce, challenge),
                                    status_code=302)
        except SignInError as e:
            return page("Sign-in unavailable", f"<h1>Sign-in unavailable</h1><p>"
                        f"{html.escape(str(e))}</p>", 500)

    @r.get("/auth/callback")
    def upstream_callback(state: str = "", code: str = "", error: str = "") -> Response:
        pend = provider.pending(state) if state else None
        if error or pend is None or "upstream" not in pend:
            return page("Sign-in failed", "<h1>Sign-in failed</h1><p>"
                        f"{html.escape(error or 'This sign-in expired; start again.')}</p>", 400)
        up = pend["upstream"]
        try:
            ident = identity.finish(provider.provider(int(up["i"])), code, callback,
                                    up["verifier"], up["nonce"])
        except SignInError as e:
            return page("Sign-in failed", f"<h1>Sign-in failed</h1><p>{html.escape(str(e))}"
                        "</p>", 400)
        return finish(state, ident)

    def local_ok(request: Request) -> bool:
        return bool(request.client and request.client.host in LOOPBACK) and bool(cfg.owners)

    @r.get("/auth/local", response_class=HTMLResponse)
    def local_page(req: str, request: Request) -> HTMLResponse:
        if not local_ok(request):
            return page("Not available", "<h1>Not available</h1><p>Local sign-in only works "
                        "on the computer running the factory, for its owner.</p>", 403)
        if provider.pending(req) is None:
            raise HTTPException(400, "this sign-in expired; start again")
        who = html.escape(cfg.owners[0])
        return page(f"Sign in to {org}", f"<h1>Sign in</h1><p>to {html.escape(org)}'s "
                    f"knowledge on this computer, as <b>{who}</b>.</p>"
                    f'<form method="post" action="/auth/local"><input type="hidden" name="req" '
                    f'value="{html.escape(req)}"><button class="primary">Continue as {who}'
                    "</button></form>")

    @r.post("/auth/local")
    def local_sign_in(request: Request, req: str = Form(...)) -> Response:
        if not local_ok(request):
            raise HTTPException(403, "local sign-in only works on this computer")
        email = cfg.owners[0].lower()
        return finish(req, Identity(email=email, name=email, provider="local", verified=True,
                                    domain=email.rsplit("@", 1)[-1]))

    @r.get("/auth/login")
    def web_login(next: str = "/") -> Response:
        if not cfg.sign_in:
            raise HTTPException(404, "sign-in is not configured")
        safe_next = next if next.startswith("/") and not next.startswith("//") else "/"
        state = provider.start_web(safe_next)
        target = f"/auth/start/0?req={state}" if len(cfg.sign_in) == 1 else \
            f"/auth/choose?req={state}"
        return RedirectResponse(target, status_code=302)

    @r.post("/auth/logout")
    def web_logout(request: Request) -> Response:
        token = request.cookies.get(COOKIE)
        if token:
            provider.idx.oauth_delete("access", h(token))
        resp = RedirectResponse("/", status_code=303)
        resp.delete_cookie(COOKIE)
        return resp

    @r.get("/api/auth")
    def auth_info() -> dict[str, Any]:
        """How people sign in to this factory (no credentials needed to ask)."""
        return {"sign_in": [p.label for p in cfg.sign_in], "keys": cfg.keys,
                "login": "/auth/login" if cfg.sign_in else None}

    return r
