"""Google Drive folders over the Drive v3 API.

The first sync walks the configured folders and records a Drive *changes* token taken before
the walk; later syncs read only the changes since that token -- edits, new files, moves, and
removals or trashing (reported as deletions). Google Docs and Slides are exported as text,
Sheets as CSV (first sheet), PDFs and Word files are downloaded and converted like the folder
connector does, plain text and Markdown are read as is; other files are skipped.

Access: the source's ``acl`` is the audience of the folders. A file's own sharing narrows it:
shared with anyone or with the whole domain leaves it as is; shared only with groups and
people makes it ``gdrive:<email>`` for each (``group_map`` maps an email to a distill group).
If the API does not return a file's permissions -- the account lacks the right to see them --
the source's ``acl`` applies.

Auth, one of:
  credentials_file: path/to/service-account.json   (needs `pip install distill[gdrive]`;
                                                    share the folders with the account)
  token_env: GDRIVE_TOKEN                          an OAuth access token, for quick tests

Options:
  folder_ids: [<folder id>, ...]   required
  group_map: {email: group}
  max_bytes: 10000000              skip larger downloads
"""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Callable, Generator, Iterator
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
import structlog

from ..config import SourceConfig
from ..errors import ConfigError
from ..model import RawDocument, sha256
from ..wake import acl as acl_mod
from .base import SyncResult, request_json
from .folder import read_text

log = structlog.get_logger(__name__)

FOLDER = "application/vnd.google-apps.folder"
EXPORTS = {
    "application/vnd.google-apps.document": "text/plain",
    "application/vnd.google-apps.presentation": "text/plain",
    "application/vnd.google-apps.spreadsheet": "text/csv",
}
DOWNLOADS = {
    "application/pdf": ".pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
}
_FILE_FIELDS = ("id,name,mimeType,size,createdTime,modifiedTime,parents,trashed,"
                "lastModifyingUser(displayName),permissions(type,role,emailAddress,domain)")


def uri_for(file_id: str) -> str:
    return f"https://drive.google.com/file/d/{file_id}"


def _dt(v: str | None) -> datetime | None:
    return datetime.fromisoformat(v.replace("Z", "+00:00")) if v else None


def _service_account_token(path: Path) -> Callable[[], str]:
    try:
        from google.auth.transport.requests import Request
        from google.oauth2 import service_account
    except ImportError as e:
        raise ConfigError("credentials_file needs google-auth: pip install 'distill[gdrive]'") \
            from e
    creds = service_account.Credentials.from_service_account_file(
        str(path), scopes=["https://www.googleapis.com/auth/drive.readonly"])

    def token() -> str:
        if not creds.valid:
            creds.refresh(Request())
        return str(creds.token)
    return token


class _BearerAuth(httpx.Auth):
    def __init__(self, token: Callable[[], str]) -> None:
        self.token = token

    def auth_flow(
        self, request: httpx.Request
    ) -> Generator[httpx.Request, httpx.Response, None]:
        request.headers["Authorization"] = f"Bearer {self.token()}"
        yield request


