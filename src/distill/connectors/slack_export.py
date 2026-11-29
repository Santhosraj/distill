"""A Slack workspace export (the ``.zip`` from *Settings → Import/Export*, or its folder).

Each thread becomes one document (the root message and its replies, in order), and the
unthreaded messages of each channel-day become one more. That is the unit a reader needs: a
decision made in reply 14 means nothing without the question in the root.

Access: public channels get the source's ``acl``. Private channels (``groups.json``) get
``options.channel_acls[<name>]`` if configured, else a group named ``slack:<name>`` -- so a
private channel's content is invisible until someone deliberately maps it to real groups.
Direct messages are skipped unless ``options.include_dms`` is true, and then get
``slack:dm``.
"""

from __future__ import annotations

import json
import re
import zipfile
from collections import defaultdict
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any

from ..config import SourceConfig
from ..errors import ConfigError
from ..model import RawDocument
from .base import SyncResult

_MENTION = re.compile(r"<@([A-Z0-9]+)(?:\|[^>]+)?>")
_CHANNEL = re.compile(r"<#[A-Z0-9]+\|([^>]+)>")
_LINK = re.compile(r"<(https?://[^|>]+)(?:\|([^>]+))?>")
_SKIP_SUBTYPES = {"channel_join", "channel_leave", "bot_add", "channel_purpose",
                  "channel_topic", "channel_name", "pinned_item"}


class _Reader:
    """Read files from either an export folder or the zip, by POSIX-style relative path."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.zip = zipfile.ZipFile(path) if path.suffix.lower() == ".zip" else None

    def names(self) -> list[str]:
        if self.zip is not None:
            return [n for n in self.zip.namelist() if not n.endswith("/")]
        return [p.relative_to(self.path).as_posix() for p in self.path.rglob("*") if p.is_file()]

    def json(self, name: str) -> Any:
        if self.zip is not None:
            try:
                data = self.zip.read(name)
            except KeyError:
                return None
            return json.loads(data.decode("utf-8"))
        p = self.path / name
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def _ts(ts: str) -> datetime:
    return datetime.fromtimestamp(float(ts), tz=UTC)


class SlackExportConnector:
    def __init__(self, source: SourceConfig) -> None:
        if source.path is None:
            raise ConfigError(f"source {source.name!r}: a slack_export source needs a path")
        self.source = source

    def _users(self, r: _Reader) -> dict[str, str]:
        out: dict[str, str] = {}
        for u in r.json("users.json") or []:
            prof = u.get("profile") or {}
            out[u["id"]] = (prof.get("real_name") or u.get("real_name") or prof.get("display_name")
                            or u.get("name") or u["id"])
        return out

    def _render(self, text: str, users: dict[str, str]) -> str:
        text = _MENTION.sub(lambda m: "@" + users.get(m.group(1), m.group(1)), text)
        text = _CHANNEL.sub(lambda m: "#" + m.group(1), text)
        text = _LINK.sub(
            lambda m: (m.group(2) and f"{m.group(2)} ({m.group(1)})") or m.group(1), text)
        return text.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")

    def _channels(self, r: _Reader) -> list[tuple[str, list[str], str]]:
        """(folder name, acl, kind) for every channel to read."""
        opts = self.source.options
        only = set(opts.get("channels") or [])
        acls: dict[str, list[str]] = opts.get("channel_acls") or {}
        out: list[tuple[str, list[str], str]] = []
        for c in r.json("channels.json") or []:
            out.append((c["name"], acls.get(c["name"], list(self.source.acl)), "public"))
        for c in r.json("groups.json") or []:
            out.append((c["name"], acls.get(c["name"], [f"slack:{c['name']}"]), "private"))
        if opts.get("include_dms"):
            for c in r.json("dms.json") or []:
                out.append((c["id"], ["slack:dm"], "dm"))
        return [c for c in out if not only or c[0] in only]

    def _messages(self, r: _Reader, names: list[str], channel: str) -> list[dict[str, Any]]:
        msgs: list[dict[str, Any]] = []
        for n in sorted(names):
            p = PurePosixPath(n)
            if len(p.parts) >= 2 and p.parts[-2] == channel and p.suffix == ".json":
                for m in r.json(n) or []:
                    if m.get("type") == "message" and m.get("subtype") not in _SKIP_SUBTYPES \
                            and (m.get("text") or "").strip():
                        msgs.append(m)
        return sorted(msgs, key=lambda m: float(m["ts"]))

    def sync(self, cursor: str | None) -> SyncResult:
        path = self.source.path
        if path is None or not path.exists():
            raise ConfigError(f"source {self.source.name!r}: {path} does not exist")

        def docs() -> Iterator[RawDocument]:
            r = _Reader(path)
            users = self._users(r)
            names = r.names()
            for channel, acl, kind in self._channels(r):
                msgs = self._messages(r, names, channel)
                threads: dict[str, list[dict[str, Any]]] = defaultdict(list)
                loose: dict[str, list[dict[str, Any]]] = defaultdict(list)
                for m in msgs:
                    root = m.get("thread_ts")
                    if root and (root != m["ts"] or m.get("reply_count")):
                        threads[root].append(m)
                    else:
                        loose[_ts(m["ts"]).date().isoformat()].append(m)

                def line(m: dict[str, Any]) -> str:
                    who = users.get(m.get("user", ""), m.get("username") or "unknown")
                    when = _ts(m["ts"]).strftime("%Y-%m-%d %H:%M")
                    return f"[{when}] {who}: {self._render(m['text'], users)}"

                for root_ts, ms in threads.items():
                    ms.sort(key=lambda m: float(m["ts"]))
                    first = self._render(ms[0]["text"], users)
                    yield RawDocument(
                        source=self.source.name, connector="slack",
                        uri=f"slack://{channel}/thread/{root_ts}",
                        title=f"#{channel}: {first[:80]}",
                        text="\n".join(line(m) for m in ms),
                        author=users.get(ms[0].get("user", "")),
                        created_at=_ts(ms[0]["ts"]), updated_at=_ts(ms[-1]["ts"]),
                        acl=acl, metadata={"channel": channel, "channel_kind": kind,
                                           "messages": len(ms)},
                    )
                for day, ms in loose.items():
                    yield RawDocument(
                        source=self.source.name, connector="slack",
                        uri=f"slack://{channel}/day/{day}",
                        title=f"#{channel} on {day}",
                        text="\n".join(line(m) for m in ms),
                        created_at=_ts(ms[0]["ts"]), updated_at=_ts(ms[-1]["ts"]),
                        acl=acl, metadata={"channel": channel, "channel_kind": kind,
                                           "messages": len(ms)},
                    )

        return SyncResult(documents=docs(), full_scan=True)
