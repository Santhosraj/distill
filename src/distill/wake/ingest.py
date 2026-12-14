"""The wake path: pull sources into the episodic buffer.

For each configured source: sync through its connector, scrub secrets, skip documents whose
content hash is unchanged, chunk and embed the rest, and record deletions. Changed documents
drop their unread buffer chunks and retire the ones already consolidated (units still cite
those). Nothing here calls an LLM: waking is cheap and continuous; thinking happens in sleep.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field

import structlog

from ..app import App
from ..config import SourceConfig
from ..connectors.base import make_connector
from ..model import Chunk, ChunkStatus, RawDocument, utcnow
from .acl import normalize
from .chunk import chunk_text
from .scrub import scrub

log = structlog.get_logger(__name__)


@dataclass
class IngestStats:
    source: str
    seen: int = 0
    new_or_changed: int = 0
    unchanged: int = 0
    retitled: int = 0
    """Documents whose title alone changed: updated in place, not read again."""
    deleted: int = 0
    chunks: int = 0
    redactions: int = 0
    errors: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def ingest_document(app: App, doc: RawDocument, st: IngestStats) -> None:
    """Scrub, dedupe by content hash, chunk, embed and buffer one document."""
    st.seen += 1
    doc.text, n = scrub(doc.text)
    doc.title, m = scrub(doc.title)
    st.redactions += n + m
    doc.acl = normalize(doc.acl)
    prior = app.index.doc_hash(doc.id)
    if prior is not None and prior[0] == doc.content_hash and not prior[1]:
        st.unchanged += 1
        return
    if prior is not None and not prior[1]:
        old_title = app.index.doc_title(doc.id)
        if old_title is not None and old_title != doc.title and \
                doc.model_copy(update={"title": old_title}).content_hash == prior[0]:
            # Only the title changed (a front-matter edit, or a better rule for finding
            # titles): the text, its chunks and everything learned from them are the same,
            # so update the title and do not have the curator read it all again.
            app.index.upsert_document(doc)
            st.retitled += 1
            return
    pieces = chunk_text(doc.text, app.cfg.chunk.size_chars, app.cfg.chunk.overlap_chars)
    chunks = [
        Chunk(
            id="c_" + hashlib.sha256(
                f"{doc.id}\0{doc.content_hash}\0{i}".encode()).hexdigest()[:16],
            doc_id=doc.id, ord=i, text=text, acl=doc.acl, status=ChunkStatus.PENDING,
        )
        for i, text in enumerate(pieces)
    ]
    vectors = app.embedder.embed([f"{doc.title}\n{c.text}" for c in chunks])
    with app.index.tx():
        app.index.upsert_document(doc)
        app.index.retire_chunks(doc.id)
        if chunks:
            app.index.insert_chunks(chunks, vectors)
    st.new_or_changed += 1
    st.chunks += len(chunks)


def ingest(app: App, only: list[str] | None = None, *, tolerant: bool = False
           ) -> list[IngestStats]:
    """Sync every configured source (or ``only`` these). ``tolerant``: a source that fails is
    reported in its stats and the others still run -- what the unattended factory wants; a
    person at a terminal gets the exception."""
    results: list[IngestStats] = []
    for src in app.cfg.sources:
        if only and src.name not in only:
            continue
        st = IngestStats(source=src.name)
        results.append(st)
        try:
            _sync_source(app, src, st)
        except Exception as e:
            if not tolerant:
                raise
            st.errors.append(f"{type(e).__name__}: {e}")
            log.warning("ingest failed", source=src.name, error=str(e))
    app.index.set_meta("last_ingest_at", utcnow().isoformat())
    return results


def _sync_source(app: App, src: SourceConfig, st: IngestStats) -> None:
    connector = make_connector(src)
    result = connector.sync(app.index.get_cursor(src.name))
    seen: set[str] = set()
    for doc in result.documents:
        seen.add(doc.id)
        ingest_document(app, doc, st)
    if result.full_scan:
        for doc_id in app.index.live_doc_ids(src.name) - seen:
            app.index.mark_deleted(doc_id)
            st.deleted += 1
    for uri in result.deleted_uris:
        gone = app.index.doc_id_for_uri(src.name, uri)
        if gone:
            app.index.mark_deleted(gone)
            st.deleted += 1
    st.notes.extend(result.notes)
    app.index.set_cursor(src.name, result.next_cursor())
    log.info("ingested", **{k: v for k, v in st.__dict__.items() if k not in ("errors", "notes")})
