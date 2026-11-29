"""Embeddings.

``fastembed`` runs a small ONNX sentence model locally (no API, works on Windows). When it is
not installed, a feature-hashing embedder stands in: deterministic, dependency-free and good
at lexical overlap, weaker at paraphrase. Both return L2-normalized float32 rows, so cosine
similarity is a dot product.

The embedder's name is recorded in the index. Vectors from different embedders are not
comparable, so switching requires ``distill reindex``.
"""

from __future__ import annotations

import hashlib
import itertools
import math
import re
from collections.abc import Sequence
from typing import Any, Protocol

import httpx
import numpy as np
import numpy.typing as npt
import structlog

from ..config import EmbeddingConfig
from ..errors import DistillError


class EmbeddingError(DistillError):
    """The embedding server failed or could not be reached."""

log = structlog.get_logger(__name__)

Matrix = npt.NDArray[np.float32]


class Embedder(Protocol):
    name: str

    def embed(self, texts: Sequence[str]) -> Matrix: ...

    def embed_query(self, text: str) -> npt.NDArray[np.float32]: ...


def _normalize(m: Matrix) -> Matrix:
    norms = np.linalg.norm(m, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    out: Matrix = (m / norms).astype(np.float32)
    return out


_TOKEN = re.compile(r"[a-z0-9]+(?:[.'][a-z0-9]+)*")
_STOP = frozenset(
    "a an and are as at be by for from has have in is it its of on or that the this to was "
    "were will with we you our your they their i he she".split()
)


class HashEmbedder:
    def __init__(self, dim: int = 768) -> None:
        self.dim = dim
        self.name = f"hash-{dim}"

    def _features(self, text: str) -> list[str]:
        toks = [t for t in _TOKEN.findall(text.lower()) if t not in _STOP]
        stems = [t[:6] for t in toks]
        return stems + [f"{a}_{b}" for a, b in itertools.pairwise(stems)]

    def _vec(self, text: str) -> npt.NDArray[np.float32]:
        v = np.zeros(self.dim, dtype=np.float32)
        counts: dict[str, int] = {}
        for f in self._features(text):
            counts[f] = counts.get(f, 0) + 1
        for f, c in counts.items():
            h = int.from_bytes(hashlib.blake2b(f.encode(), digest_size=8).digest(), "little")
            sign = 1.0 if (h >> 63) & 1 else -1.0
            v[h % self.dim] += sign * (1.0 + math.log(c))
        return v

    def embed(self, texts: Sequence[str]) -> Matrix:
        if not texts:
            return np.zeros((0, self.dim), dtype=np.float32)
        return _normalize(np.vstack([self._vec(t) for t in texts]))

    def embed_query(self, text: str) -> npt.NDArray[np.float32]:
        row: npt.NDArray[np.float32] = self.embed([text])[0]
        return row


class FastEmbedder:
    def __init__(self, model: str) -> None:
        from fastembed import TextEmbedding

        self._model: Any = TextEmbedding(model_name=model)
        self.name = f"fastembed:{model}"

    def embed(self, texts: Sequence[str]) -> Matrix:
        if not texts:
            return np.zeros((0, 0), dtype=np.float32)
        rows = list(self._model.embed(list(texts)))
        return _normalize(np.vstack(rows).astype(np.float32))

    def embed_query(self, text: str) -> npt.NDArray[np.float32]:
        rows = list(self._model.query_embed([text]))
        row: npt.NDArray[np.float32] = _normalize(np.vstack(rows).astype(np.float32))[0]
        return row


class ApiEmbedder:
    """Any OpenAI-compatible ``/embeddings`` endpoint: OpenAI, Ollama (``/v1``), vLLM, LM
    Studio, Text Embeddings Inference, LiteLLM, Gemini's compatible endpoint..."""

    def __init__(self, cfg: EmbeddingConfig, transport: httpx.BaseTransport | None = None
                 ) -> None:
        self.cfg = cfg
        headers = {"Content-Type": "application/json"}
        key = cfg.api_key()
        if key:
            headers["Authorization"] = f"Bearer {key}"
        self.client = httpx.Client(base_url=cfg.base_url.rstrip("/"), headers=headers,
                                   timeout=120.0, transport=transport)
        # Vectors are only comparable within one model (and one prefix convention).
        self.name = f"api:{cfg.model}" + (f"|q={cfg.query_prefix}" if cfg.query_prefix else "")

    def _call(self, texts: list[str]) -> Matrix:
        rows: list[list[float]] = []
        for i in range(0, len(texts), self.cfg.batch_size):
            batch = texts[i : i + self.cfg.batch_size]
            try:
                r = self.client.post("/embeddings", json={"model": self.cfg.model, "input": batch})
            except httpx.HTTPError as e:
                raise EmbeddingError(f"embedding server {self.cfg.base_url}: {e}") from e
            if r.status_code >= 400:
                raise EmbeddingError(f"embedding server error {r.status_code}: {r.text[:300]}")
            data = sorted(r.json()["data"], key=lambda d: d.get("index", 0))
            rows += [d["embedding"] for d in data]
        return _normalize(np.asarray(rows, dtype=np.float32))

    def embed(self, texts: Sequence[str]) -> Matrix:
        if not texts:
            return np.zeros((0, 0), dtype=np.float32)
        return self._call([self.cfg.document_prefix + t for t in texts])

    def embed_query(self, text: str) -> npt.NDArray[np.float32]:
        row: npt.NDArray[np.float32] = self._call([self.cfg.query_prefix + text])[0]
        return row


def make_embedder(cfg: EmbeddingConfig) -> Embedder:
    if cfg.provider == "hash":
        return HashEmbedder()
    if cfg.provider == "api":
        return ApiEmbedder(cfg)
    try:
        return FastEmbedder(cfg.model)
    except ImportError:
        if cfg.provider == "fastembed":
            raise
        log.warning("fastembed not installed; using the hashing embedder "
                    "(pip install distill[embed])")
        return HashEmbedder()
