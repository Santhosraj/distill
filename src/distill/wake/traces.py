"""Agent traces: what agents actually did, as material for the curator.

LangChain's curator reads agents' *traces*, and Anthropic's memory hierarchy starts from
*transcripts*. Flags say what an agent noticed was wrong; a transcript also shows what it
struggled with without noticing, and -- most valuable -- where a person corrected it ("no,
billing deploys need two approvals now").

A transcript is condensed to the part a curator needs: what the person said, what the agent
said and did, and which actions failed. Tool output that succeeded is dropped (it is the
task's data, not organizational knowledge), and so is the agent's private reasoning.

Traces are handled more carefully than documents:

* the raw transcript is never served to anyone (raw-buffer search skips it), only what the
  curator extracts from it;
* every change extracted from a trace waits for a person (``review.traces_need_review``),
  because an agent's session is not an authoritative source until someone says so;
* the condensed text is secret-scrubbed at ingest like every other document.
"""

from __future__ import annotations

import contextlib
import json
import re
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime
from typing import Any

from ..model import RawDocument

TRACE_CONNECTOR = "agent_traces"
TRACE_SOURCE = "agent-traces"

_NOISE = re.compile(
    r"<(system-reminder|command-name|command-message|command-args|local-command-stdout|"
    r"local-command-stderr|local-command-caveat|ide_selection|ide_opened_file|"
    r"user-prompt-submit-hook)\b[^>]*>.*?</\1>", re.S)
_WS = re.compile(r"[ \t]+")
_BLANKS = re.compile(r"\n{3,}")

USER, AGENT = "USER", "AGENT"


def _clean(text: str) -> str:
    text = _NOISE.sub("", text)
    return _BLANKS.sub("\n\n", _WS.sub(" ", text)).strip()


def _short(v: Any, n: int) -> str:
    s = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False, default=str)
    s = " ".join(s.split())
    return s if len(s) <= n else s[: n - 1] + "…"


def _blocks(content: Any) -> list[dict[str, Any]]:
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    if isinstance(content, list):
        return [b if isinstance(b, dict) else {"type": "text", "text": str(b)} for b in content]
    return []


def _result_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    return " ".join(b.get("text", "") for b in _blocks(content) if b.get("type") == "text")


def condense_messages(messages: Iterable[Mapping[str, Any]]) -> list[str]:
    """Turns from chat-style messages (``{"role": ..., "content": str | blocks}``), the
    shape most agent platforms log. Tool calls and failed tool results are kept briefly."""
    turns: list[str] = []
    tool_names: dict[str, str] = {}
    for m in messages:
        role = str(m.get("role", ""))
        if m.get("isMeta"):
            continue
        for b in _blocks(m.get("content")):
            kind = b.get("type")
            if kind == "text":
                text = _clean(str(b.get("text", "")))
                if text:
                    turns.append(f"{USER if role == 'user' else AGENT}: {text}")
            elif kind == "tool_use":
                name = str(b.get("name", "tool"))
                tool_names[str(b.get("id", ""))] = name
                turns.append(f"{AGENT} used {name}: {_short(b.get('input', {}), 200)}")
            elif kind == "tool_result" and b.get("is_error"):
                name = tool_names.get(str(b.get("tool_use_id", "")), "tool")
                turns.append(f"TOOL ERROR ({name}): {_short(_result_text(b.get('content')), 400)}")
        if role == "tool" and m.get("is_error"):     # OpenAI-style tool messages
            turns.append(f"TOOL ERROR: {_short(m.get('content', ''), 400)}")
    return turns


