"""Use a distill knowledge factory from any agent, in any framework.

    from distill.client import Distill

    kb = Distill()                       # DISTILL_URL / DISTILL_KEY from the environment
    system = kb.context()                # the injected layer: put it in the system prompt
    tools = kb.tools("openai")           # or "anthropic", or "json_schema"
    ...
    result = kb.call(name, arguments)    # run whichever tool the model chose
    ...
    kb.send_trace(session_id, messages)  # at the end: the session, for the curator

The client talks to the server's REST API with the agent's own key, so it reads only what
that key may read and its questions and reports carry the agent's name. It needs nothing but
``httpx``. Agents that speak MCP do not need it: point them at ``<url>/mcp``.

The tool definitions are plain JSON in the shapes function-calling APIs expect; nothing here
calls a model.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Literal

import httpx

ToolFormat = Literal["openai", "anthropic", "json_schema", "mcp"]


def _schema(props: dict[str, Any], required: Sequence[str] = ()) -> dict[str, Any]:
    return {"type": "object", "properties": props, "required": list(required),
            "additionalProperties": False}


_S = {"type": "string"}
_I = {"type": "integer"}

TOOLS: list[dict[str, Any]] = [
    {"name": "ask",
     "description": "Answer a question from the organization's curated knowledge, with "
                    "numbered citations. Use it before answering anything organization-"
                    "specific. If it says nothing is written down, say so; do not guess.",
     "parameters": _schema({"question": _S}, ["question"])},
    {"name": "search_knowledge",
     "description": "Search curated knowledge units (facts, procedures, data access, "
                    "decisions, glossary). Returns units with sources, owner and freshness.",
     "parameters": _schema({"query": _S, "k": {**_I, "default": 6}}, ["query"])},
    {"name": "get_unit",
     "description": "One knowledge unit in full, by id, with its sources and history.",
     "parameters": _schema({"unit_id": _S}, ["unit_id"])},
    {"name": "list_topics",
     "description": "Everything the knowledge base covers, by topic, with counts and whether "
                    "a precomputed brief exists. Start here to see what you can ask about.",
     "parameters": _schema({})},
    {"name": "browse_topic",
     "description": "One topic: its precomputed brief and a summary line for each unit.",
     "parameters": _schema({"topic": _S, "kind": {**_S, "description": "optional: fact, "
                            "procedure, data_access, decision or glossary"}}, ["topic"])},
    {"name": "find_experts",
     "description": "Who in the organization knows about a topic, ranked by what they wrote, "
                    "own and verified. Use it when nothing is written down.",
     "parameters": _schema({"topic": _S}, ["topic"])},
    {"name": "whats_new",
     "description": "What changed in the organization's knowledge recently, as Markdown.",
     "parameters": _schema({"days": {**_I, "default": 7}})},
    {"name": "get_context",
     "description": "The organization's knowledge at a glance: how to use it, the most used "
                    "units, the topics, and the questions nobody has answered yet.",
     "parameters": _schema({})},
    {"name": "flag_knowledge",
     "description": "Report knowledge that is missing, outdated or wrong, ideally with the "
                    "correct version and where you learned it. A curator fixes it; never "
                    "edit knowledge yourself.",
     "parameters": _schema({"what_is_wrong": _S, "suggested_update": _S, "unit_id": _S,
                            "source_ref": _S}, ["what_is_wrong"])},
]


def tool_specs(format: ToolFormat = "json_schema",
               only: Sequence[str] | None = None) -> list[dict[str, Any]]:
    """The knowledge tools as function definitions:

    * ``openai`` -- ``{"type": "function", "function": {name, description, parameters}}``
      (OpenAI-compatible chat APIs, vLLM, Ollama, LiteLLM, most frameworks);
    * ``anthropic`` -- ``{name, description, input_schema}`` (Claude tool use);
    * ``json_schema`` -- ``{name, description, parameters}``;
    * ``mcp`` -- ``{name, description, inputSchema}`` (MCP ``tools/list``).
    """
    specs = [t for t in TOOLS if only is None or t["name"] in only]
    if format == "openai":
        return [{"type": "function", "function": dict(t)} for t in specs]
    if format == "anthropic":
        return [{"name": t["name"], "description": t["description"],
                 "input_schema": t["parameters"]} for t in specs]
    if format == "mcp":
        return [{"name": t["name"], "description": t["description"],
                 "inputSchema": t["parameters"]} for t in specs]
    return [dict(t) for t in specs]


class DistillError(RuntimeError):
    pass


class Distill:
    """A client for one knowledge factory, acting as one agent (its key)."""

    def __init__(self, url: str | None = None, key: str | None = None, *,
                 agent: str | None = None, timeout: float = 300,
                 http: httpx.Client | None = None) -> None:
        self.url = (url or os.environ.get("DISTILL_URL") or "http://127.0.0.1:8780").rstrip("/")
        key = key if key is not None else os.environ.get("DISTILL_KEY")
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        if agent:
            headers["X-Agent-Name"] = agent
        self._http = http or httpx.Client(base_url=self.url, headers=headers, timeout=timeout)
        if http is not None:
            self._http.headers.update(headers)
        self._dispatch: dict[str, Callable[..., Any]] = {
            "ask": self.ask, "search_knowledge": self.search, "get_unit": self.get_unit,
            "list_topics": self.list_topics, "browse_topic": self.browse_topic,
            "find_experts": self.find_experts, "whats_new": self.whats_new,
            "flag_knowledge": self.flag, "get_context": self.context,
        }

    # -- plumbing ---------------------------------------------------------------------------

    def _req(self, method: str, path: str, **kw: Any) -> Any:
        r = self._http.request(method, path, **kw)
        if r.status_code >= 400:
            try:
                detail = r.json().get("detail", r.text)
            except ValueError:
                detail = r.text
            raise DistillError(f"{method} {path}: {r.status_code} {detail}")
        return r.text if r.headers.get("content-type", "").startswith("text/") else r.json()

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> Distill:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    # -- the injected layer -----------------------------------------------------------------

    def context(self, max_chars: int | None = None) -> str:
        """Text for the start of a session (system prompt): how to use the knowledge, the
        most used units, the topics and the open questions -- for this agent's audience."""
        params = {"max_chars": max_chars} if max_chars else None
        return str(self._req("GET", "/api/context", params=params))

    # -- reading ----------------------------------------------------------------------------

    def ask(self, question: str) -> dict[str, Any]:
        out: dict[str, Any] = self._req("POST", "/api/ask", json={"question": question})
        return out

    def search(self, query: str, k: int = 6) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = self._req("GET", "/api/search", params={"q": query, "k": k})
        return out

    def get_unit(self, unit_id: str) -> dict[str, Any]:
        out: dict[str, Any] = self._req("GET", f"/api/units/{unit_id}")
        return out

    def list_topics(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = self._req("GET", "/api/topics")
        return out

    def browse_topic(self, topic: str, kind: str | None = None) -> dict[str, Any]:
        out: dict[str, Any] = self._req("GET", f"/api/topics/{topic}",
                                        params={"kind": kind} if kind else None)
        return out

    def list_knowledge(self, kind: str | None = None, offset: int = 0, limit: int = 50
                       ) -> dict[str, Any]:
        params: dict[str, Any] = {"offset": offset, "limit": limit}
        if kind:
            params["kind"] = kind
        out: dict[str, Any] = self._req("GET", "/api/catalog", params=params)
        return out

    def find_experts(self, topic: str, k: int = 5) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = self._req("GET", "/api/experts",
                                              params={"q": topic, "k": k})
        return out

    def whats_new(self, days: int = 7) -> str:
        return str(self._req("GET", "/api/digest", params={"days": days}))

    # -- reporting back ---------------------------------------------------------------------

    def flag(self, what_is_wrong: str, suggested_update: str | None = None,
             unit_id: str | None = None, source_ref: str | None = None) -> dict[str, Any]:
        out: dict[str, Any] = self._req("POST", "/api/flags", json={
            "what_is_wrong": what_is_wrong, "suggested_update": suggested_update,
            "unit_id": unit_id, "source_ref": source_ref})
        return out

    def send_trace(self, session_id: str, transcript: str | Sequence[Mapping[str, Any]], *,
                   format: str = "auto", title: str | None = None) -> dict[str, Any]:
        """Hand a finished session to the curator: Claude Code JSONL, JSONL or a list of chat
        messages ({role, content}), or plain text. What it yields waits for a reviewer."""
        out: dict[str, Any] = self._req("POST", "/api/traces", json={
            "session_id": session_id, "transcript": transcript if isinstance(transcript, str)
            else [dict(m) for m in transcript], "format": format, "title": title})
        return out

    # -- tools for function-calling agents --------------------------------------------------

    def tools(self, format: ToolFormat = "openai",
              only: Sequence[str] | None = None) -> list[dict[str, Any]]:
        """The knowledge tools as function definitions (see :func:`tool_specs`)."""
        return tool_specs(format, only)

    def call(self, name: str, arguments: Mapping[str, Any] | None = None) -> Any:
        """Run a tool the model chose. Returns JSON-serializable data (or Markdown text);
        an unknown tool or bad arguments come back as ``{"error": ...}`` for the model."""
        fn = self._dispatch.get(name)
        if fn is None:
            return {"error": f"unknown tool {name!r}"}
        try:
            return fn(**dict(arguments or {}))
        except TypeError as e:
            return {"error": f"bad arguments for {name}: {e}"}
        except DistillError as e:
            return {"error": str(e)}
