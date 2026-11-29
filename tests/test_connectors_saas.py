"""Notion, Confluence and Google Drive connectors against mocked APIs."""

from __future__ import annotations

import json
from typing import Any

import httpx

from distill.config import SourceConfig
from distill.connectors.confluence import RESTRICTED, ConfluenceConnector, storage_to_text
from distill.connectors.gdrive import GoogleDriveConnector, uri_for
from distill.connectors.notion import NotionConnector, block_text


def _rt(text: str) -> list[dict[str, str]]:
    return [{"plain_text": text}]


# -- Notion ------------------------------------------------------------------------------------

def _notion_page(pid: str, title: str, edited: str, parent: dict[str, str]) -> dict[str, Any]:
    return {"object": "page", "id": pid, "url": f"https://notion.so/{pid}",
            "last_edited_time": edited, "created_time": "2026-01-01T00:00:00.000Z",
            "created_by": {"id": "u1"}, "parent": parent,
            "properties": {"Name": {"type": "title", "title": _rt(title)},
                           "Owner": {"type": "select", "select": {"name": "Platform"}}}}


def _notion(pages: list[dict[str, Any]]) -> tuple[httpx.Client, list[str]]:
    fetched: list[str] = []
    blocks = {
        "root-1": [{"id": "b1", "type": "heading_2", "heading_2": {"rich_text": _rt("Deploys")},
                    "has_children": False},
                   {"id": "b2", "type": "toggle", "toggle": {"rich_text": _rt("Steps")},
                    "has_children": True}],
        "b2": [{"id": "b3", "type": "numbered_list_item",
                "numbered_list_item": {"rich_text": _rt("Run make deploy")},
                "has_children": False}],
        "secret-2": [{"id": "b4", "type": "paragraph",
                      "paragraph": {"rich_text": _rt("Lantern ships in June")},
                      "has_children": False}],
    }

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["Notion-Version"]
        if request.url.path == "/v1/search":
            return httpx.Response(200, json={"results": pages, "has_more": False})
        bid = request.url.path.split("/")[3]
        fetched.append(bid)
        return httpx.Response(200, json={"results": blocks.get(bid, []), "has_more": False})
    return httpx.Client(base_url="https://api.notion.com",
                        transport=httpx.MockTransport(handler)), fetched


def test_notion_blocks_acl_and_incremental() -> None:
    pages = [
        _notion_page("root-1", "Runbook", "2026-05-01T10:00:00.000Z", {"type": "workspace"}),
        _notion_page("secret-2", "Lantern", "2026-05-02T10:00:00.000Z",
                     {"type": "page_id", "page_id": "lead-hub"}),
    ]
    src = SourceConfig(name="notion", type="notion",
                       options={"page_acls": {"LEAD-HUB": ["leadership"]}})
    client, fetched = _notion(pages)
    res = NotionConnector(src, client).sync(None)
    docs = {d.title: d for d in res.documents}
    run = docs["Runbook"].text
    assert "## Deploys" in run and "  1. Run make deploy" in run and "Owner: Platform" in run
    assert docs["Runbook"].acl == ["everyone"]
    assert docs["Lantern"].acl == ["leadership"]  # narrowed by an ancestor's page_acls entry
    cursor = res.next_cursor()

    # Nothing edited: nothing re-read. One page gone: reported deleted.
    client, fetched = _notion(pages[:1])
    res = NotionConnector(src, client).sync(cursor)
    assert list(res.documents) == [] and fetched == []
    assert res.deleted_uris == ["https://notion.so/secret-2"]

    # Changing access in config re-reads unedited pages so the new acl applies.
    src2 = SourceConfig(name="notion", type="notion", acl=["eng"])
    client, _ = _notion(pages[:1])
    assert [d.acl for d in NotionConnector(src2, client).sync(res.next_cursor()).documents] \
        == [["eng"]]


def test_notion_block_rendering() -> None:
    assert block_text({"type": "to_do", "to_do": {"rich_text": _rt("x"), "checked": True}}) \
        == "- [x] x"
    assert block_text({"type": "code", "code": {"rich_text": _rt("ls"), "language": "bash"}}) \
        == "```bash\nls\n```"


# -- Confluence ---------------------------------------------------------------------------------

def _conf_page(pid: str, title: str, groups: list[str], ancestors: list[str]) -> dict[str, Any]:
    return {
        "id": pid, "title": title, "_links": {"webui": f"/spaces/ENG/pages/{pid}"},
        "space": {"key": "ENG"},
        "version": {"number": 3, "when": "2026-05-03T09:00:00.000Z",
                    "by": {"displayName": "Ana"}},
        "history": {"createdDate": "2026-04-01T09:00:00.000Z"},
        "ancestors": [{"id": a} for a in ancestors],
        "restrictions": {"read": {"restrictions": {
            "group": {"results": [{"name": g} for g in groups]}, "user": {"results": []}}}},
        "body": {"storage": {"value": (
            "<h2>Deploy</h2><ul><li>Merge</li><li>Wait for CI</li></ul>"
            '<ac:structured-macro ac:name="code"><ac:plain-text-body><![CDATA[make deploy]]>'
            "</ac:plain-text-body></ac:structured-macro>")}},
    }


