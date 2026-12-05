"""The MCP server: the factory's knowledge as tools for any agent.

Agents are the factory's main readers, so this is its main door. Two ways in:

* **HTTP** at ``/mcp`` on ``distill serve`` -- the usual one. Each agent connects by URL with
  its own API key (``serve.api_keys``); the key decides which groups it reads as and how its
  questions and flags are attributed. Nothing to install on the agent's machine.
* **stdio** via ``distill mcp`` -- for a client that only launches local commands. It reads as
  fixed groups (``--groups``, default ``serve.default_groups``).

Tools follow the knowledge-factory loop: agents *read* knowledge and *flag* what is missing
or wrong while they work; they never edit it. The curator does that, on the next sleep.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from contextvars import ContextVar
from pathlib import Path
from typing import Any, TypeVar

try:  # MCP Python SDK 2.x renamed FastMCP to MCPServer; the decorator API is the same.
    from mcp.server.mcpserver import Context
    from mcp.server.mcpserver import MCPServer as FastMCP
except ImportError:  # pragma: no cover -- SDK 1.x
    from mcp.server.fastmcp import Context, FastMCP  # type: ignore[no-redef,attr-defined]

from mcp.types import ToolAnnotations

try:
    from mcp.server.mcpserver.exceptions import ToolError
except ImportError:  # pragma: no cover -- SDK 1.x
    from mcp.server.fastmcp.exceptions import ToolError  # type: ignore[no-redef,import-not-found]

from ..app import App, open_app
from ..errors import DistillError
from ..model import ADMIN, Kind, Signal, SignalKind
from ..people.digest import build_digest
from ..people.experts import find_experts as find_experts_
from ..people.lifecycle import fresh_since, is_stale, owner_of
from ..store.search import search_chunks, search_units
from ..wake.acl import visible
from . import catalog, operator
from .answer import answer
from .context import USAGE, build_context

_T = TypeVar("_T")

Identity = tuple[list[str], str]
"""The groups an agent reads as, and the name its questions and flags are attributed to."""

Resolver = Callable[[Mapping[str, str]], Identity]
"""Authenticates an HTTP request's headers into an identity (raises if it cannot)."""

READ_ONLY = ToolAnnotations(read_only_hint=True, open_world_hint=False)
REPORTS = ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=False)
CHANGES = ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=False)
UNDOES = ToolAnnotations(read_only_hint=False, destructive_hint=True, open_world_hint=False)

OPERATOR_TOOLS = frozenset({
    "inbox", "list_pending", "show_change", "factory_status", "list_keys",
    "approve_change", "reject_change", "retire_unit", "confirm_unit", "dismiss_report",
    "issue_key", "revoke_key", "run_now"})
"""Tools for running the factory. Listed only to reviewer keys; other agents never see
them (and a call from one is refused)."""

REQUEST_HEADERS: ContextVar[Mapping[str, str] | None] = ContextVar("distill_mcp_headers",
                                                                   default=None)
"""The current HTTP request's headers, set by the server's /mcp door, so the instructions an
agent receives when it connects can be built for that agent."""


def _per_agent_instructions(server: FastMCP, render: Callable[[], str]) -> None:
    """Make the server's instructions -- the text MCP clients load into the session when they
    connect -- computed per connection instead of fixed at start-up."""
    low = getattr(server, "_lowlevel_server", None)
    if low is None:  # pragma: no cover -- unknown SDK shape: keep the static text
        return
    cls = type(low)
    dynamic = type(f"PerAgent{cls.__name__}", (cls,), {
        "instructions": property(lambda _self: render(), lambda _self, _v: None)})
    low.__class__ = dynamic