def condense_claude_code(lines: Iterable[str]) -> tuple[list[str], datetime | None]:
    """Turns from a Claude Code session transcript (JSONL, one event per line)."""
    messages: list[dict[str, Any]] = []
    started: datetime | None = None
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(ev, dict) or ev.get("type") not in ("user", "assistant"):
            continue
        if ev.get("isSidechain") or ev.get("isMeta"):
            continue
        msg = ev.get("message") or {}
        if not isinstance(msg, dict):
            continue
        if started is None and isinstance(ev.get("timestamp"), str):
            with contextlib.suppress(ValueError):
                started = datetime.fromisoformat(ev["timestamp"].replace("Z", "+00:00"))
        messages.append({"role": msg.get("role", ev["type"]), "content": msg.get("content")})
    return condense_messages(messages), started


def _leading_events(transcript: str, n: int = 20) -> list[Any]:
    """The first ``n`` lines that parse as JSON (an unparsable line ends the look)."""
    events: list[Any] = []
    for line in transcript.splitlines():
        if not line.strip():
            continue
        try:
            events.append(json.loads(line))
        except json.JSONDecodeError:
            break
        if len(events) >= n:
            break
    return events


def _is_claude_code(ev: Any) -> bool:
    # Claude Code opens a session with bookkeeping events (ai-title, session-owner, mode,
    # summary ...) before the first message; all of them carry the session id.
    return isinstance(ev, dict) and ("sessionId" in ev or "message" in ev or ev.get("type") in
                                     ("user", "assistant", "summary", "system"))


def parse_transcript(transcript: str | Sequence[Mapping[str, Any]], fmt: str = "auto"
                     ) -> tuple[list[str], datetime | None]:
    """Condense a transcript in any supported shape: Claude Code JSONL, a list of chat
    messages (or JSONL of them), or plain text (kept as is)."""
    if not isinstance(transcript, str):
        return condense_messages(transcript), None
    if fmt == "claude_code":
        return condense_claude_code(transcript.splitlines())
    if fmt == "auto":
        events = _leading_events(transcript)
        if any(_is_claude_code(ev) for ev in events):
            return condense_claude_code(transcript.splitlines())
        ev = events[0] if events else None
        if isinstance(ev, dict) and "role" in ev:
            msgs = [json.loads(ln) for ln in transcript.splitlines() if ln.strip()]
            return condense_messages(m for m in msgs if isinstance(m, dict)), None
    if fmt == "messages":
        data = json.loads(transcript)
        return condense_messages(m for m in data if isinstance(m, dict)), None
    return [_clean(transcript)], None


def trace_document(*, agent: str, session_id: str, transcript: str | Sequence[Mapping[str, Any]],
                   acl: Sequence[str], fmt: str = "auto", title: str | None = None,
                   max_chars: int = 60_000, source: str = TRACE_SOURCE) -> RawDocument | None:
    """A condensed transcript as a document for the buffer (None when nothing is left)."""
    turns, started = parse_transcript(transcript, fmt)
    if not any(t.startswith(f"{USER}:") for t in turns):
        return None     # no person in it: nothing anyone corrected or confirmed
    text = "\n".join(turns)
    if len(text) > max_chars:
        text = text[:max_chars] + "\n[transcript truncated]"
    first = next(t for t in turns if t.startswith(f"{USER}:"))[len(USER) + 2:]
    return RawDocument(
        source=source, connector=TRACE_CONNECTOR,
        uri=f"trace:{agent}/{session_id}",
        title=title or f"{agent} session: {_short(first, 70)}",
        text=text, author=agent, created_at=started, updated_at=started,
        acl=list(acl), metadata={"kind": "trace", "agent": agent, "session": session_id},
    )


def speaker_of(quote: str, text: str) -> str | None:
    """Who said the quoted words in a condensed transcript: USER, AGENT, or None."""
    q = " ".join(quote.lower().split())[:120]
    if len(q) < 8:
        return None
    for line in text.splitlines():
        if q[:60] in " ".join(line.lower().split()):
            if line.startswith(f"{USER}:"):
                return USER
            if line.startswith((f"{AGENT}:", f"{AGENT} used", "TOOL ERROR")):
                return AGENT
    return None
