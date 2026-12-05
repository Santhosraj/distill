"""The REST API, the MCP endpoint for agents, and the web app -- one server.

Agents come first: they read through ``/mcp`` (MCP over HTTP) or the REST routes, each with
its own API key. People mostly come to the web app to decide what the review gate holds back
and to correct what agents report; the factory ingests and sleeps on its own (``auto.py``).

Every request runs as a *caller* with a set of groups. Reads are filtered by those groups;
approving or rejecting a change, ingesting and sleeping require the reviewer group. A
reviewer still only sees changes whose content they could read.

Callers authenticate with ``Authorization: Bearer <key>``; keys are configured as names of
environment variables (``serve.api_keys``), never stored in the config file. ``--no-auth``
accepts anonymous callers with ``serve.default_groups`` -- and, only when bound to loopback,
as the local administrator, who is after all the person holding the data folder.
"""

from __future__ import annotations

import hmac
import json
import os
import threading
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import timedelta
from importlib import resources
from typing import TYPE_CHECKING, Any

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, PlainTextResponse
from pydantic import BaseModel, Field

from .. import __version__
from ..app import App
from ..errors import DistillError
from ..eval.metrics import collect
from ..model import (
    ADMIN,
    EVERYONE,
    Change,
    ChangeStatus,
    Kind,
    KnowledgeUnit,
    Signal,
    SignalKind,
    SignalStatus,
    UnitStatus,
    utcnow,
)
from ..people.authoring import edit_unit, retire_unit, write_unit
from ..people.digest import build_digest
from ..people.experts import find_experts
from ..people.lifecycle import due_at, fresh_since, is_stale, owner_of, set_owner, stale_units
from ..people.lifecycle import verify as verify_unit
from ..sleep.review import approve, reject
from ..store.search import search_chunks, search_units
from ..wake.acl import visible
from ..wake.ingest import IngestStats, ingest_document
from ..wake.traces import trace_document
from . import catalog, operator, views
from .answer import answer
from .context import build_context

if TYPE_CHECKING:
    from ..auto import Automation

ASGIApp = Callable[[dict[str, Any], Any, Any], Awaitable[None]]


@dataclass
class Caller:
    name: str
    groups: list[str]
    reviewer: bool = False


class AskIn(BaseModel):
    question: str
    use_briefs: bool = True


class FlagIn(BaseModel):
    what_is_wrong: str
    suggested_update: str | None = None
    unit_id: str | None = None
    source_ref: str | None = None


class DecisionIn(BaseModel):
    note: str | None = None
    body: str | None = None
    title: str | None = None


@dataclass
class _Jobs:
    lock: threading.Lock = field(default_factory=threading.Lock)
    running: str | None = None
    last: dict[str, Any] = field(default_factory=dict)


def _unit_out(u: KnowledgeUnit, app: App | None = None) -> dict[str, Any]:
    out = u.model_dump(mode="json")
    if app is not None:
        due = due_at(app, u)
        out["steward"] = {"owner": owner_of(app, u), "fresh_since": fresh_since(u).isoformat(),
                          "due": due.isoformat() if due else None,
                          "stale": is_stale(app, u)}
    return out


class WriteIn(BaseModel):
    title: str
    body: str
    kind: Kind = Kind.FACT
    topics: list[str] = Field(default_factory=list)
    acl: list[str] = Field(default_factory=lambda: [EVERYONE])
    owner: str | None = None
    note: str | None = None


class EditIn(BaseModel):
    title: str | None = None
    body: str | None = None
    topics: list[str] | None = None
    note: str | None = None


class ToolCallIn(BaseModel):
    name: str
    arguments: dict[str, Any] = Field(default_factory=dict)


class ChatMessage(BaseModel):
    role: str = "user"
    content: str


class AssistantIn(BaseModel):
    messages: list[ChatMessage] = Field(min_length=1)


class ExecuteIn(BaseModel):
    tool: str
    args: dict[str, Any] = Field(default_factory=dict)


class KeyIn(BaseModel):
    name: str
    groups: list[str] = Field(default_factory=lambda: [EVERYONE])
    note: str | None = None


class TraceIn(BaseModel):
    session_id: str = Field(min_length=1, max_length=200)
    transcript: str | list[dict[str, Any]]
    """Claude Code JSONL, JSONL or a list of chat messages ({role, content}), or plain text."""
    format: str = "auto"
    agent: str | None = None
    title: str | None = None


