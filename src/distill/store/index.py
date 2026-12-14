"""The SQLite index: documents, the episodic buffer, a searchable mirror of the knowledge
store, signals, changes, runs and metrics.

The git-backed knowledge directory is canonical for units; the ``units`` table here is a
mirror for search and can be rebuilt from it (``distill reindex``). Everything else -- the
buffer, signals, review queue, run history -- lives only here.

Full-text search uses FTS5 tables whose rowid equals the rowid of the base row, so a row
and its text index entry are deleted together by rowid.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np
import numpy.typing as npt

from ..model import (
    Change,
    ChangeStatus,
    Chunk,
    ChunkStatus,
    KnowledgeUnit,
    RawDocument,
    Signal,
    SignalStatus,
    UnitStatus,
    utcnow,
)

Vector = npt.NDArray[np.float32]

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);

CREATE TABLE IF NOT EXISTS documents(
  id TEXT PRIMARY KEY, source TEXT NOT NULL, connector TEXT NOT NULL, uri TEXT NOT NULL,
  title TEXT NOT NULL, author TEXT, created_at TEXT, updated_at TEXT,
  content_hash TEXT NOT NULL, acl TEXT NOT NULL, metadata TEXT NOT NULL,
  deleted INTEGER NOT NULL DEFAULT 0, ingested_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS documents_source ON documents(source);

CREATE TABLE IF NOT EXISTS chunks(
  id TEXT PRIMARY KEY, doc_id TEXT NOT NULL, ord INTEGER NOT NULL, text TEXT NOT NULL,
  acl TEXT NOT NULL, status TEXT NOT NULL, created_at TEXT NOT NULL, embedding BLOB
);
CREATE INDEX IF NOT EXISTS chunks_status ON chunks(status);
CREATE INDEX IF NOT EXISTS chunks_doc ON chunks(doc_id);
CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(text, tokenize='porter unicode61');

CREATE TABLE IF NOT EXISTS units(
  id TEXT PRIMARY KEY, kind TEXT NOT NULL, title TEXT NOT NULL, status TEXT NOT NULL,
  acl TEXT NOT NULL, topics TEXT NOT NULL, version INTEGER NOT NULL,
  updated_at TEXT NOT NULL, data TEXT NOT NULL, embedding BLOB
);
CREATE INDEX IF NOT EXISTS units_status ON units(status);
CREATE VIRTUAL TABLE IF NOT EXISTS units_fts USING fts5(
  title, body, topics, tokenize='porter unicode61'
);

CREATE TABLE IF NOT EXISTS signals(
  id TEXT PRIMARY KEY, kind TEXT NOT NULL, status TEXT NOT NULL, created_at TEXT NOT NULL,
  data TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS signals_status ON signals(status);

CREATE TABLE IF NOT EXISTS changes(
  id TEXT PRIMARY KEY, run_id TEXT NOT NULL, op TEXT NOT NULL, status TEXT NOT NULL,
  needs_review INTEGER NOT NULL, created_at TEXT NOT NULL, data TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS changes_status ON changes(status);
CREATE INDEX IF NOT EXISTS changes_run ON changes(run_id);

CREATE TABLE IF NOT EXISTS runs(
  id TEXT PRIMARY KEY, started_at TEXT NOT NULL, finished_at TEXT, status TEXT NOT NULL,
  stats TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS cursors(
  source TEXT PRIMARY KEY, cursor TEXT, updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS llm_cache(
  key TEXT PRIMARY KEY, model TEXT NOT NULL, response TEXT NOT NULL, created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS llm_usage(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, model TEXT NOT NULL,
  purpose TEXT NOT NULL, prompt_tokens INTEGER, completion_tokens INTEGER,
  latency_ms INTEGER, cached INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS answers(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, question TEXT NOT NULL,
  used_brief INTEGER NOT NULL, n_context INTEGER NOT NULL, n_citations INTEGER NOT NULL,
  prompt_tokens INTEGER, completion_tokens INTEGER, latency_ms INTEGER, answered INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS probes(
  id TEXT PRIMARY KEY, unit_id TEXT NOT NULL, unit_version INTEGER NOT NULL,
  question TEXT NOT NULL, answer TEXT NOT NULL, created_at TEXT NOT NULL,
  active INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS probes_unit ON probes(unit_id);

CREATE TABLE IF NOT EXISTS probe_results(
  run_id TEXT NOT NULL, probe_id TEXT NOT NULL, passed INTEGER NOT NULL, ts TEXT NOT NULL,
  detail TEXT
);
CREATE INDEX IF NOT EXISTS probe_results_probe ON probe_results(probe_id);

CREATE TABLE IF NOT EXISTS eval_runs(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, kind TEXT NOT NULL, stats TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS calls(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, caller TEXT NOT NULL,
  action TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS calls_caller ON calls(caller, ts);

CREATE TABLE IF NOT EXISTS hits(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, caller TEXT NOT NULL,
  unit_id TEXT NOT NULL, how TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS hits_unit ON hits(unit_id, ts);

CREATE TABLE IF NOT EXISTS oauth(
  kind TEXT NOT NULL, key TEXT NOT NULL, data TEXT NOT NULL, expires REAL,
  PRIMARY KEY(kind, key)
);
"""

