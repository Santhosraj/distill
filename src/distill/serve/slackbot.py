"""The Slack bot (socket mode, so no public URL is needed).

* **Ask** -- mention the bot or DM it; it answers from the knowledge base with citations,
  and when it cannot, names people who might know. It answers with
  ``serve.default_groups`` only: everyone in a channel reads the reply, so the reply may
  only contain what everyone may read.
* **Who knows** -- "who knows about billing deploys?" lists the people behind that knowledge.
* **Digest** -- "digest" (or "digest 30") posts what was learned and changed, what waits for
  review, what is stale and whose it is.
* **Capture** -- react to a message with :brain: and the whole thread goes into the buffer
  as raw material for the next sleep. That is where tacit knowledge lives: the decision in
  reply 14 of a thread nobody will ever write up. A private channel's thread is captured
  with the access list ``slack:<channel>``.

Needs ``pip install slack-bolt``, a Slack app with Socket Mode, the bot scopes
``app_mentions:read chat:write im:history reactions:read channels:history groups:history
channels:read groups:read users:read``, and ``SLACK_BOT_TOKEN`` / ``SLACK_APP_TOKEN`` in the
environment.
"""

from __future__ import annotations

import os
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import structlog

from ..app import App, open_app
from ..errors import ConfigError
from ..model import EVERYONE, RawDocument
from ..people.digest import build_digest
from ..people.experts import find_experts
from ..wake.ingest import IngestStats, ingest_document
from .answer import Answer, answer

log = structlog.get_logger(__name__)

CAPTURE_SOURCE = "slack-captures"
CAPTURE_REACTION = "brain"
_MENTION = re.compile(r"<@[A-Z0-9]+>")


def format_answer(a: Answer) -> str:
    """Slack mrkdwn: the answer, then its sources as a compact list."""
    lines = [a.text.strip()]
    if a.citations:
        lines.append("")
        for c in a.citations:
            label = f"<{c.uri}|{c.title}>" if c.uri and c.uri.startswith("http") else c.title
            tag = {"brief": "brief", "unit": "curated", "raw": "unreviewed"}[c.kind]
            lines.append(f"[{c.n}] {label} _({tag})_")
    return "\n".join(lines)


_WHO = re.compile(r"^\s*(?:who\s+knows(?:\s+about)?|experts?(?:\s+on|\s+for)?)\s+(.+?)\??\s*$",
                  re.I)
_DIGEST = re.compile(r"^\s*digest(?:\s+(\d{1,3}))?\s*$", re.I)


def _mrkdwn(md: str) -> str:
    """Markdown headings and bold to Slack's mrkdwn."""
    md = re.sub(r"^#{1,6}\s+(.+)$", r"*\1*", md, flags=re.M)
    return re.sub(r"\*\*(.+?)\*\*", r"*\1*", md)


def _people(app: App, query: str, groups: list[str], k: int = 3) -> str:
    found = find_experts(app, query, groups, k=k)
    return ", ".join(f"{e.name} ({', '.join(sorted(e.roles))})" for e in found)


def respond(app: App, text: str, groups: list[str], reporter: str) -> str:
    """The bot's reply to a message: a digest, a list of people who know, or an answer --
    which, when the knowledge base has none, points at people who might."""
    if m := _DIGEST.match(text):
        days = int(m.group(1) or 7)
        return _mrkdwn(build_digest(app, groups, days).to_markdown(app.cfg.org))
    if m := _WHO.match(text):
        who = _people(app, m.group(1), groups, k=5)
        return (f"People who know about _{m.group(1)}_: {who}" if who else
                f"Nobody yet -- no curated knowledge on _{m.group(1)}_ has a known author.")
    a = answer(app, text, groups, reporter=reporter)
    out = format_answer(a)
    if not a.answered:
        who = _people(app, text, groups)
        if who:
            out += f"\n\nPeople who may know: {who}"
    return out


