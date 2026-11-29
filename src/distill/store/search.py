"""Hybrid retrieval over units and the buffer: BM25 (FTS5) and vectors, fused by RRF.

Access control is applied to both rankings *before* fusion and truncation, so a caller's
top-k is drawn only from what they may read -- filtering afterwards would let invisible
material crowd visible material out of the results.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np

from ..model import Chunk, ChunkStatus, KnowledgeUnit, UnitStatus
from ..wake.acl import visible
from ..wake.embed import Embedder
from ..wake.traces import TRACE_CONNECTOR
from .index import Index

RRF_K = 60
_WORD = re.compile(r"\w+", re.UNICODE)


def fts_query(text: str) -> str | None:
    """Turn free text into an FTS5 OR-query of quoted terms (no operator injection)."""
    words = [w for w in _WORD.findall(text.lower()) if len(w) > 1]
    if not words:
        return None
    seen: list[str] = []
    for w in words:
        if w not in seen:
            seen.append(w)
    return " OR ".join(f'"{w}"' for w in seen[:32])


@dataclass
class UnitHit:
    unit: KnowledgeUnit
    score: float
    similarity: float


@dataclass
class ChunkHit:
    chunk: Chunk
    score: float
    similarity: float


def _rrf(rankings: Sequence[Sequence[int]]) -> dict[int, float]:
    scores: dict[int, float] = {}
    for ranking in rankings:
        for rank, rid in enumerate(ranking):
            scores[rid] = scores.get(rid, 0.0) + 1.0 / (RRF_K + rank + 1)
    return scores


def _vector_rank(
    ids: list[int], acls: list[list[str]], scores: np.ndarray, groups: Sequence[str],
    pool: int, min_similarity: float,
) -> tuple[list[int], dict[int, float]]:
    """Visible rows by descending similarity, dropping those far below the best match.

    A vector ranking always ranks *everything*, so without a floor the least related unit in
    the store still earns an RRF score. The floor is relative (60% of the best visible
    match) because similarity scales differ wildly between embedding models."""
    rank: list[int] = []
    sims: dict[int, float] = {}
    best: float | None = None
    for i in np.argsort(-scores):
        if not visible(acls[i], groups):
            continue
        sim = float(scores[i])
        if best is None:
            best = sim
        if sim < min_similarity or sim < best * 0.6:
            break
        rank.append(ids[i])
        sims[ids[i]] = sim
        if len(rank) >= pool:
            break
    return rank, sims


def search_units(
    index: Index,
    embedder: Embedder,
    query: str,
    groups: Sequence[str],
    *,
    k: int = 8,
    kinds: Sequence[str] | None = None,
    statuses: Sequence[UnitStatus] = (UnitStatus.ACTIVE,),
    min_similarity: float = 0.1,
) -> list[UnitHit]:
    pool = max(50, k * 5)
    qv = embedder.embed_query(query)
    ids, acls, mat = index.unit_vectors(statuses, kinds)
    sims: dict[int, float] = {}
    vec_rank: list[int] = []
    if ids and mat.shape[1] == qv.shape[0]:
        vec_rank, sims = _vector_rank(ids, acls, mat @ qv, groups, pool, min_similarity)
    lex_rank: list[int] = []
    match = fts_query(query)
    if match:
        allowed = {rid for rid, acl in zip(ids, acls, strict=True) if visible(acl, groups)}
        lex_rank = [r for r in index.units_fts(match, pool, statuses, kinds) if r in allowed]
    fused = _rrf([vec_rank, lex_rank])
    top = sorted(fused, key=lambda r: -fused[r])[:k]
    units = index.units_by_rowid(top)
    return [
        UnitHit(unit=units[r], score=fused[r], similarity=sims.get(r, 0.0))
        for r in top
        if r in units
    ]


def search_chunks(
    index: Index,
    embedder: Embedder,
    query: str,
    groups: Sequence[str],
    *,
    k: int = 6,
    status: ChunkStatus = ChunkStatus.PENDING,
    min_similarity: float = 0.1,
) -> list[ChunkHit]:
    pool = max(50, k * 5)
    qv = embedder.embed_query(query)
    ids, acls, mat = index.chunk_vectors(status)
    sims: dict[int, float] = {}
    vec_rank: list[int] = []
    if ids and mat.shape[1] == qv.shape[0]:
        vec_rank, sims = _vector_rank(ids, acls, mat @ qv, groups, pool, min_similarity)
    lex_rank: list[int] = []
    match = fts_query(query)
    if match:
        allowed = {rid for rid, acl in zip(ids, acls, strict=True) if visible(acl, groups)}
        lex_rank = [r for r in index.chunks_fts(match, pool, status) if r in allowed]
    fused = _rrf([vec_rank, lex_rank])
    ranked = sorted(fused, key=lambda r: -fused[r])[: k * 3]
    chunks = index.chunks_by_rowid(ranked)
    # Agent transcripts are material for the curator only: never served raw to anyone.
    top = [r for r in ranked if r in chunks and chunks[r].connector != TRACE_CONNECTOR][:k]
    return [ChunkHit(chunk=chunks[r], score=fused[r], similarity=sims.get(r, 0.0))
            for r in top]
