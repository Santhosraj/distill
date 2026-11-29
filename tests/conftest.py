from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from distill.app import App, open_app
from distill.fixtures.demo import ACME_SCRIPT, write_demo
from distill.testing import ScriptedLLM
from distill.wake.embed import HashEmbedder


@pytest.fixture
def acme_dir(tmp_path: Path) -> Path:
    return write_demo(tmp_path / "acme", embedding="hash")


@pytest.fixture
def llm() -> ScriptedLLM:
    return ScriptedLLM(ACME_SCRIPT)


@pytest.fixture
def app(acme_dir: Path, llm: ScriptedLLM) -> Iterator[App]:
    a = open_app(config_path=acme_dir / "distill.yaml", llm=llm, embedder=HashEmbedder())
    yield a
    a.close()
