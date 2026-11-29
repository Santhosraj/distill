"""Confluence spaces over the REST API (Cloud, or Data Center with a personal access token).

Every sync lists the page ids in the configured spaces (cheap, to notice deletions) and
fetches the bodies of pages modified since the last sync, by CQL.

Access: the source's ``acl`` is the audience of the spaces. Page read restrictions narrow it
-- the page's own and every ancestor's, since Confluence restrictions inherit downward. A
restricted group ``g`` becomes the distill group ``confluence:g`` unless ``group_map`` names
another. A page restricted to individual users only becomes ``confluence:restricted``, which
no ordinary caller holds: knowledge from it is visible to administrators until someone maps
it. When in doubt this connector errs towards hiding.

Options:
  base_url: https://acme.atlassian.net/wiki     required
  spaces: [ENG, OPS]                             required: space keys
  email_env: CONFLUENCE_EMAIL                    Cloud: account email (basic auth with token)
  token_env: CONFLUENCE_TOKEN                    Cloud API token, or a Data Center PAT
  group_map: {confluence-group: distill-group}
  honor_restrictions: true
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Iterator
from datetime import datetime, timedelta
from typing import Any

import httpx
import structlog

from ..config import SourceConfig
from ..errors import ConfigError
from ..model import RawDocument, sha256
from ..wake import acl as acl_mod
from .base import SyncResult, request_json
from .folder import _html_to_text

log = structlog.get_logger(__name__)

RESTRICTED = "confluence:restricted"
_EXPAND = ("body.storage,version,space,history,ancestors,"
           "restrictions.read.restrictions.group,restrictions.read.restrictions.user")


def _dt(v: str | None) -> datetime | None:
    return datetime.fromisoformat(v.replace("Z", "+00:00")) if v else None


def storage_to_text(html: str) -> str:
    """Confluence storage format (XHTML with ac: macros) to plain text, keeping code blocks."""
    html = re.sub(r"(?is)<ac:plain-text-body><!\[CDATA\[(.*?)\]\]></ac:plain-text-body>",
                  lambda m: "\n```\n" + m.group(1) + "\n```\n", html)
    html = re.sub(r"(?i)<h([1-6])[^>]*>", lambda m: "\n" + "#" * int(m.group(1)) + " ", html)
    html = re.sub(r"(?i)<li[^>]*>", "\n- ", html)
    html = re.sub(r"(?i)</t[dh]>", " | ", html)
    html = re.sub(r"(?i)</tr>", "\n", html)
    text = _html_to_text(html)
    return re.sub(r"\n{3,}", "\n\n", re.sub(r"[ \t]+", " ", text)).strip()


class ConfluenceConnector:
    def __init__(self, source: SourceConfig, client: httpx.Client | None = None) -> None:
        opts = source.options
        base_url = str(opts.get("base_url", "")).rstrip("/")
        spaces = opts.get("spaces")
        if not base_url or not spaces:
            raise ConfigError(f"source {source.name!r}: confluence needs options.base_url "
                              "and options.spaces")
        self.source = source
        self.base_url = base_url
        self.spaces: list[str] = [str(s) for s in spaces]
        self.group_map: dict[str, str] = dict(opts.get("group_map") or {})
        self.honor = bool(opts.get("honor_restrictions", True))
        self._restriction_cache: dict[str, list[str] | None] = {}
        if client is None:
            token = os.environ.get(str(opts.get("token_env", "CONFLUENCE_TOKEN")), "")
            email = os.environ.get(str(opts.get("email_env", "CONFLUENCE_EMAIL")), "")
            if not token:
                raise ConfigError(f"source {source.name!r}: set the Confluence API token in "
                                  f"${opts.get('token_env', 'CONFLUENCE_TOKEN')}")
            auth: httpx.Auth | None = httpx.BasicAuth(email, token) if email else None
            headers = {"Accept": "application/json"}
            if not email:
                headers["Authorization"] = f"Bearer {token}"
            client = httpx.Client(base_url=base_url, auth=auth, headers=headers, timeout=30.0)
        self.client = client

    # -- API -------------------------------------------------------------------------------

    def _search(self, cql: str, expand: str | None = None) -> Iterator[dict[str, Any]]:
        params: dict[str, Any] | None = {"cql": cql, "limit": 50 if expand else 200}
        if expand and params is not None:
            params["expand"] = expand
        url = "/rest/api/content/search"
        while url:
            data = request_json(self.client, "GET", url, params=params) or {}
            yield from data.get("results", [])
            links = data.get("_links") or {}
            nxt = links.get("next")
            if not nxt:
                return
            # `next` already carries the query; it may include the wiki context path, which
            # base_url already ends with.
            context = links.get("context") or ""
            url, params = (nxt.removeprefix(context) if context else nxt), None

    def _space_cql(self) -> str:
        keys = ", ".join(f'"{k}"' for k in self.spaces)
        return f"space in ({keys}) and type = page"

    def _groups_acl(self, restrictions: dict[str, Any] | None) -> list[str] | None:
        """A read restriction as an access list, or None if it restricts nothing."""
        r = restrictions or {}
        groups = [g.get("name", "") for g in (r.get("group") or {}).get("results", [])]
        users = (r.get("user") or {}).get("results", [])
        if groups:
            return sorted({self.group_map.get(g, f"confluence:{g}") for g in groups if g})
        if users:
            return [RESTRICTED]
        return None

    def _ancestor_acl(self, page_id: str) -> list[str] | None:
        if page_id not in self._restriction_cache:
            data = request_json(
                self.client, "GET", f"/rest/api/content/{page_id}/restriction/byOperation/read",
                params={"expand": "restrictions.group,restrictions.user"},
            ) or {}
            self._restriction_cache[page_id] = self._groups_acl(data.get("restrictions"))
        return self._restriction_cache[page_id]

    # -- mapping -------------------------------------------------------------------------------

    def _uri(self, page: dict[str, Any]) -> str:
        webui = (page.get("_links") or {}).get("webui") or f"/pages/{page['id']}"
        return self.base_url + str(webui)

    def _acl(self, page: dict[str, Any]) -> list[str]:
        if not self.honor:
            return list(self.source.acl)
        own = self._groups_acl(
            ((page.get("restrictions") or {}).get("read") or {}).get("restrictions"))
        inherited = [self._ancestor_acl(a["id"]) for a in page.get("ancestors") or []]
        return acl_mod.narrow(self.source.acl, own, *inherited)

    def _document(self, page: dict[str, Any]) -> RawDocument:
        version = page.get("version") or {}
        space = (page.get("space") or {}).get("key", "")
        body = storage_to_text(((page.get("body") or {}).get("storage") or {}).get("value", ""))
        return RawDocument(
            source=self.source.name, connector="confluence", uri=self._uri(page),
            title=f"{space}: {page.get('title', '')}" if space else page.get("title", ""),
            text=f"# {page.get('title', '')}\n\n{body}",
            author=(version.get("by") or {}).get("displayName"),
            created_at=_dt((page.get("history") or {}).get("createdDate")),
            updated_at=_dt(version.get("when")), acl=self._acl(page),
            metadata={"confluence_id": page["id"], "space": space,
                      "version": version.get("number")},
        )

    def sync(self, cursor: str | None) -> SyncResult:
        prev: dict[str, Any] = json.loads(cursor) if cursor else {}
        acl_key = sha256(json.dumps([self.source.acl, self.group_map, self.honor,
                                     sorted(self.spaces)], sort_keys=True))
        since = _dt(prev.get("since")) if prev.get("acl_key") == acl_key else None
        known: dict[str, str] = prev.get("pages", {})
        started = datetime.now().astimezone()
        listing = list(self._search(self._space_cql()))
        current = {str(p["id"]): self._uri(p) for p in listing}
        deleted = sorted(uri for pid, uri in known.items() if pid not in current)
        cql = self._space_cql()
        if since is not None:
            # CQL compares in the site's time zone at minute precision; a day of overlap is
            # cheap because unchanged pages are skipped by content hash downstream.
            cql += f' and lastmodified >= "{(since - timedelta(days=1)):%Y-%m-%d}"'

        def docs() -> Iterator[RawDocument]:
            for page in self._search(cql + " order by lastmodified asc", expand=_EXPAND):
                try:
                    yield self._document(page)
                except httpx.HTTPError as e:
                    log.warning("confluence page skipped", page=page.get("id"), error=str(e))

        def next_cursor() -> str | None:
            return json.dumps({"since": started.isoformat(), "pages": current,
                               "acl_key": acl_key})

        return SyncResult(documents=docs(), full_scan=False, deleted_uris=deleted,
                          next_cursor=next_cursor)