def thread_to_document(channel: str, is_private: bool, messages: list[dict[str, Any]],
                       users: dict[str, str]) -> RawDocument:
    msgs = sorted((m for m in messages if (m.get("text") or "").strip()),
                  key=lambda m: float(m["ts"]))
    if not msgs:
        raise ValueError("empty thread")

    def when(m: dict[str, Any]) -> datetime:
        return datetime.fromtimestamp(float(m["ts"]), tz=UTC)

    text = "\n".join(
        f"[{when(m):%Y-%m-%d %H:%M}] {users.get(m.get('user', ''), m.get('user', 'unknown'))}: "
        f"{m['text']}" for m in msgs
    )
    root = msgs[0]["ts"]
    return RawDocument(
        source=CAPTURE_SOURCE, connector="slack", uri=f"slack://{channel}/thread/{root}",
        title=f"#{channel}: {msgs[0]['text'][:80]}", text=text,
        author=users.get(msgs[0].get("user", "")), created_at=when(msgs[0]),
        updated_at=when(msgs[-1]), acl=[f"slack:{channel}"] if is_private else [EVERYONE],
        metadata={"channel": channel, "captured": True, "messages": len(msgs)},
    )


def build(app: App) -> Any:
    try:
        from slack_bolt import App as BoltApp
    except ImportError as e:
        raise ConfigError("the Slack bot needs slack-bolt: pip install slack-bolt") from e
    token = os.environ.get("SLACK_BOT_TOKEN")
    if not token:
        raise ConfigError("set SLACK_BOT_TOKEN (and SLACK_APP_TOKEN) in the environment")
    bolt = BoltApp(token=token)
    groups = list(app.cfg.serve.default_groups)
    user_names: dict[str, str] = {}

    def name_of(client: Any, uid: str) -> str:
        if uid and uid not in user_names:
            try:
                prof = client.users_info(user=uid)["user"]
                user_names[uid] = prof.get("real_name") or prof.get("name") or uid
            except Exception:
                user_names[uid] = uid
        return user_names.get(uid, uid)

    def reply(event: dict[str, Any], say: Any) -> None:
        question = _MENTION.sub("", event.get("text", "")).strip()
        if not question:
            return
        say(text=respond(app, question, groups, f"slack:{event.get('user', '?')}"),
            thread_ts=event.get("thread_ts") or event["ts"])

    @bolt.event("app_mention")  # type: ignore[untyped-decorator]
    def on_mention(event: dict[str, Any], say: Any) -> None:
        reply(event, say)

    @bolt.event("message")  # type: ignore[untyped-decorator]
    def on_dm(event: dict[str, Any], say: Any) -> None:
        if event.get("channel_type") == "im" and not event.get("bot_id"):
            reply(event, say)

    @bolt.event("reaction_added")  # type: ignore[untyped-decorator]
    def on_reaction(event: dict[str, Any], client: Any) -> None:
        if event.get("reaction") != CAPTURE_REACTION or event["item"].get("type") != "message":
            return
        ch, ts = event["item"]["channel"], event["item"]["ts"]
        info = client.conversations_info(channel=ch)["channel"]
        msg = client.conversations_replies(channel=ch, ts=ts, limit=200)["messages"]
        root_ts = msg[0].get("thread_ts", ts) if msg else ts
        if root_ts != ts:
            msg = client.conversations_replies(channel=ch, ts=root_ts, limit=200)["messages"]
        users = {m.get("user", ""): name_of(client, m.get("user", "")) for m in msg}
        doc = thread_to_document(info.get("name", ch), bool(info.get("is_private")), msg, users)
        st = IngestStats(source=CAPTURE_SOURCE)
        ingest_document(app, doc, st)
        client.chat_postEphemeral(
            channel=ch, user=event["user"], thread_ts=root_ts,
            text=f"Captured this thread ({len(msg)} messages) for the knowledge base. "
                 "It will be reviewed on the next sleep.")
        log.info("captured thread", channel=ch, messages=len(msg), new=st.new_or_changed)

    return bolt


def run(config_path: Path | None) -> None:
    from slack_bolt.adapter.socket_mode import SocketModeHandler

    app = open_app(config_path=config_path)
    app_token = os.environ.get("SLACK_APP_TOKEN")
    if not app_token:
        raise ConfigError("set SLACK_APP_TOKEN (an xapp- token with connections:write)")
    try:
        SocketModeHandler(build(app), app_token).start()
    finally:
        app.close()