class RetireIn(BaseModel):
    note: str | None = None


class OwnerIn(BaseModel):
    owner: str


class VerifyIn(BaseModel):
    note: str | None = None


def _change_visible(c: Change, caller: Caller, app: App) -> bool:
    if c.unit is not None and not visible(c.unit.acl, caller.groups):
        return False
    for t in c.target_ids:
        u = app.index.unit(t)
        if u is not None and not visible(u.acl, caller.groups):
            return False
    return True


def _transport_security(cfg: Any) -> Any:
    """DNS-rebinding protection for /mcp when listening on loopback, allowing the names the
    factory is legitimately reached by (its public URL, serve.allowed_hosts)."""
    from urllib.parse import urlsplit

    from mcp.server.transport_security import TransportSecuritySettings

    if cfg.serve.host not in ("127.0.0.1", "localhost", "::1"):
        return None             # listening on the network: authentication is the guard
    hosts = ["127.0.0.1:*", "localhost:*", "[::1]:*"]
    origins = ["http://127.0.0.1:*", "http://localhost:*", "http://[::1]:*"]
    names = list(cfg.serve.allowed_hosts)
    if cfg.auto.public_url:
        names.append(urlsplit(cfg.auto.public_url).hostname or "")
    for n in filter(None, names):
        hosts += [n, f"{n}:*"]
        origins += [f"https://{n}", f"http://{n}", f"https://{n}:*", f"http://{n}:*"]
    return TransportSecuritySettings(enable_dns_rebinding_protection=True,
                                     allowed_hosts=hosts, allowed_origins=origins)


class _McpDoor:
    """Routes ``/mcp`` to the MCP app, turning away callers without a valid key first."""

    def __init__(self, app: ASGIApp, mcp_app: ASGIApp,
                 identify: Callable[[Mapping[str, str]], Caller],
                 challenge: str = "Bearer") -> None:
        self.app, self.mcp_app, self.identify = app, mcp_app, identify
        self.challenge = challenge.encode()

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        path = scope.get("path", "")
        if scope["type"] != "http" or not (path == "/mcp" or path.startswith("/mcp/")):
            await self.app(scope, receive, send)
            return
        headers = {k.decode("latin-1").lower(): v.decode("latin-1")
                   for k, v in scope.get("headers", [])}
        try:
            self.identify(headers)
        except HTTPException as e:
            body = json.dumps({"detail": e.detail}).encode()
            await send({"type": "http.response.start", "status": e.status_code,
                        "headers": [(b"content-type", b"application/json"),
                                    (b"www-authenticate", self.challenge)]})
            await send({"type": "http.response.body", "body": body})
            return
        from .mcp_server import REQUEST_HEADERS

        token = REQUEST_HEADERS.set(headers)
        try:
            await self.mcp_app(scope, receive, send)
        finally:
            REQUEST_HEADERS.reset(token)


