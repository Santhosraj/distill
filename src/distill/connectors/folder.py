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


_GENERIC_TITLE = re.compile(
    r"^(contents|table of contents|toc|index|introduction|overview|summary|abstract|"
    r"executive summary|background|untitled|document ?\d*|draft|slide ?\d*|"
    r"presentation ?\d*|title)$", re.I)
"""Headings and titles that name a part of a document, or nothing at all."""
_SECTION = re.compile(r"^(\d+(\.\d+)*[.)]?|[ivx]+[.)]|(chapter|section|part) \d+[.:]?)\s",
                      re.I)
"""A numbered first heading ("1. Customer context") opens a section, not the document."""
_PLACEHOLDER = re.compile(
    r"^microsoft (word|powerpoint|excel) - |\.(docx?|pdf|pptx?|xlsx?|odt)$|\btemplate\b|"
    r"^(microsoft )?(word|pdf|powerpoint|excel) (document|presentation|file)$", re.I)
"""Title properties that editors and templates fill in on their own."""


def usable_title(raw: str | None, *, heading: bool = False) -> str | None:
    """``raw`` as a document title, or None when it names a section, a placeholder or nothing.
    ``heading``: it is the document's first heading rather than its title, so a numbered
    section or a sentence does not count either."""
    t = " ".join((raw or "").split()).strip(" #")
    if not t or len(t) > 120 or _GENERIC_TITLE.match(t) or _PLACEHOLDER.search(t):
        return None
    if heading and (_SECTION.match(t) or t.endswith(".") or "|" in t):
        return None
    return t


_GENERIC_NAME = re.compile(
    r"^(source|document|doc|file|scan|scanned|download|print|output|export|untitled|new|"
    r"copy|final|draft|image|img|page|report)?[\W_\d]*$", re.I)
"""File names that say nothing about the content ("source.pdf", "scan_0042.pdf")."""


def read_document(path: Path) -> tuple[str, str | None]:
    """The text of a file, and the title the file itself declares, if any: a paragraph in
    Word's Title style, the file's title property, or for PDFs and pages their metadata
    title. Neither changes the text."""
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        from pypdf import PdfReader

        reader = PdfReader(str(path))
        text = "\n\n".join((page.extract_text() or "") for page in reader.pages)
        # A PDF's title property is usually whatever the exporting program wrote (a CAD
        # export's "BOTTOM COLUMN Model" for drawings told apart only by their file names),
        # so it is used only when the file name says nothing.
        meta = reader.metadata
        declared = usable_title(meta.title if meta is not None else None)
        return text, declared if _GENERIC_NAME.match(path.stem) else None
    if suffix == ".docx":
        import docx

        d = docx.Document(str(path))
        parts: list[str] = []
        styled: str | None = None
        for p in d.paragraphs:
            style = (p.style.name or "") if p.style is not None else ""
            if style == "Title" and styled is None:
                styled = usable_title(p.text)
            if style.startswith("Heading") and p.text.strip():
                level = style.removeprefix("Heading").strip()
                parts.append("#" * (int(level) if level.isdigit() else 2) + " " + p.text)
            else:
                parts.append(p.text)
        for table in d.tables:
            for row in table.rows:
                parts.append(" | ".join(cell.text for cell in row.cells))
        return "\n\n".join(parts), styled or usable_title(d.core_properties.title)
    raw = path.read_text(encoding="utf-8", errors="replace")
    if suffix in {".html", ".htm"}:
        m = re.search(r"(?is)<title[^>]*>(.*?)</title>", raw)
        declared = usable_title(html.unescape(m.group(1)) if m else None)
        # Pages of one site often share a <title>: keep the page's own name beside it.
        page = " ".join(path.stem.replace("-", " ").replace("_", " ").split())
        if declared and not re.fullmatch(r"index|home|default|main", page, re.I) \
                and page.lower() not in declared.lower():
            declared = f"{declared} ({page})"
        return _html_to_text(raw), declared
    return raw, None


def read_text(path: Path) -> str:
    return read_document(path)[0]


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
            text, declared = read_document(path)
        except Exception as e:  # a corrupt PDF must not stop the other thousand files
            log.warning("could not read file", path=str(path), error=str(e))
            return None
        meta, text = split_front_matter(text) if path.suffix.lower() in {".md", ".markdown"} \
            else ({}, text)
        # Front matter, then what the file declares, then its first top-level heading unless
        # that names a section ("Contents", "1. Background") or is a table row ("# | Change |
        # Rationale" from a .docx table headed "#"), then the file name.
        m = re.search(r"^#\s+(.+)$", text, re.M)
        title = (str(meta.get("title") or "").strip() or declared
                 or usable_title(m.group(1) if m else None, heading=True)
                 or " ".join(path.stem.replace("-", " ").replace("_", " ").split()))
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
