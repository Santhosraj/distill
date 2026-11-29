"""Agent transcripts from a folder, for platforms that log sessions to disk.

Claude Code, for one, keeps every session as JSONL under ``~/.claude/projects/<project>/``.
Point a source of type ``agent_traces`` at such a folder:

    - name: coding-sessions
      type: agent_traces
      path: ~/.claude/projects/D--work-billing
      acl: [engineering]
      options: {agent: claude-code, settle_minutes: 30, max_age_days: 14}

Only sessions idle for ``settle_minutes`` are read (a live session is still changing), and
only those modified in the last ``max_age_days``. Sessions that age out are *not* treated as
deleted: what was learned from them stays. Platforms that do not write files send
transcripts to ``POST /api/traces`` instead (the Claude Code plugin does that on its own).
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from pathlib import Path

from ..config import SourceConfig
from ..errors import ConfigError
from ..model import RawDocument
from ..wake.traces import trace_document
from .base import SyncResult


class AgentTracesConnector:
    def __init__(self, source: SourceConfig) -> None:
        if source.path is None:
            raise ConfigError(f"source {source.name!r}: agent_traces needs a path")
        self.source = source
        self.root = source.path.expanduser()
        o = source.options
        self.agent = str(o.get("agent", source.name))
        self.settle_s = float(o.get("settle_minutes", 30)) * 60
        self.max_age_s = float(o.get("max_age_days", 30)) * 86400
        self.max_chars = int(o.get("max_chars", 60_000))
        self.fmt = str(o.get("format", "auto"))

    def _files(self) -> Iterator[Path]:
        patterns = self.source.include or ["**/*.jsonl", "**/*.json", "**/*.txt"]
        seen: set[Path] = set()
        now = time.time()
        for pat in patterns:
            for p in sorted(self.root.glob(pat)):
                if p in seen or not p.is_file():
                    continue
                seen.add(p)
                age = now - p.stat().st_mtime
                if self.settle_s <= age <= self.max_age_s:
                    yield p

    def sync(self, cursor: str | None) -> SyncResult:
        if not self.root.is_dir():
            raise ConfigError(f"source {self.source.name!r}: {self.root} is not a directory")

        def docs() -> Iterator[RawDocument]:
            for p in self._files():
                doc = trace_document(
                    agent=self.agent, session_id=p.stem,
                    transcript=p.read_text(encoding="utf-8", errors="replace"),
                    acl=self.source.acl, fmt=self.fmt, max_chars=self.max_chars,
                    source=self.source.name)
                if doc is not None:
                    yield doc

        # Not a full scan: a session that ages out of the window is not a deletion.
        return SyncResult(documents=docs(), full_scan=False)
