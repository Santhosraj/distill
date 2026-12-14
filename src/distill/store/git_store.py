"""The canonical knowledge store: one Markdown file per unit, in a git repository.

Files are ``<kind>/<id>.md``: YAML front matter for the unit's fields, then its body. A
superseded or archived unit stays on disk with its status changed, so the history of what
the organization believed, and when, is readable without git -- and git adds who approved
each change and why.

git is optional. Without it on PATH the store still works; it just isn't versioned.
"""

from __future__ import annotations

import shutil
import subprocess
import threading
import time
from collections.abc import Iterator, Sequence
from pathlib import Path

import structlog
import yaml

from ..model import KnowledgeUnit

log = structlog.get_logger(__name__)

_README = """# Knowledge store

Maintained by distill. One Markdown file per knowledge unit, grouped by kind. Edit units
through `distill review` or the web app rather than by hand: the index mirrors these files
and is rebuilt from them with `distill reindex`.
"""


_ARGS_BUDGET = 8000
"""Characters of paths per ``git add``. Windows caps a whole command line at 32,767, so a
change touching thousands of units is added in several calls."""

STALE_LOCK_S = 300
"""A ``.git/index.lock`` older than this is left over from a git process that was killed:
distill's own git calls take milliseconds and are serialized (this store's lock within the
process, the factory lock across processes)."""


class GitStore:
    def __init__(self, root: Path) -> None:
        self.root = root
        self._git = shutil.which("git")
        # The curator commits from the automation thread while people commit their edits
        # from request threads; git's own index lock would fail one of them.
        self._lock = threading.RLock()

    @property
    def versioned(self) -> bool:
        return self._git is not None and (self.root / ".git").exists()

    def init(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        readme = self.root / "README.md"
        if not readme.exists():
            readme.write_text(_README, encoding="utf-8")
        if self._git is None:
            log.warning("git not found; the knowledge store will not be versioned")
            return
        if not (self.root / ".git").exists():
            self._run("init", "-q")
            # Identity is repo-local so distill never touches the user's global git config.
            self._run("config", "user.name", "distill curator")
            self._run("config", "user.email", "curator@distill.local")
            self._run("add", "README.md")
            self._run("commit", "-q", "-m", "Initialize knowledge store")

    def path_for(self, unit: KnowledgeUnit) -> Path:
        return self.root / unit.kind.value / f"{unit.id}.md"

    def write(self, unit: KnowledgeUnit) -> Path:
        path = self.path_for(unit)
        path.parent.mkdir(parents=True, exist_ok=True)
        meta = unit.model_dump(mode="json", exclude={"body"})
        front = yaml.safe_dump(meta, sort_keys=False, allow_unicode=True, width=100)
        path.write_text(f"---\n{front}---\n\n{unit.body.strip()}\n", encoding="utf-8")
        return path

    @staticmethod
    def read(path: Path) -> KnowledgeUnit:
        text = path.read_text(encoding="utf-8")
        if not text.startswith("---\n"):
            raise ValueError(f"{path} has no front matter")
        _, front, body = text.split("---\n", 2)
        meta = yaml.safe_load(front) or {}
        meta["body"] = body.strip()
        return KnowledgeUnit.model_validate(meta)

    def iter_units(self) -> Iterator[KnowledgeUnit]:
        for path in sorted(self.root.glob("*/*.md")):
            yield self.read(path)

    def commit(self, message: str, paths: Sequence[Path] | None = None) -> str | None:
        if not self.versioned:
            return None
        with self._lock:
            self._clear_stale_lock()
            if paths:
                batch: list[str] = []
                size = 0
                for rel in (str(p.relative_to(self.root)) for p in paths):
                    if batch and size + len(rel) + 1 > _ARGS_BUDGET:
                        self._run("add", "--", *batch)
                        batch, size = [], 0
                    batch.append(rel)
                    size += len(rel) + 1
                self._run("add", "--", *batch)
            else:
                self._run("add", "-A")
            if not self._run("diff", "--cached", "--name-only").strip():
                return None
            self._run("commit", "-q", "-m", message)
            return self._run("rev-parse", "--short", "HEAD").strip()

    def _clear_stale_lock(self) -> None:
        """Remove an index lock a killed git process left behind. Left in place, it fails
        every later commit, so nothing the curator or a reviewer does is versioned."""
        lock = self.root / ".git" / "index.lock"
        try:
            age = time.time() - lock.stat().st_mtime
        except FileNotFoundError:
            return
        if age < STALE_LOCK_S:
            return            # possibly a live git command (someone working in the repo)
        log.warning("removing a stale git index lock", path=str(lock), age_s=int(age))
        lock.unlink(missing_ok=True)

    def log(self, limit: int = 20) -> list[str]:
        if not self.versioned:
            return []
        out = self._run("log", f"-{limit}", "--pretty=format:%h %ad %s", "--date=short")
        return [line for line in out.splitlines() if line]

    def history(self, unit: KnowledgeUnit, limit: int = 50) -> list[dict[str, str]]:
        """Commits that touched a unit's file, newest first: every version, approval and
        verification it went through."""
        if not self.versioned:
            return []
        rel = self.path_for(unit).relative_to(self.root).as_posix()
        out = self._run("log", f"-{limit}", "--pretty=format:%h%x09%aI%x09%s", "--", rel)
        rows = []
        for line in out.splitlines():
            sha, when, subject = [*line.split("\t", 2), "", ""][:3]
            rows.append({"commit": sha, "date": when[:10], "at": when, "message": subject})
        return rows

    def _run(self, *args: str) -> str:
        if self._git is None:
            raise RuntimeError("git is not available")
        proc = subprocess.run(  # noqa: S603 -- fixed git executable, arguments built here
            [self._git, *args], cwd=self.root, capture_output=True, text=True,
            encoding="utf-8", check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"git {' '.join(args)} failed: {proc.stderr.strip()}")
        return proc.stdout
