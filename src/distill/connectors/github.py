"""GitHub repositories over the REST API: Markdown docs on the default branch, and issues and
pull requests with their discussion.

Incremental. The cursor records, per repository, the last sync time (issues and PRs are
fetched with ``since``) and the git tree SHA plus file list of the docs (files are re-read
only when the tree changed, and files that left the tree are reported deleted).

Options:
  repos: [owner/name, ...]          required
  token_env: GITHUB_TOKEN           env var holding a token (never the token itself)
  paths: ["**/*.md", ...]           which files count as docs (default: Markdown)
  issues: true                      include issues and PRs
  api_url: https://api.github.com   for GitHub Enterprise
  max_issue_pages: 10
"""

from __future__ import annotations

import base64
import fnmatch
import json
import os
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import httpx
import structlog

from ..config import SourceConfig
from ..errors import ConfigError
from ..model import RawDocument
from .base import SyncResult

log = structlog.get_logger(__name__)


def _dt(v: str | None) -> datetime | None:
    return datetime.fromisoformat(v.replace("Z", "+00:00")) if v else None


class GitHubConnector:
    def __init__(self, source: SourceConfig, client: httpx.Client | None = None) -> None:
        opts = source.options
        repos = opts.get("repos")
        if not repos:
            raise ConfigError(f"source {source.name!r}: github needs options.repos")
        self.source = source
        self.repos: list[str] = list(repos)
        self.paths: list[str] = list(opts.get("paths") or ["*.md", "**/*.md"])
        self.include_issues = bool(opts.get("issues", True))
        self.max_pages = int(opts.get("max_issue_pages", 10))
        token = os.environ.get(str(opts.get("token_env", "GITHUB_TOKEN")), "")
        headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        self.client = client or httpx.Client(
            base_url=str(opts.get("api_url", "https://api.github.com")), headers=headers,
            timeout=30.0,
        )

    def _get(self, url: str, **params: Any) -> Any:
        r = self.client.get(url, params=params or None)
        if r.status_code == 404:
            return None
        r.raise_for_status()
        return r.json()

    def _wanted(self, path: str) -> bool:
        return any(fnmatch.fnmatch(path, p) for p in self.paths)

    def _files(self, repo: str, state: dict[str, Any]) -> Iterator[RawDocument]:
        meta = self._get(f"/repos/{repo}")
        if meta is None:
            log.warning("repository not found or not accessible", repo=repo)
            return
        branch = meta["default_branch"]
        state["branch"] = branch
        tree = self._get(f"/repos/{repo}/git/trees/{branch}", recursive="1")
        if tree is None:
            return
        if tree["sha"] == state.get("tree_sha"):
            state["unchanged"] = True
            return
        files = [t for t in tree["tree"] if t["type"] == "blob" and self._wanted(t["path"])]
        state["tree_sha"] = tree["sha"]
        state["files"] = [f["path"] for f in files]
        for f in files:
            blob = self._get(f"/repos/{repo}/git/blobs/{f['sha']}")
            if blob is None:
                continue
            text = base64.b64decode(blob["content"]).decode("utf-8", errors="replace")
            yield RawDocument(
                source=self.source.name, connector="github",
                uri=f"https://github.com/{repo}/blob/{branch}/{f['path']}",
                title=f"{repo}: {f['path']}", text=text,
                updated_at=_dt(meta.get("pushed_at")),
                acl=list(self.source.acl), metadata={"repo": repo, "path": f["path"]},
            )

    def _issues(self, repo: str, since: str | None) -> Iterator[RawDocument]:
        for page in range(1, self.max_pages + 1):
            params: dict[str, Any] = {"state": "all", "per_page": 50, "page": page,
                                      "sort": "updated", "direction": "asc"}
            if since:
                params["since"] = since
            items = self._get(f"/repos/{repo}/issues", **params) or []
            for it in items:
                is_pr = "pull_request" in it
                opened = f"{it['user']['login']} opened ({it['created_at'][:10]})"
                lines = [f"{opened}: {it.get('body') or ''}"]
                if it.get("comments"):
                    for c in self._get(f"/repos/{repo}/issues/{it['number']}/comments",
                                       per_page=100) or []:
                        lines.append(f"{c['user']['login']} ({c['created_at'][:10]}): {c['body']}")
                state = it["state"] + (" (merged)" if is_pr and it.get("pull_request", {})
                                       .get("merged_at") else "")
                kind = "PR" if is_pr else "Issue"
                yield RawDocument(
                    source=self.source.name, connector="github",
                    uri=it["html_url"],
                    title=f"{repo} {kind} #{it['number']}: {it['title']}",
                    text=f"{kind} #{it['number']} [{state}] {it['title']}\n\n" + "\n\n".join(lines),
                    author=it["user"]["login"],
                    created_at=_dt(it["created_at"]), updated_at=_dt(it["updated_at"]),
                    acl=list(self.source.acl),
                    metadata={"repo": repo, "number": it["number"], "kind": kind.lower(),
                              "labels": [lb["name"] for lb in it.get("labels", [])]},
                )
            if len(items) < 50:
                break

    def sync(self, cursor: str | None) -> SyncResult:
        prev: dict[str, Any] = json.loads(cursor) if cursor else {}
        new: dict[str, Any] = {}
        deleted: list[str] = []
        started = datetime.now(UTC).isoformat()

        def docs() -> Iterator[RawDocument]:
            for repo in self.repos:
                p = prev.get(repo, {})
                state: dict[str, Any] = {"tree_sha": p.get("tree_sha"), "files": p.get("files", []),
                                         "branch": p.get("branch")}
                yield from self._files(repo, state)
                if not state.pop("unchanged", False):
                    gone = set(p.get("files", [])) - set(state["files"])
                    branch = state.get("branch") or p.get("branch") or "main"
                    deleted.extend(
                        f"https://github.com/{repo}/blob/{branch}/{g}" for g in sorted(gone)
                    )
                if self.include_issues:
                    yield from self._issues(repo, p.get("since"))
                new[repo] = {**state, "since": started}

        def next_cursor() -> str | None:
            return json.dumps(new)

        return SyncResult(documents=docs(), full_scan=False, deleted_uris=deleted,
                          next_cursor=next_cursor)
