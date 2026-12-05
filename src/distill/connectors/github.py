"""GitHub repositories over the REST API: Markdown docs on the default branch, and issues and
pull requests with their discussion.

Incremental. The cursor records, per repository, the tree SHA and each doc file's blob SHA, so a
push re-reads only the files whose content changed (files that left the tree are reported
deleted), and the time of the last issue sync (issues and PRs are fetched with ``since``).

Each doc carries the date and author of the last commit that touched it, not the time of the
latest push: the curator weighs sources by date, and reviewers see it as "who wrote it, when".

When GitHub's rate limit runs out mid-sync (60 requests an hour without a token, 5,000 with
one), what was read so far is kept and the rest is picked up on the next run.

Options:
  repos: [owner/name, ...]          required
  token_env: GITHUB_TOKEN           env var holding a token (never the token itself)
  paths: ["**/*.md", ...]           which files count as docs (default: Markdown)
  issues: true                      include issues and PRs
  history: true                     date and author each doc from its last commit
                                    (one extra request per changed file)
  api_url: https://api.github.com   for GitHub Enterprise
  max_issue_pages: 10
"""

from __future__ import annotations

import base64
import fnmatch
import json
import os
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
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


class RateLimited(Exception):
    """GitHub refused a request because the hourly allowance is used up."""

    def __init__(self, reset: datetime | None) -> None:
        super().__init__("GitHub rate limit reached")
        self.reset = reset
        self.files_left = 0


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
        self.history = bool(opts.get("history", True))
        self.max_pages = int(opts.get("max_issue_pages", 10))
        token = os.environ.get(str(opts.get("token_env", "GITHUB_TOKEN")), "")
        self.has_token = bool(token)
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
        if r.status_code in (403, 429) and (
                r.headers.get("x-ratelimit-remaining") == "0" or "rate limit" in r.text.lower()):
            reset = r.headers.get("x-ratelimit-reset", "")
            raise RateLimited(datetime.fromtimestamp(int(reset), UTC) if reset.isdigit() else None)
        r.raise_for_status()
        return r.json()

    def _wanted(self, path: str) -> bool:
        return any(fnmatch.fnmatch(path, p) for p in self.paths)

    def _last_commit(self, repo: str, branch: str, path: str
                     ) -> tuple[datetime | None, str | None]:
        """When the file last changed on the branch, and who changed it."""
        commits = self._get(f"/repos/{repo}/commits", sha=branch, path=path, per_page=1)
        if not commits:
            return None, None
        c = commits[0]
        login = (c.get("author") or {}).get("login")
        return _dt(c["commit"]["author"]["date"]), login or c["commit"]["author"].get("name")

    def _files(self, repo: str, prev: dict[str, Any], state: dict[str, Any],
               deleted: list[str]) -> Iterator[RawDocument]:
        """Yield the doc files whose content changed since ``prev``. ``state`` is updated as
        each file is consumed, so a sync cut short by the rate limit resumes where it stopped:
        the tree SHA is recorded only once every changed file has been read."""
        meta = self._get(f"/repos/{repo}")
        if meta is None:
            log.warning("repository not found or not accessible", repo=repo)
            return
        branch = meta["default_branch"]
        tree = self._get(f"/repos/{repo}/git/trees/{branch}", recursive="1")
        if tree is None:
            return
        state["branch"] = branch
        if tree["sha"] == prev.get("tree_sha"):
            return
        if tree.get("truncated"):
            log.warning("repository tree too large for one listing; some files are skipped",
                        repo=repo)
        wanted = {t["path"]: t["sha"] for t in tree["tree"]
                  if t["type"] == "blob" and self._wanted(t["path"])}
        # Cursors written before blob SHAs were kept have only a file list.
        old: dict[str, str] = prev.get("blobs") or {f: "" for f in prev.get("files", [])}
        old_branch = prev.get("branch") or branch
        deleted.extend(f"https://github.com/{repo}/blob/{old_branch}/{f}"
                       for f in sorted(set(old) - set(wanted)))
        state.pop("files", None)
        state["blobs"] = {f: sha for f, sha in old.items() if f in wanted}
        todo = [f for f, sha in wanted.items() if old.get(f) != sha]
        for i, path in enumerate(todo):
            try:
                blob = self._get(f"/repos/{repo}/git/blobs/{wanted[path]}")
                when, who = (self._last_commit(repo, branch, path) if self.history
                             else (None, None))
            except RateLimited as e:
                e.files_left = len(todo) - i
                raise
            if blob is not None:
                text = base64.b64decode(blob["content"]).decode("utf-8", errors="replace")
                yield RawDocument(
                    source=self.source.name, connector="github",
                    uri=f"https://github.com/{repo}/blob/{branch}/{path}",
                    title=f"{repo}: {path}", text=text, author=who,
                    updated_at=when or _dt(meta.get("pushed_at")),
                    acl=list(self.source.acl), metadata={"repo": repo, "path": path},
                )
            state["blobs"][path] = wanted[path]
        state["tree_sha"] = tree["sha"]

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
        notes: list[str] = []
        # A margin for clock skew: issues seen twice are skipped downstream by content hash.
        started = (datetime.now(UTC) - timedelta(minutes=10)).isoformat()

        def docs() -> Iterator[RawDocument]:
            limited = False
            for repo in self.repos:
                p = prev.get(repo, {})
                state = new[repo] = dict(p)
                if limited:
                    continue
                try:
                    yield from self._files(repo, p, state, deleted)
                    if self.include_issues:
                        yield from self._issues(repo, p.get("since"))
                        state["since"] = started
                except RateLimited as e:
                    limited = True
                    when = f" after {e.reset:%H:%M} UTC" if e.reset else ""
                    left = f"{e.files_left} files" if e.files_left else "the rest"
                    hint = ("" if self.has_token else
                            " A token (options.token_env) raises the limit to 5,000 an hour.")
                    notes.append(f"GitHub rate limit reached at {repo}; {left} will be read "
                                 f"on a later run{when}.{hint}")
                    log.warning("github rate limit", repo=repo, reset=str(e.reset))

        def next_cursor() -> str | None:
            return json.dumps(new)

        return SyncResult(documents=docs(), full_scan=False, deleted_uris=deleted,
                          next_cursor=next_cursor, notes=notes)
