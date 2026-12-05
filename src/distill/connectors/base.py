"""The connector contract.

A connector turns one configured source into a stream of :class:`RawDocument`. Two shapes:

* **full scan** -- the connector yields every document that currently exists, and anything
  previously ingested from the source but not yielded is treated as deleted (folders,
  export archives);
* **incremental** -- the connector yields only what changed since ``cursor``, reports
  deletions explicitly, and returns the cursor to resume from next time (APIs).

Unchanged documents are skipped by content hash downstream, so a full-scan connector may
yield everything every time without causing re-extraction.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx

from ..config import SourceConfig
from ..errors import ConfigError
from ..model import RawDocument


@dataclass
class SyncResult:
    documents: Iterator[RawDocument]
    full_scan: bool
    deleted_uris: list[str] = field(default_factory=list)
    next_cursor: Callable[[], str | None] = lambda: None
    """Called after ``documents`` is exhausted, so a connector can compute it while
    streaming."""
    notes: list[str] = field(default_factory=list)
    """Things a person should know that are not failures, e.g. a sync cut short by an API's
    rate limit that the next run will finish. Filled while streaming."""


class Connector(Protocol):
    source: SourceConfig

    def sync(self, cursor: str | None) -> SyncResult: ...


def make_connector(src: SourceConfig) -> Connector:
    from .confluence import ConfluenceConnector
    from .folder import FolderConnector
    from .gdrive import GoogleDriveConnector
    from .github import GitHubConnector
    from .notion import NotionConnector
    from .slack_export import SlackExportConnector
    from .traces import AgentTracesConnector

    registry: dict[str, type] = {
        "folder": FolderConnector,
        "slack_export": SlackExportConnector,
        "github": GitHubConnector,
        "notion": NotionConnector,
        "confluence": ConfluenceConnector,
        "gdrive": GoogleDriveConnector,
        "agent_traces": AgentTracesConnector,
    }
    cls = registry.get(src.type)
    if cls is None:
        raise ConfigError(f"source {src.name!r}: unknown type {src.type!r}")
    conn: Connector = cls(src)
    return conn


def request_json(client: httpx.Client, method: str, url: str, *, retries: int = 5,
                 **kwargs: Any) -> Any:
    """One API call with the politeness SaaS APIs expect: on 429 or 503 wait as long as
    ``Retry-After`` asks (or back off) and retry. A 404 returns ``None`` -- the item went away
    or the integration cannot see it -- so a sync carries on past it."""
    delay = 1.0
    for attempt in range(retries + 1):
        r = client.request(method, url, **kwargs)
        if r.status_code in (429, 503) and attempt < retries:
            after = r.headers.get("Retry-After", "")
            time.sleep(float(after) if after.replace(".", "", 1).isdigit() else delay)
            delay = min(delay * 2, 30.0)
            continue
        if r.status_code == 404:
            return None
        r.raise_for_status()
        return r.json() if r.content else {}
    return None  # pragma: no cover -- the loop always returns
