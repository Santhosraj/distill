"""The knowledge store keeps committing: through changes that touch thousands of units, and
after a git process was killed and left its index lock behind."""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from distill.model import Kind, KnowledgeUnit
from distill.store.git_store import GitStore


def _store(tmp_path: Path) -> GitStore:
    store = GitStore(tmp_path / "knowledge")
    store.init()
    if not store.versioned:
        pytest.skip("git is not installed")
    return store


def _unit(i: int) -> KnowledgeUnit:
    return KnowledgeUnit(id=f"ku_{i:012d}", kind=Kind.FACT, title=f"Unit {i}", body="Body.",
                         topics=["topic"])


def test_a_commit_touching_thousands_of_units_fits_the_command_line(tmp_path: Path) -> None:
    """~2,500 paths are ~55,000 characters, past Windows' 32,767-character command line."""
    store = _store(tmp_path)
    paths = [store.write(_unit(i)) for i in range(2500)]
    assert store.commit("Tidy topics", paths)
    assert store._run("status", "--porcelain").strip() == ""
    assert store.log(1)[0].endswith("Tidy topics")


def test_a_stale_index_lock_is_cleared_but_a_live_one_is_respected(tmp_path: Path) -> None:
    store = _store(tmp_path)
    path = store.write(_unit(1))
    lock = store.root / ".git" / "index.lock"
    lock.touch()
    with pytest.raises(RuntimeError, match=r"index\.lock"):
        store.commit("while another git command runs", [path])
    assert lock.exists(), "a fresh lock may belong to a live git command"

    an_hour_ago = time.time() - 3600
    os.utime(lock, (an_hour_ago, an_hour_ago))   # left by a git process that was killed
    assert store.commit("after the crash", [path])
    assert not lock.exists()
