"""A folder of documents: Markdown, text, PDF, DOCX, HTML.

Markdown files may carry YAML front matter with ``title``, ``date``/``updated`` and
``author``; it supplies the document's metadata and is stripped from the text. An ``acl`` key
in front matter is deliberately ignored: access comes from the source's configuration, so a
file cannot widen its own audience.
"""

from __future__ import annotations

import html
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
_SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv"}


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
        patterns = self.source.include or DEFAULT_INCLUDE
        seen: set[Path] = set()
        for pattern in patterns:
            for p in sorted(self.root.glob(pattern)):
                if p.is_file() and p not in seen and not (_SKIP_DIRS & set(p.parts)):
                    seen.add(p)
                    yield p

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
            m = re.search(r"^#\s+(.+)$", text, re.M)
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
