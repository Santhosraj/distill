"""A folder of documents: Markdown, text, PDF, DOCX, HTML.

Markdown files may carry YAML front matter with ``title``, ``date``/``updated`` and
``author``; it supplies the document's metadata and is stripped from the text. An ``acl`` key
in front matter is deliberately ignored: access comes from the source's configuration, so a
file cannot widen its own audience.
"""

from __future__ import annotations

import fnmatch
import html
import os
import re
from collections.abc import Iterator
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import structlog
import yaml

from ..config import SourceConfig
from ..errors import ConfigError
from ..model import RawDocument
from .base import SyncResult

log = structlog.get_logger(__name__)

DEFAULT_INCLUDE = ["**/*.md", "**/*.markdown", "**/*.txt", "**/*.rst", "**/*.pdf",
                   "**/*.docx", "**/*.html", "**/*.htm"]
_SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", "env", "site-packages",
              "dist", "build", ".next", ".nuxt", ".cache", ".tox", ".mypy_cache",
              ".pytest_cache", ".ruff_cache", ".idea", ".vscode", "target", ".gradle",
              "bower_components", ".terraform", ".svn", ".hg"}
"""Folders that hold dependencies, builds and caches, not an organization's writing. They are
never walked into, which also keeps scanning a large project tree fast."""


_SECRET_FILES = (".env", ".env.*", "*.env", "*.pem", "*.key", "*.p12", "*.pfx", "*.jks",
                 "id_rsa*", "id_ecdsa*", "id_ed25519*", "credentials", "credentials.*",
                 "*credentials.json", "secrets.*", "*.secrets", ".npmrc", ".pypirc", ".netrc",
                 ".htpasswd", "*service-account*.json", "*.kdbx")
"""Files that hold secrets, never read whatever their extension (a `.env.txt` is still an
environment file). Secret scrubbing is a second line of defence, not the first."""


def is_secret_file(name: str) -> bool:
    low = name.lower()
    return any(fnmatch.fnmatch(low, pat) for pat in _SECRET_FILES)


def _matches(rel: str, name: str, pattern: str) -> bool:
    """Glob match on a /-separated relative path; a leading **/ also matches top-level files."""
    if pattern.startswith("**/"):
        rest = pattern[3:]
        return (fnmatch.fnmatch(name, rest) or fnmatch.fnmatch(rel, rest)
                or fnmatch.fnmatch(rel, pattern))
    return fnmatch.fnmatch(rel, pattern)


def _as_datetime(v: Any) -> datetime | None:
    if isinstance(v, datetime):
        return v if v.tzinfo else v.replace(tzinfo=UTC)
    if isinstance(v, date):
        return datetime(v.year, v.month, v.day, tzinfo=UTC)
    if isinstance(v, str):
        try:
            d = datetime.fromisoformat(v)
        except ValueError:
            return None
        return d if d.tzinfo else d.replace(tzinfo=UTC)
    return None


def split_front_matter(text: str) -> tuple[dict[str, Any], str]:
    if not text.startswith("---"):
        return {}, text
    m = re.match(r"^---\s*\n(.*?)\n---\s*\n?", text, re.S)
    if not m:
        return {}, text
    try:
        meta = yaml.safe_load(m.group(1)) or {}
    except yaml.YAMLError:
        return {}, text
    return (meta if isinstance(meta, dict) else {}), text[m.end():]


def _html_to_text(raw: str) -> str:
    raw = re.sub(r"(?is)<(script|style).*?</\1>", " ", raw)
    raw = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</h\d>|</li>", "\n", raw)
    raw = re.sub(r"(?s)<[^>]+>", " ", raw)
    return html.unescape(raw)


def read_text(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        from pypdf import PdfReader

        reader = PdfReader(str(path))
        return "\n\n".join((page.extract_text() or "") for page in reader.pages)
    if suffix == ".docx":
        import docx

        d = docx.Document(str(path))
        parts: list[str] = []
        for p in d.paragraphs:
            style = (p.style.name or "") if p.style is not None else ""
            if style.startswith("Heading") and p.text.strip():
                level = style.removeprefix("Heading").strip()
                parts.append("#" * (int(level) if level.isdigit() else 2) + " " + p.text)
            else:
                parts.append(p.text)
        for table in d.tables:
            for row in table.rows:
                parts.append(" | ".join(cell.text for cell in row.cells))
        return "\n\n".join(parts)
    raw = path.read_text(encoding="utf-8", errors="replace")
    if suffix in {".html", ".htm"}:
        return _html_to_text(raw)
    return raw


class FolderConnector:
    def __init__(self, source: SourceConfig) -> None:
        if source.path is None:
            raise ConfigError(f"source {source.name!r}: a folder source needs a path")
        self.source = source
        self.root: Path = source.path

    def _files(self) -> Iterator[Path]:
        """One walk of the tree that never enters skipped or excluded folders."""
        patterns = self.source.include or DEFAULT_INCLUDE
        exclude = [str(x).replace("\\", "/").strip("/") for x in
                   self.source.options.get("exclude", [])]

        def excluded(rel: str, name: str) -> bool:
            return any(name == x or rel == x or rel.startswith(x + "/")
                       or fnmatch.fnmatch(rel, x) for x in exclude)

        for dirpath, dirnames, filenames in os.walk(self.root):
            base = Path(dirpath)
            rel_dir = base.relative_to(self.root).as_posix()
            rel_dir = "" if rel_dir == "." else rel_dir
            dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS
                                 and not excluded(f"{rel_dir}/{d}".lstrip("/"), d))
            for name in sorted(filenames):
                rel = f"{rel_dir}/{name}".lstrip("/")
                # ~$x.docx / .~lock.x# are an editor's lock files for open documents.
                lock = name.startswith(("~$", ".~lock."))
                if lock or excluded(rel, name) or is_secret_file(name):
                    continue
                if any(_matches(rel, name, pat) for pat in patterns):
                    yield base / name

    def _document(self, path: Path) -> RawDocument | None:
        try:
            text = read_text(path)
        except Exception as e:  # a corrupt PDF must not stop the other thousand files
            log.warning("could not read file", path=str(path), error=str(e))
            return None
        meta, text = split_front_matter(text) if path.suffix.lower() in {".md", ".markdown"} \
            else ({}, text)
        title = str(meta.get("title") or "")
        if not title:
            # Not a table row: a .docx table whose first column is headed "#" reads as
            # "# | Change | Rationale", which is no title.
            m = re.search(r"^#\s+([^|\s].*)$", text, re.M)
            title = m.group(1).strip() if m else path.stem.replace("-", " ").replace("_", " ")
        mtime = datetime.fromtimestamp(path.stat().st_mtime, tz=UTC)
        updated = _as_datetime(meta.get("updated") or meta.get("date")) or mtime
        created = _as_datetime(meta.get("created") or meta.get("date"))
        rel = path.relative_to(self.root).as_posix()
        return RawDocument(
            source=self.source.name,
            connector="folder",
            uri=rel,
            title=title,
            text=text,
            author=str(meta["author"]) if meta.get("author") else None,
            created_at=created,
            updated_at=updated,
            acl=list(self.source.acl),
            metadata={"path": str(path)},
        )

    def sync(self, cursor: str | None) -> SyncResult:
        if not self.root.is_dir():
            raise ConfigError(f"source {self.source.name!r}: {self.root} is not a directory")

        def docs() -> Iterator[RawDocument]:
            for p in self._files():
                d = self._document(p)
                if d is not None and d.text.strip():
                    yield d

        return SyncResult(documents=docs(), full_scan=True)