# How much each kind of use says a unit is in demand.
HIT_WEIGHTS = {"cited": 3.0, "get": 2.0, "brief": 1.5, "search": 1.0}

# Columns added after a table first shipped: (table, column, definition).
MIGRATIONS = [
    ("answers", "caller", "TEXT NOT NULL DEFAULT 'anonymous'"),
    ("answers", "units", "TEXT NOT NULL DEFAULT '[]'"),
]


def _dt(v: datetime | None) -> str | None:
    return v.isoformat() if v else None


def _parse_dt(v: str | None) -> datetime | None:
    return datetime.fromisoformat(v) if v else None


def to_blob(v: Vector) -> bytes:
    return np.asarray(v, dtype=np.float32).tobytes()


def from_blob(b: bytes) -> Vector:
    return np.frombuffer(b, dtype=np.float32)


class Index:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._depth = 0
        # executescript manages its own transaction (it commits first), so it runs outside tx().
        self._conn.executescript(SCHEMA)
        for table, column, definition in MIGRATIONS:
            cols = {r["name"] for r in self._conn.execute(f"PRAGMA table_info({table})")}
            if column not in cols:
                self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # -- plumbing ---------------------------------------------------------------------------

    @contextmanager
    def tx(self) -> Iterator[None]:
        """A transaction. Nested calls join the outermost one."""
        with self._lock:
            outer = self._depth == 0
            if outer:
                self._conn.execute("BEGIN IMMEDIATE")
            self._depth += 1
            try:
                yield
            except BaseException:
                self._depth -= 1
                if outer:
                    self._conn.execute("ROLLBACK")
                raise
            else:
                self._depth -= 1
                if outer:
                    self._conn.execute("COMMIT")

    def _q(self, sql: str, params: Sequence[Any] = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._conn.execute(sql, params).fetchall()

    def _x(self, sql: str, params: Sequence[Any] = ()) -> sqlite3.Cursor:
        with self._lock:
            return self._conn.execute(sql, params)

    # -- meta -------------------------------------------------------------------------------

    def get_meta(self, key: str) -> str | None:
        rows = self._q("SELECT value FROM meta WHERE key=?", (key,))
        return str(rows[0]["value"]) if rows else None

    def set_meta(self, key: str, value: str | None) -> None:
        if value is None:
            self._x("DELETE FROM meta WHERE key=?", (key,))
        else:
            self._x(
                "INSERT INTO meta(key,value) VALUES(?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value),
            )

    # -- documents & buffer -----------------------------------------------------------------

    def doc_title(self, doc_id: str) -> str | None:
        rows = self._q("SELECT title FROM documents WHERE id=?", (doc_id,))
        return str(rows[0]["title"]) if rows else None

    def doc_hash(self, doc_id: str) -> tuple[str, bool] | None:
        rows = self._q("SELECT content_hash, deleted FROM documents WHERE id=?", (doc_id,))
        return (str(rows[0]["content_hash"]), bool(rows[0]["deleted"])) if rows else None

    def upsert_document(self, doc: RawDocument) -> None:
        self._x(
            """INSERT INTO documents(id,source,connector,uri,title,author,created_at,updated_at,
                 content_hash,acl,metadata,deleted,ingested_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,0,?)
               ON CONFLICT(id) DO UPDATE SET title=excluded.title, author=excluded.author,
                 created_at=excluded.created_at, updated_at=excluded.updated_at,
                 content_hash=excluded.content_hash, acl=excluded.acl,
                 metadata=excluded.metadata, deleted=0, ingested_at=excluded.ingested_at""",
            (
                doc.id, doc.source, doc.connector, doc.uri, doc.title, doc.author,
                _dt(doc.created_at), _dt(doc.updated_at), doc.content_hash,
                json.dumps(sorted(doc.acl)), json.dumps(doc.metadata, default=str),
                utcnow().isoformat(),
            ),
        )

    def retire_chunks(self, doc_id: str) -> None:
        """Drop the buffer's unread chunks of a document and retire the read ones."""
        with self.tx():
            pending = self._q(
                "SELECT rowid FROM chunks WHERE doc_id=? AND status=?",
                (doc_id, ChunkStatus.PENDING.value),
            )
            for r in pending:
                self._x("DELETE FROM chunks_fts WHERE rowid=?", (r["rowid"],))
                self._x("DELETE FROM chunks WHERE rowid=?", (r["rowid"],))
            self._x(
                "UPDATE chunks SET status=? WHERE doc_id=? AND status=?",
                (ChunkStatus.RETIRED.value, doc_id, ChunkStatus.CONSOLIDATED.value),
            )

    def insert_chunks(self, chunks: Sequence[Chunk], vectors: Vector) -> None:
        now = utcnow().isoformat()
        with self.tx():
            for c, v in zip(chunks, vectors, strict=True):
                cur = self._x(
                    "INSERT OR REPLACE INTO chunks(id,doc_id,ord,text,acl,status,created_at,"
                    "embedding) VALUES(?,?,?,?,?,?,?,?)",
                    (c.id, c.doc_id, c.ord, c.text, json.dumps(sorted(c.acl)),
                     c.status.value, now, to_blob(v)),
                )
                self._x("INSERT INTO chunks_fts(rowid,text) VALUES(?,?)", (cur.lastrowid, c.text))

    def mark_deleted(self, doc_id: str) -> None:
        with self.tx():
            self._x("UPDATE documents SET deleted=1 WHERE id=?", (doc_id,))
            self.retire_chunks(doc_id)

    def live_doc_ids(self, source: str) -> set[str]:
        rows = self._q("SELECT id FROM documents WHERE source=? AND deleted=0", (source,))
        return {str(r["id"]) for r in rows}

    def doc_id_for_uri(self, source: str, uri: str) -> str | None:
        rows = self._q("SELECT id FROM documents WHERE source=? AND uri=?", (source, uri))
        return str(rows[0]["id"]) if rows else None

    def deleted_doc_ids(self) -> set[str]:
        return {str(r["id"]) for r in self._q("SELECT id FROM documents WHERE deleted=1")}

    _CHUNK_SELECT = """
        SELECT c.rowid AS rowid, c.id, c.doc_id, c.ord, c.text, c.acl, c.status,
               d.title AS doc_title, d.uri AS doc_uri, d.connector, d.author,
               COALESCE(d.updated_at, d.created_at) AS doc_date
        FROM chunks c JOIN documents d ON d.id = c.doc_id
    """

    @staticmethod
    def _chunk(r: sqlite3.Row) -> Chunk:
        return Chunk(
            id=r["id"], doc_id=r["doc_id"], ord=r["ord"], text=r["text"],
            acl=json.loads(r["acl"]), status=ChunkStatus(r["status"]),
            doc_title=r["doc_title"], doc_uri=r["doc_uri"], connector=r["connector"],
            author=r["author"], doc_date=_parse_dt(r["doc_date"]),
        )

    def pending_chunks(self, limit: int) -> list[Chunk]:
        rows = self._q(
            self._CHUNK_SELECT + " WHERE c.status=? ORDER BY c.doc_id, c.ord LIMIT ?",
            (ChunkStatus.PENDING.value, limit),
        )
        return [self._chunk(r) for r in rows]

    def chunks_by_rowid(self, rowids: Sequence[int]) -> dict[int, Chunk]:
        if not rowids:
            return {}
        marks = ",".join("?" * len(rowids))
        rows = self._q(self._CHUNK_SELECT + f" WHERE c.rowid IN ({marks})", list(rowids))
        return {int(r["rowid"]): self._chunk(r) for r in rows}

    def chunk(self, chunk_id: str) -> Chunk | None:
        rows = self._q(self._CHUNK_SELECT + " WHERE c.id=?", (chunk_id,))
        return self._chunk(rows[0]) if rows else None

    def set_chunk_status(self, chunk_ids: Sequence[str], status: ChunkStatus) -> None:
        with self.tx():
            for cid in chunk_ids:
                self._x("UPDATE chunks SET status=? WHERE id=?", (status.value, cid))

    def chunk_vectors(self, status: ChunkStatus) -> tuple[list[int], list[list[str]], Vector]:
        rows = self._q(
            "SELECT rowid, acl, embedding FROM chunks WHERE status=? AND embedding IS NOT NULL",
            (status.value,),
        )
        return self._vectors(rows)

    def chunks_fts(self, match: str, limit: int, status: ChunkStatus) -> list[int]:
        rows = self._q(
            "SELECT f.rowid FROM chunks_fts f JOIN chunks c ON c.rowid=f.rowid "
            "WHERE chunks_fts MATCH ? AND c.status=? ORDER BY bm25(chunks_fts) LIMIT ?",
            (match, status.value, limit),
        )
        return [int(r["rowid"]) for r in rows]

    def count_chunks(self) -> dict[str, int]:
        rows = self._q("SELECT status, COUNT(*) AS n FROM chunks GROUP BY status")
        return {str(r["status"]): int(r["n"]) for r in rows}

    def count_documents(self) -> dict[str, int]:
        rows = self._q("SELECT deleted, COUNT(*) AS n FROM documents GROUP BY deleted")
        out = {"live": 0, "deleted": 0}
        for r in rows:
            out["deleted" if r["deleted"] else "live"] = int(r["n"])
        return out

    # -- cursors ----------------------------------------------------------------------------

    def get_cursor(self, source: str) -> str | None:
        rows = self._q("SELECT cursor FROM cursors WHERE source=?", (source,))
        return rows[0]["cursor"] if rows else None

    def set_cursor(self, source: str, cursor: str | None) -> None:
        self._x(
            "INSERT INTO cursors(source,cursor,updated_at) VALUES(?,?,?) "
            "ON CONFLICT(source) DO UPDATE SET cursor=excluded.cursor, "
            "updated_at=excluded.updated_at",
            (source, cursor, utcnow().isoformat()),
        )

    # -- units (mirror of the git store) ----------------------------------------------------

    def upsert_unit(self, unit: KnowledgeUnit, vector: Vector | None) -> None:
        data = unit.model_dump_json()
        with self.tx():
            rows = self._q("SELECT rowid FROM units WHERE id=?", (unit.id,))
            if rows:
                rowid = int(rows[0]["rowid"])
                self._x(
                    "UPDATE units SET kind=?,title=?,status=?,acl=?,topics=?,version=?,"
                    "updated_at=?,data=?,embedding=COALESCE(?,embedding) WHERE rowid=?",
                    (unit.kind.value, unit.title, unit.status.value,
                     json.dumps(sorted(unit.acl)), json.dumps(unit.topics), unit.version,
                     unit.updated_at.isoformat(), data,
                     to_blob(vector) if vector is not None else None, rowid),
                )
                self._x("DELETE FROM units_fts WHERE rowid=?", (rowid,))
            else:
                cur = self._x(
                    "INSERT INTO units(id,kind,title,status,acl,topics,version,updated_at,data,"
                    "embedding) VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (unit.id, unit.kind.value, unit.title, unit.status.value,
                     json.dumps(sorted(unit.acl)), json.dumps(unit.topics), unit.version,
                     unit.updated_at.isoformat(), data,
                     to_blob(vector) if vector is not None else None),
                )
                rowid = int(cur.lastrowid or 0)
            self._x(
                "INSERT INTO units_fts(rowid,title,body,topics) VALUES(?,?,?,?)",
                (rowid, unit.title, unit.body, " ".join(unit.topics)),
            )

    def unit(self, unit_id: str) -> KnowledgeUnit | None:
        rows = self._q("SELECT data FROM units WHERE id=?", (unit_id,))
        return KnowledgeUnit.model_validate_json(rows[0]["data"]) if rows else None

    def unit_vector(self, unit_id: str) -> Vector | None:
        rows = self._q("SELECT embedding FROM units WHERE id=?", (unit_id,))
        return from_blob(rows[0]["embedding"]) if rows and rows[0]["embedding"] else None

    def units(
        self,
        *,
        statuses: Sequence[UnitStatus] | None = (UnitStatus.ACTIVE,),
        kinds: Sequence[str] | None = None,
        topic: str | None = None,
    ) -> list[KnowledgeUnit]:
        sql = "SELECT data FROM units WHERE 1=1"
        params: list[Any] = []
        if statuses:
            sql += f" AND status IN ({','.join('?' * len(statuses))})"
            params += [s.value for s in statuses]
        if kinds:
            sql += f" AND kind IN ({','.join('?' * len(kinds))})"
            params += list(kinds)
        sql += " ORDER BY updated_at DESC"
        out = [KnowledgeUnit.model_validate_json(r["data"]) for r in self._q(sql, params)]
        if topic is not None:
            out = [u for u in out if topic in u.topics]
        return out

    def units_by_rowid(self, rowids: Sequence[int]) -> dict[int, KnowledgeUnit]:
        if not rowids:
            return {}
        marks = ",".join("?" * len(rowids))
        rows = self._q(f"SELECT rowid, data FROM units WHERE rowid IN ({marks})", list(rowids))  # noqa: S608
        return {int(r["rowid"]): KnowledgeUnit.model_validate_json(r["data"]) for r in rows}

    def unit_vectors(
        self, statuses: Sequence[UnitStatus], kinds: Sequence[str] | None = None
    ) -> tuple[list[int], list[list[str]], Vector]:
        sql = (
            "SELECT rowid, acl, embedding FROM units WHERE embedding IS NOT NULL "  # noqa: S608
            f"AND status IN ({','.join('?' * len(statuses))})"
        )
        params: list[Any] = [s.value for s in statuses]
        if kinds:
            sql += f" AND kind IN ({','.join('?' * len(kinds))})"
            params += list(kinds)
        return self._vectors(self._q(sql, params))

    def units_fts(
        self, match: str, limit: int, statuses: Sequence[UnitStatus],
        kinds: Sequence[str] | None = None,
    ) -> list[int]:
        sql = (
            "SELECT f.rowid FROM units_fts f JOIN units u ON u.rowid=f.rowid "  # noqa: S608
            f"WHERE units_fts MATCH ? AND u.status IN ({','.join('?' * len(statuses))})"
        )
        params: list[Any] = [match, *[s.value for s in statuses]]
        if kinds:
            sql += f" AND u.kind IN ({','.join('?' * len(kinds))})"
            params += list(kinds)
        sql += " ORDER BY bm25(units_fts) LIMIT ?"
        params.append(limit)
        return [int(r["rowid"]) for r in self._q(sql, params)]

    def count_units(self) -> dict[str, int]:
        rows = self._q("SELECT status, COUNT(*) AS n FROM units GROUP BY status")
        return {str(r["status"]): int(r["n"]) for r in rows}

    def count_units_by_kind(self) -> dict[str, int]:
        rows = self._q(
            "SELECT kind, COUNT(*) AS n FROM units WHERE status=? GROUP BY kind",
            (UnitStatus.ACTIVE.value,),
        )
        return {str(r["kind"]): int(r["n"]) for r in rows}

    def all_topics(self, limit: int = 60) -> list[str]:
        counts: dict[str, int] = {}
        for r in self._q("SELECT topics FROM units WHERE status=?", (UnitStatus.ACTIVE.value,)):
            for t in json.loads(r["topics"]):
                counts[t] = counts.get(t, 0) + 1
        return [t for t, _ in sorted(counts.items(), key=lambda kv: -kv[1])][:limit]

    def clear_units(self) -> None:
        with self.tx():
            self._x("DELETE FROM units")
            self._x("DELETE FROM units_fts")

    @staticmethod
    def _vectors(rows: list[sqlite3.Row]) -> tuple[list[int], list[list[str]], Vector]:
        if not rows:
            return [], [], np.zeros((0, 0), dtype=np.float32)
        ids = [int(r["rowid"]) for r in rows]
        acls = [json.loads(r["acl"]) for r in rows]
        mat = np.vstack([from_blob(r["embedding"]) for r in rows])
        return ids, acls, mat

    # -- signals ----------------------------------------------------------------------------

    def add_signal(self, s: Signal) -> None:
        self._x(
            "INSERT OR REPLACE INTO signals(id,kind,status,created_at,data) VALUES(?,?,?,?,?)",
            (s.id, s.kind.value, s.status.value, s.created_at.isoformat(), s.model_dump_json()),
        )

    def signals(self, status: SignalStatus | None = SignalStatus.OPEN) -> list[Signal]:
        if status is None:
            rows = self._q("SELECT data FROM signals ORDER BY created_at")
        else:
            rows = self._q(
                "SELECT data FROM signals WHERE status=? ORDER BY created_at", (status.value,)
            )
        return [Signal.model_validate_json(r["data"]) for r in rows]

    def set_signal_status(self, signal_id: str, status: SignalStatus) -> None:
        rows = self._q("SELECT data FROM signals WHERE id=?", (signal_id,))
        if not rows:
            return
        s = Signal.model_validate_json(rows[0]["data"])
        s.status = status
        self.add_signal(s)

    # -- changes ----------------------------------------------------------------------------

    def save_change(self, c: Change) -> None:
        self._x(
            "INSERT INTO changes(id,run_id,op,status,needs_review,created_at,data) "
            "VALUES(?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET status=excluded.status, "
            "needs_review=excluded.needs_review, data=excluded.data",
            (c.id, c.run_id, c.op.value, c.status.value, int(c.needs_review),
             c.created_at.isoformat(), c.model_dump_json()),
        )

    def change(self, change_id: str) -> Change | None:
        rows = self._q("SELECT data FROM changes WHERE id=?", (change_id,))
        return Change.model_validate_json(rows[0]["data"]) if rows else None

    def changes(
        self, *, status: ChangeStatus | None = None, run_id: str | None = None
    ) -> list[Change]:
        sql = "SELECT data FROM changes WHERE 1=1"
        params: list[Any] = []
        if status is not None:
            sql += " AND status=?"
            params.append(status.value)
        if run_id is not None:
            sql += " AND run_id=?"
            params.append(run_id)
        sql += " ORDER BY created_at"
        return [Change.model_validate_json(r["data"]) for r in self._q(sql, params)]

    def dependents(self, change_id: str) -> list[Change]:
        return [
            c for c in self.changes(status=ChangeStatus.PENDING) if c.depends_on == change_id
        ]

    # -- runs -------------------------------------------------------------------------------

    def start_run(self, run_id: str) -> None:
        self._x(
            "INSERT INTO runs(id,started_at,status,stats) VALUES(?,?,?,?)",
            (run_id, utcnow().isoformat(), "running", "{}"),
        )

    def interrupt_runs(self) -> int:
        """Mark runs still recorded as running as interrupted: their process ended (a restart,
        a crash, a shutdown) before they could finish. Call only while holding the factory
        lock, so no live run is touched."""
        cur = self._x("UPDATE runs SET status='interrupted', finished_at=? WHERE status='running'",
                      (utcnow().isoformat(),))
        return cur.rowcount

    def finish_run(self, run_id: str, status: str, stats: dict[str, Any]) -> None:
        self._x(
            "UPDATE runs SET finished_at=?, status=?, stats=? WHERE id=?",
            (utcnow().isoformat(), status, json.dumps(stats, default=str), run_id),
        )

    def runs(self, limit: int = 20) -> list[dict[str, Any]]:
        rows = self._q("SELECT * FROM runs ORDER BY started_at DESC LIMIT ?", (limit,))
        return [
            {**dict(r), "stats": json.loads(r["stats"])} for r in rows
        ]

    # -- LLM cache & usage ------------------------------------------------------------------

    def cache_get(self, key: str) -> str | None:
        rows = self._q("SELECT response FROM llm_cache WHERE key=?", (key,))
        return str(rows[0]["response"]) if rows else None

    def cache_put(self, key: str, model: str, response: str) -> None:
        self._x(
            "INSERT OR REPLACE INTO llm_cache(key,model,response,created_at) VALUES(?,?,?,?)",
            (key, model, response, utcnow().isoformat()),
        )

    def log_usage(
        self, model: str, purpose: str, prompt_tokens: int | None,
        completion_tokens: int | None, latency_ms: int | None, cached: bool,
    ) -> None:
        self._x(
            "INSERT INTO llm_usage(ts,model,purpose,prompt_tokens,completion_tokens,latency_ms,"
            "cached) VALUES(?,?,?,?,?,?,?)",
            (utcnow().isoformat(), model, purpose, prompt_tokens, completion_tokens,
             latency_ms, int(cached)),
        )

    def usage_summary(self) -> list[dict[str, Any]]:
        rows = self._q(
            "SELECT purpose, COUNT(*) AS calls, SUM(cached) AS cached, "
            "SUM(COALESCE(prompt_tokens,0)) AS prompt_tokens, "
            "SUM(COALESCE(completion_tokens,0)) AS completion_tokens, "
            "AVG(latency_ms) AS avg_latency_ms FROM llm_usage GROUP BY purpose ORDER BY calls DESC"
        )
        return [dict(r) for r in rows]

    # -- answers ----------------------------------------------------------------------------

    def log_answer(
        self, question: str, used_brief: bool, n_context: int, n_citations: int,
        prompt_tokens: int | None, completion_tokens: int | None, latency_ms: int,
        answered: bool, caller: str = "anonymous", units: Sequence[str] = (),
    ) -> None:
        self._x(
            "INSERT INTO answers(ts,question,used_brief,n_context,n_citations,prompt_tokens,"
            "completion_tokens,latency_ms,answered,caller,units) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (utcnow().isoformat(), question, int(used_brief), n_context, n_citations,
             prompt_tokens, completion_tokens, latency_ms, int(answered), caller,
             json.dumps(list(units))),
        )

    def questions(self, since: datetime | None = None, limit: int = 500
                  ) -> list[dict[str, Any]]:
        """Recent questions, newest first, with the units their answers cited."""
        rows = self._q("SELECT ts, question, caller, answered, used_brief, units FROM answers "
                       "WHERE ts >= ? ORDER BY ts DESC LIMIT ?",
                       ((since.isoformat() if since else ""), limit))
        return [{**dict(r), "units": json.loads(r["units"] or "[]")} for r in rows]

    # -- sign-in: OAuth clients, pending sign-ins, codes and tokens (secrets hashed) ---------

    def oauth_put(self, kind: str, key: str, data: dict[str, Any],
                  expires: float | None = None) -> None:
        self._x("INSERT OR REPLACE INTO oauth(kind,key,data,expires) VALUES(?,?,?,?)",
                (kind, key, json.dumps(data, default=str), expires))

    def oauth_get(self, kind: str, key: str, now: float | None = None) -> dict[str, Any] | None:
        rows = self._q("SELECT data, expires FROM oauth WHERE kind=? AND key=?", (kind, key))
        if not rows:
            return None
        exp = rows[0]["expires"]
        if exp is not None and now is not None and float(exp) < now:
            return None
        out: dict[str, Any] = json.loads(rows[0]["data"])
        return out

    def oauth_delete(self, kind: str, key: str) -> None:
        self._x("DELETE FROM oauth WHERE kind=? AND key=?", (kind, key))

    def oauth_delete_where(self, kind: str, field: str, value: str) -> int:
        if not field.isidentifier():
            raise ValueError(f"bad field {field!r}")
        cur = self._x("DELETE FROM oauth WHERE kind=? AND json_extract(data, ?)=?",
                      (kind, f"$.{field}", value))
        return int(cur.rowcount or 0)

    def oauth_purge(self, now: float) -> None:
        self._x("DELETE FROM oauth WHERE expires IS NOT NULL AND expires < ?", (now,))

    def oauth_list(self, kind: str) -> list[dict[str, Any]]:
        return [json.loads(r["data"]) for r in self._q("SELECT data FROM oauth WHERE kind=?",
                                                       (kind,))]

    # -- demand: what agents and people actually use ----------------------------------------

    def log_hits(self, caller: str, unit_ids: Sequence[str], how: str) -> None:
        if not unit_ids:
            return
        ts = utcnow().isoformat()
        with self.tx():
            for uid in dict.fromkeys(unit_ids):
                self._x("INSERT INTO hits(ts,caller,unit_id,how) VALUES(?,?,?,?)",
                        (ts, caller, uid, how))

    def demand(self, since: datetime | None = None) -> dict[str, float]:
        """Unit id -> weighted use since ``since`` (cited > fetched > in a brief > found)."""
        out: dict[str, float] = {}
        for r in self._q("SELECT unit_id, how, COUNT(*) AS n FROM hits WHERE ts >= ? "
                         "GROUP BY unit_id, how", ((since.isoformat() if since else ""),)):
            out[str(r["unit_id"])] = (out.get(str(r["unit_id"]), 0.0)
                                      + HIT_WEIGHTS.get(str(r["how"]), 1.0) * int(r["n"]))
        return out

    # -- agent activity ---------------------------------------------------------------------

    def log_call(self, caller: str, action: str) -> None:
        self._x("INSERT INTO calls(ts,caller,action) VALUES(?,?,?)",
                (utcnow().isoformat(), caller, action))

    def activity(self, since: datetime | None = None) -> list[dict[str, Any]]:
        """Per caller: tool calls by action, questions asked and answered, flags filed, and
        when it was last seen. Question text is not returned."""
        floor = since.isoformat() if since else ""
        out: dict[str, dict[str, Any]] = {}

        def row(name: str) -> dict[str, Any]:
            return out.setdefault(name, {"name": name, "calls": 0, "actions": {},
                                         "questions": 0, "answered": 0, "flags": 0,
                                         "unanswered": 0, "last_seen": None})

        def seen(r: dict[str, Any], ts: str) -> None:
            if r["last_seen"] is None or ts > r["last_seen"]:
                r["last_seen"] = ts

        for r in self._q("SELECT caller, action, COUNT(*) AS n, MAX(ts) AS last FROM calls "
                         "WHERE ts >= ? GROUP BY caller, action", (floor,)):
            d = row(str(r["caller"]))
            d["calls"] += int(r["n"])
            d["actions"][str(r["action"])] = int(r["n"])
            seen(d, str(r["last"]))
        for r in self._q("SELECT caller, COUNT(*) AS n, SUM(answered) AS ok, MAX(ts) AS last "
                         "FROM answers WHERE ts >= ? GROUP BY caller", (floor,)):
            d = row(str(r["caller"]))
            d["questions"], d["answered"] = int(r["n"]), int(r["ok"] or 0)
            seen(d, str(r["last"]))
        for r in self._q("SELECT json_extract(data, '$.reporter') AS reporter, kind, "
                         "COUNT(*) AS n, MAX(created_at) AS last FROM signals "
                         "WHERE created_at >= ? GROUP BY reporter, kind", (floor,)):
            d = row(str(r["reporter"]))
            key = "unanswered" if r["kind"] == "unanswered" else "flags"
            d[key] += int(r["n"])
            seen(d, str(r["last"]))
        return sorted(out.values(), key=lambda d: d["last_seen"] or "", reverse=True)

    def answer_summary(self, since: datetime | None = None) -> dict[str, Any]:
        rows = self._q(
            "SELECT COUNT(*) AS n, AVG(answered) AS answered_rate, "
            "AVG(latency_ms) AS avg_latency_ms, AVG(prompt_tokens) AS avg_prompt_tokens, "
            "AVG(used_brief) AS brief_rate FROM answers WHERE ts >= ?",
            ((since.isoformat() if since else ""),),
        )
        return dict(rows[0]) if rows else {}

    # -- probes -----------------------------------------------------------------------------

    def probe_for(self, unit_id: str) -> dict[str, Any] | None:
        rows = self._q(
            "SELECT * FROM probes WHERE unit_id=? AND active=1 ORDER BY created_at DESC LIMIT 1",
            (unit_id,),
        )
        return dict(rows[0]) if rows else None

    def add_probe(
        self, probe_id: str, unit_id: str, version: int, question: str, answer: str
    ) -> None:
        with self.tx():
            self._x("UPDATE probes SET active=0 WHERE unit_id=?", (unit_id,))
            self._x(
                "INSERT INTO probes(id,unit_id,unit_version,question,answer,created_at,active) "
                "VALUES(?,?,?,?,?,?,1)",
                (probe_id, unit_id, version, question, answer, utcnow().isoformat()),
            )

    def deactivate_probes(self, unit_id: str) -> None:
        self._x("UPDATE probes SET active=0 WHERE unit_id=?", (unit_id,))

    def active_probes(self) -> list[dict[str, Any]]:
        return [dict(r) for r in self._q("SELECT * FROM probes WHERE active=1")]

    def last_probe_result(self, probe_id: str) -> bool | None:
        rows = self._q(
            "SELECT passed FROM probe_results WHERE probe_id=? ORDER BY ts DESC LIMIT 1",
            (probe_id,),
        )
        return bool(rows[0]["passed"]) if rows else None

    def add_probe_result(self, run_id: str, probe_id: str, passed: bool, detail: str) -> None:
        self._x(
            "INSERT INTO probe_results(run_id,probe_id,passed,ts,detail) VALUES(?,?,?,?,?)",
            (run_id, probe_id, int(passed), utcnow().isoformat(), detail),
        )

    # -- evals ------------------------------------------------------------------------------

    def add_eval_run(self, kind: str, stats: dict[str, Any]) -> None:
        self._x(
            "INSERT INTO eval_runs(ts,kind,stats) VALUES(?,?,?)",
            (utcnow().isoformat(), kind, json.dumps(stats, default=str)),
        )

    def eval_runs(self, kind: str | None = None, limit: int = 20) -> list[dict[str, Any]]:
        if kind:
            rows = self._q(
                "SELECT * FROM eval_runs WHERE kind=? ORDER BY ts DESC LIMIT ?", (kind, limit)
            )
        else:
            rows = self._q("SELECT * FROM eval_runs ORDER BY ts DESC LIMIT ?", (limit,))
        return [{**dict(r), "stats": json.loads(r["stats"])} for r in rows]

    def freshness_hours(self) -> float | None:
        """Median hours from a document's ingestion to the creation of a unit citing it."""
        ingested = {
            str(r["id"]): _parse_dt(r["ingested_at"])
            for r in self._q("SELECT id, ingested_at FROM documents")
        }
        lags: list[float] = []
        for u in self.units(statuses=None):
            if u.kind == "brief":
                continue
            for s in u.sources:
                t = ingested.get(s.doc_id or "")
                if t is not None:
                    lags.append(max(0.0, (u.created_at - t).total_seconds() / 3600))
                    break
        if not lags:
            return None
        return float(np.median(lags))