class GoogleDriveConnector:
    def __init__(self, source: SourceConfig, client: httpx.Client | None = None) -> None:
        opts = source.options
        folders = opts.get("folder_ids")
        if not folders:
            raise ConfigError(f"source {source.name!r}: gdrive needs options.folder_ids")
        self.source = source
        self.folder_ids: list[str] = [str(f) for f in folders]
        self.group_map: dict[str, str] = {k.lower(): v for k, v in
                                          (opts.get("group_map") or {}).items()}
        self.max_bytes = int(opts.get("max_bytes", 10_000_000))
        if client is None:
            if opts.get("credentials_file"):
                token = _service_account_token(Path(str(opts["credentials_file"])))
            else:
                env = str(opts.get("token_env", "GDRIVE_TOKEN"))
                raw = os.environ.get(env, "")
                if not raw:
                    raise ConfigError(f"source {source.name!r}: set options.credentials_file "
                                      f"or an access token in ${env}")
                token = lambda: raw  # noqa: E731
            client = httpx.Client(base_url="https://www.googleapis.com", timeout=60.0,
                                  auth=_BearerAuth(token))
        self.client = client

    # -- API -----------------------------------------------------------------------------------

    def _get(self, url: str, **params: Any) -> Any:
        return request_json(self.client, "GET", url, params={
            "supportsAllDrives": "true", **params})

    def _children(self, folder_id: str) -> Iterator[dict[str, Any]]:
        token: str | None = None
        while True:
            params: dict[str, Any] = {
                "q": f"'{folder_id}' in parents and trashed = false", "pageSize": 200,
                "fields": f"nextPageToken,files({_FILE_FIELDS})",
                "includeItemsFromAllDrives": "true"}
            if token:
                params["pageToken"] = token
            data = self._get("/drive/v3/files", **params) or {}
            yield from data.get("files", [])
            token = data.get("nextPageToken")
            if not token:
                return

    def _content(self, f: dict[str, Any]) -> str | None:
        mime = f.get("mimeType", "")
        if int(f.get("size") or 0) > self.max_bytes:
            log.info("gdrive file too large, skipped", file=f.get("name"))
            return None
        if mime in EXPORTS:
            r = self.client.get(f"/drive/v3/files/{f['id']}/export",
                                params={"mimeType": EXPORTS[mime]})
            r.raise_for_status()
            return r.text
        if mime.startswith("text/") or mime in ("application/json", "application/x-yaml"):
            r = self.client.get(f"/drive/v3/files/{f['id']}",
                                params={"alt": "media", "supportsAllDrives": "true"})
            r.raise_for_status()
            return r.text
        if mime in DOWNLOADS:
            r = self.client.get(f"/drive/v3/files/{f['id']}",
                                params={"alt": "media", "supportsAllDrives": "true"})
            r.raise_for_status()
            with tempfile.TemporaryDirectory() as d:
                p = Path(d) / ("file" + DOWNLOADS[mime])
                p.write_bytes(r.content)
                return read_text(p)
        return None

    # -- mapping -------------------------------------------------------------------------------

    def _acl(self, f: dict[str, Any]) -> list[str]:
        perms = f.get("permissions")
        if not perms:
            return list(self.source.acl)
        if any(p.get("type") in ("anyone", "domain") for p in perms):
            return list(self.source.acl)
        groups = {self.group_map.get((p.get("emailAddress") or "").lower(),
                                     f"gdrive:{(p.get('emailAddress') or '').lower()}")
                  for p in perms if p.get("emailAddress")}
        return acl_mod.narrow(self.source.acl, sorted(groups) or ["gdrive:restricted"])

    def _document(self, f: dict[str, Any]) -> RawDocument | None:
        text = self._content(f)
        if text is None or not text.strip():
            return None
        return RawDocument(
            source=self.source.name, connector="gdrive", uri=uri_for(f["id"]),
            title=f.get("name", ""), text=text,
            author=(f.get("lastModifyingUser") or {}).get("displayName"),
            created_at=_dt(f.get("createdTime")), updated_at=_dt(f.get("modifiedTime")),
            acl=self._acl(f), metadata={"drive_id": f["id"], "mime": f.get("mimeType")},
        )

    def _safe(self, f: dict[str, Any]) -> RawDocument | None:
        try:
            return self._document(f)
        except httpx.HTTPError as e:
            log.warning("gdrive file skipped", file=f.get("name"), error=str(e))
            return None

    def _walk(self, folders: set[str], files: set[str]) -> Iterator[RawDocument]:
        queue = list(self.folder_ids)
        folders.update(queue)
        while queue:
            for f in self._children(queue.pop()):
                if f.get("mimeType") == FOLDER:
                    if f["id"] not in folders:
                        folders.add(f["id"])
                        queue.append(f["id"])
                    continue
                files.add(f["id"])
                doc = self._safe(f)
                if doc is not None:
                    yield doc

    def _changes(self, token: str, folders: set[str], files: set[str],
                 deleted: list[str], state: dict[str, Any]) -> Iterator[RawDocument]:
        page: str | None = token
        while page:
            data = self._get("/drive/v3/changes", pageToken=page, pageSize=200,
                             includeItemsFromAllDrives="true",
                             fields=f"nextPageToken,newStartPageToken,"
                                    f"changes(fileId,removed,file({_FILE_FIELDS}))") or {}
            for ch in data.get("changes", []):
                fid, f = ch.get("fileId"), ch.get("file") or {}
                in_scope = bool(set(f.get("parents") or []) & folders)
                if ch.get("removed") or f.get("trashed") or (fid in files and not in_scope):
                    if fid in files:
                        files.discard(fid)
                        deleted.append(uri_for(fid))
                    folders.discard(fid)
                    continue
                if not in_scope:
                    continue
                if f.get("mimeType") == FOLDER:
                    folders.add(fid)
                    continue
                files.add(fid)
                doc = self._safe(f)
                if doc is not None:
                    yield doc
            if data.get("newStartPageToken"):
                state["token"] = data["newStartPageToken"]
            page = data.get("nextPageToken")

    def sync(self, cursor: str | None) -> SyncResult:
        prev: dict[str, Any] = json.loads(cursor) if cursor else {}
        acl_key = sha256(json.dumps([self.source.acl, self.group_map,
                                     sorted(self.folder_ids)], sort_keys=True))
        fresh = not prev.get("token") or prev.get("acl_key") != acl_key
        folders: set[str] = set() if fresh else set(prev.get("folders", []))
        files: set[str] = set() if fresh else set(prev.get("files", []))
        deleted: list[str] = []
        state: dict[str, Any] = {"token": prev.get("token")}
        if fresh:
            start = self._get("/drive/v3/changes/startPageToken") or {}
            state["token"] = start.get("startPageToken")
            old_files = set(prev.get("files", []))
            docs = self._walk(folders, files)
        else:
            docs = self._changes(str(prev["token"]), folders, files, deleted, state)
            old_files = set()

        def documents() -> Iterator[RawDocument]:
            yield from docs
            # A full re-walk replaces the file set: anything no longer under the folders went.
            deleted.extend(uri_for(f) for f in sorted(old_files - files))

        def next_cursor() -> str | None:
            return json.dumps({"token": state["token"], "folders": sorted(folders),
                               "files": sorted(files), "acl_key": acl_key})

        return SyncResult(documents=documents(), full_scan=False, deleted_uris=deleted,
                          next_cursor=next_cursor)