def build_server(app: App, read_as: Sequence[str] | None = None,
                 name: str = "mcp-agent", *, resolve: Resolver | None = None,
                 automation: Any = None) -> FastMCP:
    """``read_as`` / ``name``: the fixed identity of a stdio agent (default groups:
    ``serve.default_groups``). ``resolve``: for HTTP, derive the identity per request from
    its headers instead -- one server, many agents, each with its own key."""
    fixed: Identity = (list(read_as or app.cfg.serve.default_groups), name)

    def who(ctx: Context | None, action: str) -> Identity:
        ident = fixed
        if resolve is not None and ctx is not None:
            try:
                headers = ctx.headers
            except (ValueError, LookupError, AttributeError):  # called outside a request
                headers = None
            if headers is not None:
                ident = resolve(headers)
        app.index.log_call(ident[1], action)
        return ident

    def render_instructions() -> str:
        groups = fixed[0]
        headers = REQUEST_HEADERS.get()
        if resolve is not None and headers is not None:
            try:
                groups = resolve(headers)[0]
            except Exception:
                return USAGE.format(org=app.cfg.org)
        try:
            return build_context(app, groups)
        except Exception:  # the connection must not fail because the summary did
            return USAGE.format(org=app.cfg.org)

    def current_groups() -> list[str]:
        headers = REQUEST_HEADERS.get()
        if resolve is not None and headers is not None:
            try:
                return resolve(headers)[0]
            except Exception:
                return []
        return fixed[0]

    def operator_actor(ctx: Context | None, action: str) -> operator.Actor:
        groups, me = who(ctx, action)
        actor = operator.actor_for(app, me, groups)
        if not actor.reviewer:
            raise ToolError("running the factory takes a reviewer key; this key only reads "
                            "knowledge")
        return actor

    def guarded(fn: Callable[..., _T], *args: Any) -> _T:
        """Errors an agent should read and relay (no such change, not allowed ...)."""
        try:
            return fn(*args)
        except DistillError as e:
            raise ToolError(str(e)) from e

    mcp = FastMCP(
        "distill",
        instructions=USAGE.format(org=app.cfg.org),
    )
    _per_agent_instructions(mcp, render_instructions)

    def unit_dict(u: Any, full: bool = True) -> dict[str, Any]:
        d: dict[str, Any] = {"id": u.id, "kind": u.kind.value, "title": u.title,
                             "topics": u.topics, "version": u.version}
        if full:
            d["body"] = u.body
            d["sources"] = [{"title": s.title, "uri": s.uri,
                             "date": s.timestamp.date().isoformat() if s.timestamp else None}
                            for s in u.sources[:5]]
            when = u.newest_source_date()
            d["as_of"] = when.date().isoformat() if when else None
            d["owner"] = owner_of(app, u)
            d["produced_by"] = u.generated_by
            if is_stale(app, u):
                d["warning"] = (f"not re-confirmed since {fresh_since(u):%Y-%m-%d}; may be "
                                "outdated -- check with the owner")
        return d

    @mcp.tool(annotations=READ_ONLY)
    def search_knowledge(query: str, k: int = 6, include_unreviewed: bool = False,
                         ctx: Context | None = None) -> list[dict[str, Any]]:
        """Search curated knowledge units. With include_unreviewed, also return recent raw
        material that the curator has not consolidated yet (marked unreviewed)."""
        groups, me = who(ctx, "search_knowledge")
        hits = search_units(app.index, app.embedder, query, groups, k=k)
        app.index.log_hits(me, [h.unit.id for h in hits], "search")
        out = [unit_dict(h.unit) for h in hits]
        if include_unreviewed:
            out += [{"unreviewed": True, "title": h.chunk.doc_title, "uri": h.chunk.doc_uri,
                     "text": h.chunk.text}
                    for h in search_chunks(app.index, app.embedder, query, groups, k=3)]
        return out

    @mcp.tool(annotations=READ_ONLY)
    def ask(question: str, ctx: Context | None = None) -> dict[str, Any]:
        """Answer a question from the knowledge base, with numbered citations."""
        groups, who_ = who(ctx, "ask")
        a = answer(app, question, groups, reporter=who_)
        return {"answer": a.text, "answered": a.answered,
                "citations": [{"n": c.n, "kind": c.kind, "id": c.id, "title": c.title,
                               "uri": c.uri} for c in a.citations]}

    @mcp.tool(annotations=READ_ONLY)
    def get_unit(unit_id: str, ctx: Context | None = None) -> dict[str, Any]:
        """Fetch one knowledge unit by id, with its sources."""
        groups, me = who(ctx, "get_unit")
        u = app.index.unit(unit_id)
        if u is None or not visible(u.acl, groups):
            return {"error": f"no unit {unit_id}"}
        app.index.log_hits(me, [u.id], "get")
        return unit_dict(u)

    @mcp.tool(annotations=READ_ONLY)
    def get_brief(topic: str, ctx: Context | None = None) -> dict[str, Any]:
        """Get the precomputed briefing for a topic: a summary plus likely questions and
        answers. Cheaper than several searches when you need the lay of the land."""
        groups, me = who(ctx, "get_brief")
        hits = search_units(app.index, app.embedder, topic, groups, k=1,
                            kinds=[Kind.BRIEF.value])
        if not hits:
            return {"error": f"no brief for {topic!r}"}
        app.index.log_hits(me, [hits[0].unit.id], "brief")
        return unit_dict(hits[0].unit)

    @mcp.tool(annotations=READ_ONLY)
    def list_skills(ctx: Context | None = None) -> list[dict[str, Any]]:
        """List the organization's documented procedures (how we do things)."""
        groups, _ = who(ctx, "list_skills")
        return [unit_dict(u, full=False) for u in app.index.units(kinds=[Kind.PROCEDURE.value])
                if visible(u.acl, groups)]

    @mcp.tool(annotations=REPORTS)
    def flag_knowledge(what_is_wrong: str, suggested_update: str | None = None,
                       unit_id: str | None = None, source_ref: str | None = None,
                       ctx: Context | None = None) -> dict[str, str]:
        """Report knowledge that is missing, outdated or wrong, ideally with the correct
        version and where you learned it. A curator reviews it on the next sleep."""
        groups, who_ = who(ctx, "flag_knowledge")
        s = Signal(kind=SignalKind.FLAG, text=what_is_wrong, suggested_update=suggested_update,
                   unit_id=unit_id, source_ref=source_ref, reporter=who_,
                   acl=[g for g in groups if g not in (ADMIN, app.cfg.review.reviewer_group)]
                   or ["everyone"])
        app.index.add_signal(s)
        return {"id": s.id, "status": "recorded; the curator will review it"}

    @mcp.tool(annotations=READ_ONLY)
    def find_experts(topic: str, k: int = 5, ctx: Context | None = None
                     ) -> list[dict[str, Any]]:
        """Who in the organization knows about this? People ranked by what they wrote, own,
        verified and reviewed. Use it when the knowledge base has no answer, to tell the
        user whom to ask."""
        groups, _ = who(ctx, "find_experts")
        return [{"name": e.name, "roles": e.roles, "because_of": e.units[:4]}
                for e in find_experts_(app, topic, groups, k=k)]

    @mcp.tool(annotations=READ_ONLY)
    def list_topics(ctx: Context | None = None) -> list[dict[str, Any]]:
        """Everything the knowledge base covers, by topic: how many units of each kind, whether
        a precomputed brief exists, and when the topic last changed. Call this first to see
        what you can ask about."""
        groups, _ = who(ctx, "list_topics")
        return catalog.topic_index(app, groups)

    @mcp.tool(annotations=READ_ONLY)
    def browse_topic(topic: str, kind: str | None = None, ctx: Context | None = None
                     ) -> dict[str, Any]:
        """All knowledge on one topic (optionally one kind: fact, procedure, data_access,
        decision, glossary): the topic's brief if there is one, and a summary line per unit.
        Fetch any unit in full with get_unit."""
        groups, _ = who(ctx, "browse_topic")
        return catalog.topic_page(app, groups, topic, kind)

    @mcp.tool(annotations=READ_ONLY)
    def list_knowledge(kind: str | None = None, offset: int = 0, limit: int = 50,
                       ctx: Context | None = None) -> dict[str, Any]:
        """Page through every unit you may read, newest first, a summary line each. Use
        offset to continue; 'total' says how many there are."""
        groups, _ = who(ctx, "list_knowledge")
        return catalog.page(app, groups, kind, offset, limit)

    @mcp.tool(annotations=READ_ONLY)
    def get_context(ctx: Context | None = None) -> str:
        """The organization's knowledge at a glance, for you: how to use this server, the most
        used knowledge, the topics, and the questions nobody has answered yet. Most clients
        load this automatically at the start of a session; call it if yours did not."""
        groups, _ = who(ctx, "get_context")
        return build_context(app, groups)

    @mcp.tool(annotations=READ_ONLY)
    def whats_new(days: int = 7, ctx: Context | None = None) -> str:
        """What the organization learned or changed its mind about recently, what waits for
        review and what has gone stale -- as Markdown."""
        groups, _ = who(ctx, "whats_new")
        return build_digest(app, groups, max(1, min(days, 365))).to_markdown(app.cfg.org)

    # -- running the factory (reviewer keys only) -------------------------------------------

    @mcp.tool(annotations=READ_ONLY)
    def inbox(ctx: Context | None = None) -> dict[str, Any]:
        """Everything waiting for a person: changes to decide, reports from agents and people,
        questions nothing answered, stale knowledge, and what the factory applied on its own
        this week. Start here when asked what needs attention."""
        actor = operator_actor(ctx, "inbox")
        box = operator.inbox(app, actor, automation)
        box["pending"] = operator.pending(app, actor)
        return box

    @mcp.tool(annotations=READ_ONLY)
    def list_pending(ctx: Context | None = None) -> list[dict[str, Any]]:
        """Changes waiting for a decision, numbered. The number or the id works anywhere a
        change is asked for."""
        return guarded(operator.pending, app, operator_actor(ctx, "list_pending"))

    @mcp.tool(annotations=READ_ONLY)
    def show_change(ref: str, ctx: Context | None = None) -> dict[str, Any]:
        """One waiting change in full: the proposed text, the current text it would replace,
        and the evidence it rests on. Show the person the difference before they decide."""
        return guarded(operator.show_change, app, operator_actor(ctx, "show_change"), ref)

    @mcp.tool(annotations=READ_ONLY)
    def factory_status(ctx: Context | None = None) -> dict[str, Any]:
        """The factory's state: automation (last and next sleep, buffer), the review queue,
        recent sleeps and the last retention check."""
        operator_actor(ctx, "factory_status")
        return guarded(operator.factory_status, app, automation)

    @mcp.tool(annotations=READ_ONLY)
    def list_keys(ctx: Context | None = None) -> list[dict[str, Any]]:
        """Keys that can connect, and the groups each reads."""
        return guarded(operator.list_keys, app, operator_actor(ctx, "list_keys"))

    @mcp.tool(annotations=CHANGES)
    def approve_change(ref: str, note: str | None = None, edited_body: str | None = None,
                       ctx: Context | None = None) -> dict[str, Any]:
        """Approve a waiting change (by number or id), optionally with corrected wording.
        Only when the person has decided to approve it."""
        actor = operator_actor(ctx, "approve_change")
        return guarded(operator.approve_change, app, actor, ref, note, edited_body)

    @mcp.tool(annotations=UNDOES)
    def reject_change(ref: str, note: str | None = None,
                      ctx: Context | None = None) -> dict[str, Any]:
        """Reject a waiting change (by number or id), with the reason if given."""
        return guarded(operator.reject_change, app, operator_actor(ctx, "reject_change"), ref, note)

    @mcp.tool(annotations=UNDOES)
    def retire_unit(unit_id: str, note: str | None = None,
                    ctx: Context | None = None) -> dict[str, Any]:
        """Take a unit out of circulation (it stays in history), e.g. something applied
        automatically that is wrong."""
        return guarded(operator.retire, app, operator_actor(ctx, "retire_unit"), unit_id, note)

    @mcp.tool(annotations=CHANGES)
    def confirm_unit(unit_id: str, note: str | None = None,
                     ctx: Context | None = None) -> dict[str, Any]:
        """Confirm a unit is still true as written (resets its review clock)."""
        return guarded(operator.verify, app, operator_actor(ctx, "confirm_unit"), unit_id, note)

    @mcp.tool(annotations=CHANGES)
    def dismiss_report(signal_id: str, ctx: Context | None = None) -> dict[str, Any]:
        """Dismiss a report or an unanswered question that needs no action."""
        return guarded(operator.dismiss, app, operator_actor(ctx, "dismiss_report"), signal_id)

    @mcp.tool(annotations=CHANGES)
    def issue_key(name: str, groups: list[str] | None = None,
                  ctx: Context | None = None) -> dict[str, Any]:
        """Issue a key for an agent or a person (name like cursor-priya; groups it may read,
        default everyone). The key is in this result only: give it to the person."""
        return guarded(operator.issue_key, app, operator_actor(ctx, "issue_key"), name, groups)

    @mcp.tool(annotations=UNDOES)
    def revoke_key(name: str, ctx: Context | None = None) -> dict[str, Any]:
        """Revoke a key; agents using it stop working immediately."""
        return guarded(operator.revoke_key, app, operator_actor(ctx, "revoke_key"), name)

    @mcp.tool(annotations=CHANGES)
    def run_now(job: str, ctx: Context | None = None) -> dict[str, Any]:
        """Run an ingest or a sleep now instead of waiting for the schedule (job: ingest or
        sleep)."""
        return guarded(operator.run_now, operator_actor(ctx, "run_now"), job, automation)

    # Reviewer keys see the operator tools; everyone else gets the knowledge tools only.
    list_all = mcp.list_tools

    async def list_for_caller() -> Any:
        tools = await list_all()
        if operator.actor_for(app, "", current_groups()).reviewer:
            return tools
        return [t for t in tools if t.name not in OPERATOR_TOOLS]

    mcp.list_tools = list_for_caller  # type: ignore[method-assign]

    return mcp


def run(config_path: Path | None, groups: Sequence[str] | None = None,
        name: str = "mcp-agent") -> None:
    app = open_app(config_path=config_path)
    try:
        build_server(app, groups, name).run("stdio")
    finally:
        app.close()
