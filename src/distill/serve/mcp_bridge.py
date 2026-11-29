"""A local MCP server that forwards to a remote knowledge factory.

Some MCP clients only launch local commands (stdio) -- Claude Desktop's config file, older
IDE plugins, some agent frameworks. For them:

    distill mcp --url https://distill.acme.internal --key dk_...

runs a stdio MCP server on the person's machine that serves the same tools by calling the
factory's REST API with their key. Nothing but the URL and key is needed locally: no data
folder, no model, no index. The session-start instructions are the factory's injected
context for that key, fetched when the client connects.
"""

from __future__ import annotations

from typing import Any

try:
    from mcp.server.mcpserver import MCPServer as FastMCP
except ImportError:  # pragma: no cover -- SDK 1.x
    from mcp.server.fastmcp import FastMCP  # type: ignore[no-redef,attr-defined]

from ..client import Distill, DistillError
from .context import USAGE


def build_bridge(kb: Distill, org: str = "the organization") -> FastMCP:
    try:
        instructions = kb.context()
    except (DistillError, OSError) as e:  # still serve the tools; say why the summary is gone
        instructions = USAGE.format(org=org) + f"\n\n(The knowledge summary could not be " \
                                                f"loaded: {e})"
    mcp = FastMCP("distill", instructions=instructions)

    def safe(fn: Any, *a: Any, **kw: Any) -> Any:
        try:
            return fn(*a, **kw)
        except (DistillError, OSError) as e:
            return {"error": str(e)}

    @mcp.tool()
    def ask(question: str) -> Any:
        """Answer a question from the knowledge base, with numbered citations."""
        return safe(kb.ask, question)

    @mcp.tool()
    def search_knowledge(query: str, k: int = 6) -> Any:
        """Search curated knowledge units (with sources, owner and freshness)."""
        return safe(kb.search, query, k)

    @mcp.tool()
    def get_unit(unit_id: str) -> Any:
        """Fetch one knowledge unit by id, with its sources and history."""
        return safe(kb.get_unit, unit_id)

    @mcp.tool()
    def get_brief(topic: str) -> Any:
        """The precomputed briefing for a topic: a summary plus likely questions."""
        page = safe(kb.browse_topic, topic)
        if isinstance(page, dict) and page.get("brief"):
            return {"topic": page.get("topic"), "brief": page["brief"]}
        return {"error": f"no brief for {topic!r}; try list_topics"}

    @mcp.tool()
    def list_skills() -> Any:
        """The organization's documented procedures (how we do things)."""
        return safe(kb.list_knowledge, "procedure", 0, 200)

    @mcp.tool()
    def list_topics() -> Any:
        """Everything the knowledge base covers, by topic. Call this first."""
        return safe(kb.list_topics)

    @mcp.tool()
    def browse_topic(topic: str, kind: str | None = None) -> Any:
        """All knowledge on one topic: its brief and a summary line per unit."""
        return safe(kb.browse_topic, topic, kind)

    @mcp.tool()
    def list_knowledge(kind: str | None = None, offset: int = 0, limit: int = 50) -> Any:
        """Page through every unit you may read, newest first."""
        return safe(kb.list_knowledge, kind, offset, limit)

    @mcp.tool()
    def find_experts(topic: str, k: int = 5) -> Any:
        """Who in the organization knows about this, when nothing is written down."""
        return safe(kb.find_experts, topic, k)

    @mcp.tool()
    def whats_new(days: int = 7) -> Any:
        """What changed in the organization's knowledge recently, as Markdown."""
        return safe(kb.whats_new, days)

    @mcp.tool()
    def get_context() -> Any:
        """The knowledge at a glance: most used units, topics, open questions."""
        return safe(kb.context)

    @mcp.tool()
    def flag_knowledge(what_is_wrong: str, suggested_update: str | None = None,
                       unit_id: str | None = None, source_ref: str | None = None) -> Any:
        """Report knowledge that is missing, outdated or wrong. A curator fixes it."""
        return safe(kb.flag, what_is_wrong, suggested_update, unit_id, source_ref)

    return mcp


def run_bridge(url: str, key: str | None) -> None:
    with Distill(url, key) as kb:
        build_bridge(kb).run("stdio")
