"""Notion pages over the public API, through an internal integration.

The integration sees exactly the pages shared with it, so sharing *is* the scope. Every sync
lists those pages (metadata only, cheap), re-reads the blocks of pages edited since the last
sync, and reports pages that are no longer listed -- deleted, archived or unshared -- as
deleted.

Database rows are pages too: their properties are rendered as ``Name: value`` lines above the
row's own content.

The API does not expose who may read a page, so access comes from config: the source's
``acl``, optionally narrowed per subtree with ``page_acls`` (a page or database id, with or
without dashes, mapped to groups; it applies to that page and everything under it).

Options:
  token_env: NOTION_TOKEN        env var holding the integration secret
  page_acls: {<page id>: [groups]}
  max_depth: 3                   how deep to follow nested blocks (toggles, columns, lists)
  api_url: https://api.notion.com
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from datetime import datetime
from typing import Any

import httpx
import structlog

from ..config import SourceConfig
from ..errors import ConfigError
from ..model import RawDocument, sha256
from ..wake import acl as acl_mod
from .base import SyncResult, request_json

log = structlog.get_logger(__name__)

NOTION_VERSION = "2022-06-28"


def _id(v: str) -> str:
    return v.replace("-", "").lower()


def _dt(v: str | None) -> datetime | None:
    return datetime.fromisoformat(v.replace("Z", "+00:00")) if v else None


def _rich(items: list[dict[str, Any]] | None) -> str:
    return "".join(t.get("plain_text", "") for t in items or [])


def _property_text(prop: dict[str, Any]) -> str:
    t = prop.get("type", "")
    v = prop.get(t)
    if v is None:
        return ""
    if t in ("title", "rich_text"):
        return _rich(v)
    if t in ("select", "status"):
        return str(v.get("name", ""))
    if t == "multi_select":
        return ", ".join(o.get("name", "") for o in v)
    if t == "date":
        return " to ".join(x for x in (v.get("start"), v.get("end")) if x)
    if t == "people":
        return ", ".join(p.get("name") or p.get("id", "") for p in v)
    if t in ("number", "checkbox", "url", "email", "phone_number"):
        return str(v)
    return ""


def page_title(page: dict[str, Any]) -> str:
    for prop in (page.get("properties") or {}).values():
        if prop.get("type") == "title":
            return _rich(prop.get("title")) or "Untitled"
    return "Untitled"


def block_text(block: dict[str, Any]) -> str:
    """One block as a line of Markdown-ish text ("" for blocks that carry no text)."""
    t = block.get("type", "")
    body = block.get(t) or {}
    text = _rich(body.get("rich_text"))
    if t.startswith("heading_"):
        return "#" * int(t[-1]) + " " + text
    if t in ("bulleted_list_item", "toggle"):
        return "- " + text
    if t == "numbered_list_item":
        return "1. " + text
    if t == "to_do":
        return ("- [x] " if body.get("checked") else "- [ ] ") + text
    if t == "quote":
        return "> " + text
    if t == "callout":
        return "Note: " + text
    if t == "code":
        return f"```{body.get('language', '')}\n{text}\n```"
    if t == "table_row":
        return " | ".join(_rich(cell) for cell in body.get("cells", []))
    if t == "child_page":
        return f"(subpage: {body.get('title', '')})"
    return text


class NotionConnector:
    def __init__(self, source: SourceConfig, client: httpx.Client | None = None) -> None:
        opts = source.options
        self.source = source
        self.max_depth = int(opts.get("max_depth", 3))
        self.page_acls: dict[str, list[str]] = {
            _id(k): list(v) for k, v in (opts.get("page_acls") or {}).items()
        }
        token = os.environ.get(str(opts.get("token_env", "NOTION_TOKEN")), "")
        if client is None and not token:
            raise ConfigError(f"source {source.name!r}: set the Notion integration secret in "
                              f"${opts.get('token_env', 'NOTION_TOKEN')}")
        self.client = client or httpx.Client(
            base_url=str(opts.get("api_url", "https://api.notion.com")), timeout=30.0,
            headers={"Authorization": f"Bearer {token}"},
        )
        self.client.headers["Notion-Version"] = NOTION_VERSION

    # -- API ---------------------------------------------------------------------------------

    def _pages(self) -> list[dict[str, Any]]:
        pages: list[dict[str, Any]] = []
        cursor: str | None = None
        while True:
            body: dict[str, Any] = {"filter": {"property": "object", "value": "page"},
                                    "page_size": 100}
            if cursor:
                body["start_cursor"] = cursor
            data = request_json(self.client, "POST", "/v1/search", json=body) or {}
            pages += [p for p in data.get("results", [])
                      if not p.get("archived") and not p.get("in_trash")]
            cursor = data.get("next_cursor")
            if not data.get("has_more") or not cursor:
                return pages

    def _blocks(self, block_id: str, depth: int = 0) -> list[str]:
        lines: list[str] = []
        cursor: str | None = None
        while True:
            params: dict[str, Any] = {"page_size": 100}
            if cursor:
                params["start_cursor"] = cursor
            data = request_json(self.client, "GET", f"/v1/blocks/{block_id}/children",
                                params=params) or {}
            for b in data.get("results", []):
                line = block_text(b)
                if line:
                    lines.append("  " * depth + line)
                if (b.get("has_children") and b.get("type") != "child_page"
                        and depth < self.max_depth):
                    lines += self._blocks(b["id"], depth + 1)
            cursor = data.get("next_cursor")
            if not data.get("has_more") or not cursor:
                return lines

    # -- mapping -------------------------------------------------------------------------------

    def _acl(self, page: dict[str, Any], by_id: dict[str, dict[str, Any]]) -> list[str]:
        """The nearest ``page_acls`` entry on the way up from the page to the workspace."""
        node: dict[str, Any] | None = page
        seen: set[str] = set()
        while node is not None:
            nid = _id(node["id"])
            if nid in self.page_acls:
                return acl_mod.narrow(self.source.acl, self.page_acls[nid])
            if nid in seen:
                break
            seen.add(nid)
            parent = node.get("parent") or {}
            pid = parent.get("page_id") or parent.get("database_id") or parent.get("block_id")
            if not pid:
                break
            if _id(pid) in self.page_acls:
                return acl_mod.narrow(self.source.acl, self.page_acls[_id(pid)])
            node = by_id.get(_id(pid))
        return list(self.source.acl)

    def _document(self, page: dict[str, Any], by_id: dict[str, dict[str, Any]]) -> RawDocument:
        title = page_title(page)
        props = [f"{name}: {_property_text(p)}"
                 for name, p in (page.get("properties") or {}).items()
                 if p.get("type") != "title" and _property_text(p)]
        body = self._blocks(page["id"])
        text = "\n".join([f"# {title}", *props, "", *body]).strip()
        return RawDocument(
            source=self.source.name, connector="notion", uri=page["url"], title=title, text=text,
            author=(page.get("created_by") or {}).get("id"),
            created_at=_dt(page.get("created_time")), updated_at=_dt(page.get("last_edited_time")),
            acl=self._acl(page, by_id), metadata={"notion_id": page["id"]},
        )

    def sync(self, cursor: str | None) -> SyncResult:
        prev: dict[str, Any] = json.loads(cursor) if cursor else {}
        # Access config changed since the last sync: every page's access list may have, so
        # re-read them all rather than only the edited ones.
        acl_key = sha256(json.dumps([self.source.acl, self.page_acls], sort_keys=True))
        since = _dt(prev.get("since")) if prev.get("acl_key") == acl_key else None
        known: dict[str, str] = prev.get("pages", {})
        pages = self._pages()
        by_id = {_id(p["id"]): p for p in pages}
        current = {_id(p["id"]): p["url"] for p in pages}
        deleted = sorted(url for pid, url in known.items() if pid not in current)
        edits = [d for p in pages if (d := _dt(p.get("last_edited_time"))) is not None]
        newest = max(edits, default=since)

        def docs() -> Iterator[RawDocument]:
            for p in pages:
                edited = _dt(p.get("last_edited_time"))
                if since is not None and edited is not None and edited <= since:
                    continue
                try:
                    yield self._document(p, by_id)
                except httpx.HTTPError as e:
                    log.warning("notion page skipped", page=p.get("url"), error=str(e))

        def next_cursor() -> str | None:
            return json.dumps({"since": newest.isoformat() if newest else None,
                               "pages": current, "acl_key": acl_key})

        return SyncResult(documents=docs(), full_scan=False, deleted_uris=deleted,
                          next_cursor=next_cursor)