def create_app(app: App, *, no_auth: bool = False, local_admin: bool = False,
               automation: Automation | None = None, mcp: bool = True) -> FastAPI:
    """``automation``: the running factory loop, if any (started and stopped with the
    server). ``mcp``: also serve the MCP endpoint at ``/mcp``."""
    cfg = app.cfg
    reviewer_group = cfg.review.reviewer_group
    jobs = _Jobs()

    oauth = None
    issuer = ""
    if cfg.auth.enabled:
        from ..auth.server import DistillOAuthProvider

        loopback = cfg.serve.host in ("127.0.0.1", "localhost", "::1")
        issuer = (cfg.auto.public_url or (f"http://127.0.0.1:{cfg.serve.port}" if loopback
                                          else "")).rstrip("/")
        if not issuer:
            raise DistillError("sign-in needs auto.public_url: the address people and agent "
                               "platforms reach this factory at (https://...)")
        oauth = DistillOAuthProvider(app, issuer)

    def from_token(token: str) -> Caller | None:
        if oauth is None:
            return None
        d = oauth.lookup(token)
        if d is None:
            return None
        return Caller(str(d["subject"]), list(d["groups"]), bool(d["reviewer"]))

    def identify(headers: Mapping[str, str]) -> Caller:
        auth = headers.get("authorization", "")
        if auth.lower().startswith("bearer "):
            token = auth[7:].strip()
            signed_in = from_token(token)
            if signed_in is not None:
                return signed_in
            if token.startswith("dat_"):
                raise HTTPException(401, "sign-in expired; sign in again")
            if oauth is not None and not cfg.auth.keys:
                raise HTTPException(401, "this factory uses sign-in, not keys")
            for k in cfg.serve.api_keys:
                secret = os.environ.get(k.key_env, "")
                if secret and hmac.compare_digest(secret.encode(), token.encode()):
                    return Caller(k.name, list(k.groups), reviewer_group in k.groups
                                  or ADMIN in k.groups)
            rec = app.keys.verify(token)
            if rec is not None:
                return Caller(rec.name, list(rec.groups), reviewer_group in rec.groups)
            raise HTTPException(401, "invalid API key")
        if no_auth:
            agent = headers.get("x-agent-name", "").strip()
            if agent:   # a keyless agent reads public knowledge, never as the local admin
                return Caller(agent[:60], list(cfg.serve.default_groups), False)
            groups = list(cfg.serve.default_groups)
            if local_admin:
                groups += [ADMIN, reviewer_group]
            return Caller("local", groups, local_admin)
        raise HTTPException(401, "missing API key (Authorization: Bearer ...)")

    def caller(request: Request) -> Caller:
        # People in the web app: a sign-in cookie (only when no bearer credential is sent).
        session = request.cookies.get("distill_session")
        if session and "authorization" not in request.headers:
            signed_in = from_token(session)
            if signed_in is not None:
                # Cookies ride along on cross-site requests; changes need our own header.
                if request.method not in ("GET", "HEAD", "OPTIONS") and \
                        request.headers.get("x-distill") != "1":
                    raise HTTPException(403, "missing X-Distill header")
                return signed_in
        return identify(request.headers)

    def _actor(c: Caller) -> operator.Actor:
        return operator.Actor(c.name, list(c.groups), c.reviewer)

    def used(action: str) -> Any:
        """Count a direct REST call as a use of ``action``, under the name of the matching MCP
        tool, so the Agents page sees agents that use HTTP or ``distill-agent`` as well as MCP.
        The web app's own requests (marked ``X-Distill``) are not counted: it polls."""
        def count(request: Request, c: Caller = Depends(caller)) -> None:
            if request.headers.get("x-distill") != "1":
                app.index.log_call(c.name, action)
        return Depends(count)

    mcp_server: Any = None
    mcp_app: Any = None
    if mcp:
        from .mcp_server import build_server

        def resolve(headers: Mapping[str, str]) -> tuple[list[str], str]:
            c = identify(headers)
            # An agent reads as its key's groups. The local administrator's extra groups are
            # not lent to an anonymous local agent: it reads public knowledge.
            if c.name == "local":
                agent = headers.get("x-agent-name", "local-agent")[:60]
                return list(cfg.serve.default_groups), agent
            return c.groups, c.name

        mcp_server = build_server(app, resolve=resolve, automation=automation)
        mcp_app = mcp_server.streamable_http_app(
            streamable_http_path="/mcp", stateless_http=True, json_response=True,
            host=cfg.serve.host, transport_security=_transport_security(cfg))

    @asynccontextmanager
    async def lifespan(_api: FastAPI) -> AsyncIterator[None]:
        if automation is not None:
            automation.start()
        try:
            if mcp_server is not None:
                async with mcp_server.session_manager.run():
                    yield
            else:
                yield
        finally:
            if automation is not None:
                automation.stop()

    api = FastAPI(title="distill", version=__version__, lifespan=lifespan,
                  description="Curated organizational knowledge for agents and people. "
                              "Agents: the MCP endpoint at /mcp offers the same reads as tools.")
    if oauth is not None:
        from mcp.server.auth.routes import (
            build_resource_metadata_url,
            create_auth_routes,
            create_protected_resource_routes,
        )
        from mcp.server.auth.settings import ClientRegistrationOptions, RevocationOptions
        from pydantic import AnyHttpUrl

        from ..auth.routes import router as auth_router
        from ..auth.server import SCOPE

        api.router.routes.extend(create_auth_routes(
            oauth, AnyHttpUrl(issuer),
            client_registration_options=ClientRegistrationOptions(
                enabled=True, valid_scopes=[SCOPE], default_scopes=[SCOPE]),
            revocation_options=RevocationOptions(enabled=True)))
        api.router.routes.extend(create_protected_resource_routes(
            AnyHttpUrl(f"{issuer}/mcp"), [AnyHttpUrl(issuer)], scopes_supported=[SCOPE],
            resource_name=f"{cfg.org} knowledge"))
        api.include_router(auth_router(oauth, cfg.org))
        challenge = (f'Bearer resource_metadata="'
                     f'{build_resource_metadata_url(AnyHttpUrl(f"{issuer}/mcp"))}"')
    else:
        challenge = "Bearer"
    if mcp_app is not None:
        api.add_middleware(_McpDoor, mcp_app=mcp_app, identify=identify, challenge=challenge)

    def reviewer(c: Caller = Depends(caller)) -> Caller:
        if not c.reviewer:
            raise HTTPException(403, f"requires the {reviewer_group!r} group")
        return c

    @api.exception_handler(DistillError)
    async def _distill_error(_request: Request, exc: DistillError) -> Any:
        from fastapi.responses import JSONResponse

        status = 403 if isinstance(exc, operator.NotAllowed) else 409
        return JSONResponse(status_code=status, content={"detail": str(exc)})

    # The web app: the Next.js build in serve/web when it is there (mounted last, below),
    # else the single-page fallback. The fallback stays reachable at /classic either way.
    web = resources.files("distill.serve") / "web"
    has_web = web.is_dir() and (web / "index.html").is_file()

    def classic() -> str:
        return (resources.files("distill.serve") / "static" / "index.html").read_text("utf-8")

    api.get("/classic", response_class=HTMLResponse, include_in_schema=False)(classic)
    if not has_web:
        api.get("/", response_class=HTMLResponse, include_in_schema=False)(classic)

    @api.get("/api/me")
    def me(c: Caller = Depends(caller)) -> dict[str, Any]:
        return {"name": c.name, "groups": c.groups, "reviewer": c.reviewer, "org": cfg.org}

    @api.get("/api/status")
    def status(c: Caller = Depends(caller)) -> dict[str, Any]:
        m = collect(app)
        m["job"] = {"running": (automation.running if automation else None) or jobs.running,
                    "last": jobs.last}
        m["auto"] = automation.status() if automation else {"enabled": False}
        return m

    # -- for the people overseeing the agents ----------------------------------------------

    @api.get("/api/inbox")
    def inbox(c: Caller = Depends(caller)) -> dict[str, Any]:
        """Everything that waits for a person, in one call: the review queue, what agents
        reported, what they could not get answered, what went stale, and what the factory
        applied on its own this week (to check after the fact)."""
        return operator.inbox(app, _actor(c), automation, unit_out=_unit_out)

    @api.get("/api/pending")
    def pending(c: Caller = Depends(caller)) -> list[dict[str, Any]]:
        """Changes waiting for a decision, numbered (the numbers work wherever an id does)."""
        return operator.pending(app, _actor(c))

    @api.get("/api/pending/{ref}")
    def pending_one(ref: str, c: Caller = Depends(caller)) -> dict[str, Any]:
        """One change in full: proposed text, what it replaces, the evidence."""
        return operator.show_change(app, _actor(c), ref)

    # -- the operator agent: run the factory by talking to it ------------------------------

    @api.post("/api/assistant")
    def assistant_turn(body: AssistantIn, c: Caller = Depends(caller)) -> dict[str, Any]:
        """One turn of the operator agent. Look-ups run; a change comes back as a
        ``proposal`` for the person to confirm with POST /api/assistant/execute."""
        from . import assistant

        actor = _actor(c)
        turn = assistant.run_turn(app, assistant.build_tools(app, actor, automation),
                                  [m.model_dump() for m in body.messages], who=c.name,
                                  reviewer=c.reviewer)
        return {"reply": turn.reply, "proposal": turn.proposal, "steps": turn.steps}

    @api.post("/api/assistant/execute")
    def assistant_execute(body: ExecuteIn, c: Caller = Depends(caller)) -> dict[str, Any]:
        """Carry out a change the person confirmed."""
        from . import assistant

        actor = _actor(c)
        try:
            result = assistant.execute(assistant.build_tools(app, actor, automation),
                                       body.tool, body.args, reviewer=c.reviewer)
        except PermissionError as e:
            raise HTTPException(403, str(e)) from e
        except (ValueError, KeyError) as e:
            raise HTTPException(422, str(e)) from e
        return {"ok": True, "result": result}

    @api.get("/api/agents")
    def agents(days: int = 30, c: Caller = Depends(caller)) -> dict[str, Any]:
        """Who reads the knowledge, how much, and how often they leave without an answer."""
        rows = app.index.activity(utcnow() - timedelta(days=max(1, min(days, 365))))
        keys = [*({"name": k.name, "groups": k.groups, "source": "config"}
                  for k in cfg.serve.api_keys),
                *(r.public() for r in app.keys.all() if r.active)]
        return {"callers": rows, "keys": keys if c.reviewer else [],
                "mcp_path": "/mcp" if mcp else None}

    # -- keys: people issue them for their agents -----------------------------------------

    @api.post("/api/keys")
    def issue_key(body: KeyIn, c: Caller = Depends(reviewer)) -> dict[str, Any]:
        """Issue a key for an agent. The secret is in this response only."""
        if any(k.name == body.name for k in cfg.serve.api_keys):
            raise HTTPException(409, f"{body.name!r} is configured in serve.api_keys")
        rec, secret = app.keys.add(body.name, body.groups, by=c.name, by_groups=c.groups,
                                   note=body.note or "")
        return {**rec.public(), "key": secret}

    @api.get("/api/connect")
    def connect_guides(request: Request, c: Caller = Depends(caller)) -> dict[str, Any]:
        """Setup for every supported agent platform, for this factory's URL. Keys appear as
        a placeholder for the page to fill in."""
        from ..connect import KEY_PLACEHOLDER, guides

        base = cfg.auto.public_url or str(request.base_url).rstrip("/")
        return {"url": base, "placeholder": KEY_PLACEHOLDER,
                "sign_in": cfg.auth.enabled,
                "guides": [g.as_dict() for g in guides(base, sign_in=cfg.auth.enabled).values()]}

    @api.delete("/api/keys/{name}")
    def revoke_key(name: str, c: Caller = Depends(reviewer)) -> dict[str, Any]:
        return app.keys.revoke(name).public()

    @api.post("/api/signals/{signal_id}/dismiss")
    def dismiss(signal_id: str, c: Caller = Depends(reviewer)) -> dict[str, str]:
        s = next((s for s in app.index.signals(None) if s.id == signal_id), None)
        if s is None or not visible(s.acl, c.groups):
            raise HTTPException(404, "no such signal")
        app.index.set_signal_status(signal_id, SignalStatus.DISMISSED)
        return {"status": "dismissed"}

    @api.get("/api/search", dependencies=[used("search_knowledge")])
    def search(q: str, k: int = 8, raw: bool = False,
               c: Caller = Depends(caller)) -> list[dict[str, Any]]:
        if raw:
            return [{"chunk_id": h.chunk.id, "title": h.chunk.doc_title, "uri": h.chunk.doc_uri,
                     "text": h.chunk.text, "similarity": h.similarity}
                    for h in search_chunks(app.index, app.embedder, q, c.groups, k=k)]
        hits = search_units(app.index, app.embedder, q, c.groups, k=k)
        app.index.log_hits(c.name, [h.unit.id for h in hits], "search")
        return [{**_unit_out(h.unit, app), "similarity": h.similarity} for h in hits]

    # -- for agent platforms: the injected layer and their transcripts ---------------------

    @api.get("/api/context", response_class=PlainTextResponse,
             dependencies=[used("get_context")])
    def context(max_chars: int | None = None, c: Caller = Depends(caller)) -> str:
        """The text to put at the start of an agent's session (system prompt / injected
        context), built for the caller's groups. Changes when the curator sleeps."""
        return build_context(app, c.groups, max_chars=max_chars)

    # -- tools, generically: any platform can list and call them over plain HTTP ----------

    @api.get("/api/tools")
    def tools(format: str = "json_schema", c: Caller = Depends(caller)) -> list[dict[str, Any]]:
        """The knowledge tools as function definitions: format=json_schema, openai,
        anthropic or mcp. Run one with POST /api/tools/call."""
        from ..client import tool_specs

        if format not in ("json_schema", "openai", "anthropic", "mcp"):
            raise HTTPException(422, "format must be json_schema, openai, anthropic or mcp")
        return tool_specs(format)  # type: ignore[arg-type]

    @api.post("/api/tools/call")
    def tools_call(body: ToolCallIn, c: Caller = Depends(caller)) -> dict[str, Any]:
        """Run a tool the model chose. Errors come back as ``is_error`` results for the
        model to read, not as HTTP errors."""
        a = dict(body.arguments)
        run: dict[str, Any] = {
            "ask": lambda: ask(AskIn(question=a["question"]), c),
            "search_knowledge": lambda: search(q=a["query"], k=int(a.get("k", 6)), c=c),
            "get_unit": lambda: unit(a["unit_id"], c),
            "list_topics": lambda: topics(c),
            "browse_topic": lambda: topic(a["topic"], a.get("kind"), c),
            "find_experts": lambda: experts(q=a["topic"], k=int(a.get("k", 5)), c=c),
            "whats_new": lambda: digest(int(a.get("days", 7)), c),
            "get_context": lambda: context(None, c),
            "flag_knowledge": lambda: flag(FlagIn(**a), c),
        }
        fn = run.get(body.name)
        if fn is None:
            return {"is_error": True, "result": f"unknown tool {body.name!r}"}
        app.index.log_call(c.name, body.name)
        try:
            return {"is_error": False, "result": fn()}
        except KeyError as e:
            return {"is_error": True, "result": f"{body.name}: missing argument {e}"}
        except (TypeError, ValueError) as e:
            return {"is_error": True, "result": f"{body.name}: bad arguments: {e}"}
        except HTTPException as e:
            return {"is_error": True, "result": str(e.detail)}
        except DistillError as e:
            return {"is_error": True, "result": str(e)}

    @api.post("/api/traces")
    def trace(body: TraceIn, c: Caller = Depends(caller)) -> dict[str, Any]:
        """An agent session's transcript, for the curator to learn from on its next sleep.
        Never served raw; whatever it yields waits for a reviewer."""
        if not cfg.traces.accept:
            raise HTTPException(403, "this factory does not accept transcripts")
        acl = [g for g in c.groups if g not in (ADMIN, reviewer_group)] or [EVERYONE]
        doc = trace_document(agent=body.agent or c.name, session_id=body.session_id,
                             transcript=body.transcript, acl=acl, fmt=body.format,
                             title=body.title, max_chars=cfg.traces.max_chars)
        if doc is None:
            return {"status": "ignored", "reason": "no person in the transcript"}
        st = IngestStats(source=doc.source)
        ingest_document(app, doc, st)
        return {"status": "queued" if st.new_or_changed else "unchanged",
                "chunks": st.chunks, "redacted": st.redactions}

    @api.get("/api/units", dependencies=[used("list_knowledge")])
    def units(kind: str | None = None, topic: str | None = None,
              status: str = Query("active"), c: Caller = Depends(caller)) -> list[dict[str, Any]]:
        statuses = None if status == "all" else [UnitStatus(status)]
        return [_unit_out(u, app) for u in app.index.units(
                    statuses=statuses, kinds=[kind] if kind else None, topic=topic)
                if visible(u.acl, c.groups)]

    # -- people: write, correct, steward, keep up, find who knows ---------------------------

    def _change_out(ch: Change) -> dict[str, Any]:
        return {"id": ch.id, "op": ch.op.value, "needs_review": ch.needs_review,
                "status": ch.status.value, "unit": _unit_out(ch.unit, app) if ch.unit else None}

    @api.post("/api/units")
    def write(body: WriteIn, c: Caller = Depends(caller)) -> dict[str, Any]:
        return _change_out(write_unit(
            app, author=c.name, groups=c.groups, title=body.title, body=body.body,
            kind=body.kind, topics=body.topics, acl=body.acl, owner=body.owner, note=body.note))

    @api.patch("/api/units/{unit_id}")
    def edit(unit_id: str, body: EditIn, c: Caller = Depends(caller)) -> dict[str, Any]:
        return _change_out(edit_unit(app, unit_id, author=c.name, groups=c.groups,
                                     body=body.body, title=body.title, topics=body.topics,
                                     note=body.note))

    @api.post("/api/units/{unit_id}/verify")
    def verify(unit_id: str, body: VerifyIn, c: Caller = Depends(caller)) -> dict[str, Any]:
        u = app.index.unit(unit_id)
        if u is None or not visible(u.acl, c.groups):
            raise HTTPException(404, "no such unit")
        # Vouching resets the review clock, so it takes the owner or a reviewer -- otherwise
        # any reader (or agent key) could quietly clear the stale queue.
        if not c.reviewer and owner_of(app, u) not in {c.name, *c.groups}:
            raise HTTPException(403, "only the unit's owner or a reviewer can verify it")
        return _unit_out(verify_unit(app, unit_id, by=c.name, groups=c.groups, note=body.note),
                         app)

    @api.post("/api/units/{unit_id}/retire")
    def retire(unit_id: str, body: RetireIn, c: Caller = Depends(caller)) -> dict[str, Any]:
        return _change_out(retire_unit(app, unit_id, author=c.name, groups=c.groups,
                                       note=body.note))

    @api.post("/api/units/{unit_id}/owner")
    def owner(unit_id: str, body: OwnerIn, c: Caller = Depends(reviewer)) -> dict[str, Any]:
        return _unit_out(set_owner(app, unit_id, body.owner, by=c.name, groups=c.groups), app)

    @api.get("/api/stale")
    def stale(owner: str | None = None, c: Caller = Depends(caller)) -> list[dict[str, Any]]:
        return [{**_unit_out(s.unit, app), "overdue_days": s.overdue_days}
                for s in stale_units(app, c.groups, owner=owner)]

    @api.get("/api/digest", response_class=PlainTextResponse,
             dependencies=[used("whats_new")])
    def digest(days: int = 7, c: Caller = Depends(caller)) -> str:
        return build_digest(app, c.groups, days).to_markdown(cfg.org)

    @api.get("/api/topics", dependencies=[used("list_topics")])
    def topics(c: Caller = Depends(caller)) -> list[dict[str, Any]]:
        return catalog.topic_index(app, c.groups)

    @api.get("/api/topics/{topic}", dependencies=[used("browse_topic")])
    def topic(topic: str, kind: str | None = None,
              c: Caller = Depends(caller)) -> dict[str, Any]:
        return catalog.topic_page(app, c.groups, topic, kind)

    @api.get("/api/catalog")
    def catalog_page(kind: str | None = None, offset: int = 0, limit: int = 50,
                     c: Caller = Depends(caller)) -> dict[str, Any]:
        return catalog.page(app, c.groups, kind, offset, limit)

    # -- views for people: the knowledge graph, a unit's trace, agent sessions ------------

    @api.get("/api/graph")
    def knowledge_graph(c: Caller = Depends(caller)) -> dict[str, Any]:
        """Units, topics, sources and people as a graph, limited to what the caller reads."""
        return views.graph(app, c.groups)

    @api.get("/api/units/{unit_id}/trace")
    def unit_trace(unit_id: str, c: Caller = Depends(caller)) -> dict[str, Any]:
        """How a unit came to be and how it is used, as one timeline."""
        t = views.unit_trace(app, unit_id, c.groups)
        if t is None:
            raise HTTPException(404, "no such unit")
        return t

    @api.get("/api/sessions")
    def agent_sessions(c: Caller = Depends(caller)) -> list[dict[str, Any]]:
        """Agent sessions handed to the curator, and what each one led to."""
        return views.sessions(app, c.groups)

    @api.get("/api/experts", dependencies=[used("find_experts")])
    def experts(q: str, k: int = 5, c: Caller = Depends(caller)) -> list[dict[str, Any]]:
        return [e.__dict__ for e in find_experts(app, q, c.groups, k=k)]

    @api.get("/api/units/{unit_id}", dependencies=[used("get_unit")])
    def unit(unit_id: str, c: Caller = Depends(caller)) -> dict[str, Any]:
        u = app.index.unit(unit_id)
        if u is None or not visible(u.acl, c.groups):
            raise HTTPException(404, "no such unit")
        app.index.log_hits(c.name, [u.id], "get")
        history: list[dict[str, Any]] = []
        seen = {u.id}
        queue = list(u.supersedes)
        while queue:
            h = app.index.unit(queue.pop(0))
            if h is None or h.id in seen or not visible(h.acl, c.groups):
                continue
            seen.add(h.id)
            history.append(_unit_out(h))
            queue.extend(h.supersedes)
        return {**_unit_out(u, app), "history": history, "commits": app.store.history(u)}

    @api.post("/api/ask", dependencies=[used("ask")])
    def ask(body: AskIn, c: Caller = Depends(caller)) -> dict[str, Any]:
        a = answer(app, body.question, c.groups, use_briefs=body.use_briefs, reporter=c.name)
        return {"answer": a.text, "answered": a.answered,
                "citations": [cit.__dict__ for cit in a.citations],
                "used_brief": a.used_brief, "latency_ms": a.latency_ms}

    @api.post("/api/flags", dependencies=[used("flag_knowledge")])
    def flag(body: FlagIn, c: Caller = Depends(caller)) -> dict[str, str]:
        if body.unit_id:
            u = app.index.unit(body.unit_id)
            if u is None or not visible(u.acl, c.groups):
                raise HTTPException(404, "no such unit")
        acl = [g for g in c.groups if g not in (ADMIN, reviewer_group)] or ["everyone"]
        s = Signal(kind=SignalKind.FLAG, text=body.what_is_wrong,
                   suggested_update=body.suggested_update, unit_id=body.unit_id,
                   source_ref=body.source_ref, reporter=c.name, acl=acl)
        app.index.add_signal(s)
        return {"id": s.id, "status": "recorded for the next sleep"}

    @api.get("/api/signals")
    def signals(c: Caller = Depends(reviewer)) -> list[dict[str, Any]]:
        return [s.model_dump(mode="json") for s in app.index.signals()
                if visible(s.acl, c.groups)]

    @api.get("/api/changes")
    def changes(status: str = "pending", c: Caller = Depends(caller)) -> list[dict[str, Any]]:
        st = None if status == "all" else ChangeStatus(status)
        out = []
        for ch in app.index.changes(status=st):
            if st == ChangeStatus.PENDING and not ch.needs_review:
                continue
            if _change_visible(ch, c, app):
                out.append(ch.model_dump(mode="json"))
        return list(reversed(out))

    @api.get("/api/changes/{change_id}")
    def change(change_id: str, c: Caller = Depends(caller)) -> dict[str, Any]:
        ch = app.index.change(change_id)
        if ch is None or not _change_visible(ch, c, app):
            raise HTTPException(404, "no such change")
        targets = [app.index.unit(t) for t in ch.target_ids]
        return {"change": ch.model_dump(mode="json"),
                "targets": [_unit_out(t) for t in targets if t is not None]}

    @api.post("/api/changes/{change_id}/approve")
    def approve_change(change_id: str, body: DecisionIn,
                       c: Caller = Depends(reviewer)) -> dict[str, Any]:
        ch = app.index.change(change_id)
        if ch is None or not _change_visible(ch, c, app):
            raise HTTPException(404, "no such change")
        done = approve(app, change_id, c.name, body=body.body, title=body.title, note=body.note)
        return done.model_dump(mode="json")

    @api.post("/api/changes/{change_id}/reject")
    def reject_change(change_id: str, body: DecisionIn,
                      c: Caller = Depends(reviewer)) -> dict[str, Any]:
        ch = app.index.change(change_id)
        if ch is None or not _change_visible(ch, c, app):
            raise HTTPException(404, "no such change")
        return reject(app, change_id, c.name, body.note).model_dump(mode="json")

    def _background(name: str, fn: Any) -> dict[str, str]:
        if automation is not None:      # the factory loop runs it, under its lock
            automation.request(name)
            return {"status": f"{name} requested"}
        if not jobs.lock.acquire(blocking=False):
            raise HTTPException(409, f"{jobs.running} is already running")
        jobs.running = name

        def run() -> None:
            from ..auto import factory_lock

            try:
                with factory_lock(app, name):
                    jobs.last = {"job": name, "ok": True, "result": fn()}
            except Exception as e:  # surfaced through /api/status
                jobs.last = {"job": name, "ok": False, "error": f"{type(e).__name__}: {e}"}
            finally:
                jobs.running = None
                jobs.lock.release()

        threading.Thread(target=run, daemon=True).start()
        return {"status": f"{name} started"}

    @api.post("/api/ingest")
    def ingest_job(c: Caller = Depends(reviewer)) -> dict[str, str]:
        from ..wake.ingest import ingest

        return _background("ingest",
                           lambda: [s.__dict__ for s in ingest(app, tolerant=True)])

    @api.post("/api/sleep")
    def sleep_job(c: Caller = Depends(reviewer)) -> dict[str, str]:
        from ..sleep.cycle import run_sleep

        return _background("sleep", lambda: run_sleep(app).stats())

    @api.post("/api/regression/clear")
    def clear_regression(c: Caller = Depends(reviewer)) -> dict[str, str]:
        app.index.set_meta("regression_open", None)
        return {"status": "cleared"}

    if has_web:
        from fastapi.staticfiles import StaticFiles

        # Unknown API paths stay JSON 404s for agents, instead of falling through to the
        # web app's HTML 404 page.
        @api.api_route("/api/{rest:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
                       include_in_schema=False)
        def api_not_found(rest: str) -> None:
            raise HTTPException(404, "Not Found")

        # Last, so every API, sign-in and MCP route above wins. Pages hold no data: each one
        # fetches from /api as the signed-in person.
        api.mount("/", StaticFiles(directory=str(web), html=True), name="web")
    return api