def test_confluence_restrictions_and_pagination() -> None:
    pages = [_conf_page("1", "Runbook", [], []), _conf_page("2", "Comp bands", ["hr"], []),
             _conf_page("3", "Child of locked", [], ["9"])]
    seen_cql: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/restriction/byOperation/read"):
            users = {"results": [{"accountId": "x"}]} if "/9/" in path else {"results": []}
            return httpx.Response(200, json={"restrictions": {"group": {"results": []},
                                                              "user": users}})
        cql = request.url.params.get("cql", "")
        if cql:
            seen_cql.append(cql)
        if request.url.params.get("cursor") == "p2":
            return httpx.Response(200, json={"results": pages[2:], "_links": {}})
        return httpx.Response(200, json={"results": pages[:2], "_links": {
            "context": "/wiki", "next": "/wiki/rest/api/content/search?cursor=p2"}})

    client = httpx.Client(base_url="https://acme.atlassian.net/wiki",
                          transport=httpx.MockTransport(handler))
    src = SourceConfig(name="conf", type="confluence",
                       options={"base_url": "https://acme.atlassian.net/wiki", "spaces": ["ENG"],
                                "group_map": {"hr": "people-team"}})
    res = ConfluenceConnector(src, client).sync(None)
    docs = {d.title: d for d in res.documents}
    assert set(docs) == {"ENG: Runbook", "ENG: Comp bands", "ENG: Child of locked"}
    assert docs["ENG: Runbook"].acl == ["everyone"]
    assert docs["ENG: Comp bands"].acl == ["people-team"]
    assert docs["ENG: Child of locked"].acl == [RESTRICTED]  # inherited user-only restriction
    assert docs["ENG: Runbook"].uri == "https://acme.atlassian.net/wiki/spaces/ENG/pages/1"
    assert "- Wait for CI" in docs["ENG: Runbook"].text
    assert "make deploy" in docs["ENG: Runbook"].text
    cursor = json.loads(res.next_cursor() or "{}")
    assert set(cursor["pages"]) == {"1", "2", "3"}
    res2 = ConfluenceConnector(src, client).sync(json.dumps(
        {**cursor, "pages": {**cursor["pages"], "7": "https://x/7"}}))
    list(res2.documents)
    assert res2.deleted_uris == ["https://x/7"]
    assert "lastmodified >=" in seen_cql[-1]


def test_confluence_storage_to_text() -> None:
    t = storage_to_text("<h1>A</h1><table><tr><td>x</td><td>y</td></tr></table>")
    assert t.startswith("# A") and "x | y |" in t


# -- Google Drive -------------------------------------------------------------------------------

def _drive(files: dict[str, list[dict[str, Any]]], changes: list[dict[str, Any]]) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        path, params = request.url.path, request.url.params
        if path == "/drive/v3/changes/startPageToken":
            return httpx.Response(200, json={"startPageToken": "t1"})
        if path == "/drive/v3/changes":
            return httpx.Response(200, json={"changes": changes, "newStartPageToken": "t2"})
        if path == "/drive/v3/files":
            folder = params["q"].split("'")[1]
            return httpx.Response(200, json={"files": files.get(folder, [])})
        if path.endswith("/export"):
            return httpx.Response(200, text=f"exported {path.split('/')[4]}")
        return httpx.Response(200, text="plain body")
    return httpx.Client(base_url="https://www.googleapis.com",
                        transport=httpx.MockTransport(handler))


DOC = "application/vnd.google-apps.document"


def test_gdrive_walk_sharing_and_changes() -> None:
    files = {
        "root": [
            {"id": "sub", "name": "Sub", "mimeType": "application/vnd.google-apps.folder"},
            {"id": "d1", "name": "Handbook", "mimeType": DOC,
             "permissions": [{"type": "domain", "domain": "acme.com"}]},
        ],
        "sub": [
            {"id": "d2", "name": "Offsite notes", "mimeType": DOC,
             "permissions": [{"type": "group", "emailAddress": "Leads@acme.com"},
                             {"type": "user", "emailAddress": "ceo@acme.com"}]},
            {"id": "img", "name": "logo.png", "mimeType": "image/png"},
        ],
    }
    src = SourceConfig(name="drive", type="gdrive", options={
        "folder_ids": ["root"], "group_map": {"leads@acme.com": "leadership"}})
    res = GoogleDriveConnector(src, _drive(files, [])).sync(None)
    docs = {d.title: d for d in res.documents}
    assert set(docs) == {"Handbook", "Offsite notes"}
    assert docs["Handbook"].acl == ["everyone"] and docs["Handbook"].text == "exported d1"
    assert docs["Offsite notes"].acl == ["gdrive:ceo@acme.com", "leadership"]
    cursor = res.next_cursor()
    assert json.loads(cursor or "{}")["token"] == "t1"

    changes = [
        {"fileId": "d1", "removed": False, "file": {"id": "d1", "name": "Handbook",
                                                    "mimeType": DOC, "parents": ["root"],
                                                    "trashed": True}},
        {"fileId": "n1", "removed": False, "file": {"id": "n1", "name": "notes.md",
                                                    "mimeType": "text/markdown",
                                                    "parents": ["sub"]}},
        {"fileId": "x", "removed": False, "file": {"id": "x", "name": "elsewhere",
                                                   "mimeType": DOC, "parents": ["other"]}},
    ]
    res2 = GoogleDriveConnector(src, _drive(files, changes)).sync(cursor)
    assert [(d.title, d.text) for d in res2.documents] == [("notes.md", "plain body")]
    assert res2.deleted_uris == [uri_for("d1")]
    assert json.loads(res2.next_cursor() or "{}")["token"] == "t2"
