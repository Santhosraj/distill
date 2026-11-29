"""The application context: config, index, knowledge store, embedder and LLM, opened once."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import structlog

from .config import DistillConfig, load_config
from .errors import ConfigError
from .llm import LLM, OpenAICompatLLM
from .model import KnowledgeUnit
from .store.git_store import GitStore
from .store.index import Index
from .store.keys import KeyStore
from .wake.embed import Embedder, make_embedder

log = structlog.get_logger(__name__)


@dataclass
class App:
    cfg: DistillConfig
    index: Index
    store: GitStore
    embedder: Embedder
    _llm: LLM | None = field(default=None)

    @property
    def llm(self) -> LLM:
        if self._llm is None:
            self._llm = OpenAICompatLLM(self.cfg.llm, self.index)
        return self._llm

    @property
    def keys(self) -> KeyStore:
        return KeyStore(self.cfg.data_path / "keys.json")

    def save_unit(self, unit: KnowledgeUnit) -> Path:
        """Write a unit to the canonical store and mirror it into the index."""
        path = self.store.write(unit)
        self.index.upsert_unit(unit, self.embedder.embed([unit.embed_text()])[0])
        return path

    def close(self) -> None:
        self.index.close()


def open_app(
    cfg: DistillConfig | None = None,
    *,
    config_path: Path | None = None,
    llm: LLM | None = None,
    embedder: Embedder | None = None,
) -> App:
    cfg = cfg or load_config(config_path)
    cfg.data_path.mkdir(parents=True, exist_ok=True)
    index = Index(cfg.db_path)
    store = GitStore(cfg.knowledge_path)
    store.init()
    emb = embedder or make_embedder(cfg.embedding)
    recorded = index.get_meta("embedder")
    if recorded is None:
        index.set_meta("embedder", emb.name)
    elif recorded != emb.name:
        index.close()
        raise ConfigError(
            f"the index was built with embedder {recorded!r} but {emb.name!r} is configured. "
            "Run `distill reindex` to rebuild vectors with the new embedder."
        )
    return App(cfg=cfg, index=index, store=store, embedder=emb, _llm=llm)
