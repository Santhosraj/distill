"""The factory running itself.

``distill serve`` starts an :class:`Automation`: a background thread that pulls every source
every few minutes and runs the curator nightly -- or sooner, when enough new material has
piled up in the buffer or agents have filed enough corrections. Nobody runs commands.

What a person still decides is exactly what the review gate holds back (SUPERSEDE,
CONTRADICT, ARCHIVE, low confidence, configured kinds, anything during a retention
regression). When such work appears, or the factory itself has a problem -- a source that
fails, a model server that is down -- the automation posts to a webhook so a person hears
about it instead of having to look.

Only one ingest or sleep runs at a time per data folder, across processes: the automation
and a ``distill sleep`` typed at a terminal take the same file lock.
"""

from __future__ import annotations

import os
import sys
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import IO, Any

import httpx
import structlog

from .app import App
from .config import AutoConfig
from .errors import DistillError
from .model import ChangeStatus, Op, SignalKind, SignalStatus, utcnow

log = structlog.get_logger(__name__)

LOCK_FILE = "factory.lock"
_BUSY_KEY = "factory_busy"


class FactoryBusy(DistillError):
    """Another ingest or sleep holds the factory lock."""


def _try_lock(f: IO[str]) -> bool:
    if sys.platform == "win32":
        import msvcrt

        try:
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            return True
        except OSError:
            return False
    else:
        import fcntl

        try:
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            return False


def _unlock(f: IO[str]) -> None:
    if sys.platform == "win32":
        import msvcrt

        f.seek(0)
        msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(f.fileno(), fcntl.LOCK_UN)


@contextmanager
def factory_lock(app: App, what: str) -> Iterator[None]:
    """Hold the data folder's ingest/sleep lock, or raise :class:`FactoryBusy`. The operating
    system releases it if the process dies, so a crash never leaves the factory stuck."""
    path = app.cfg.data_path / LOCK_FILE
    f = open(path, "a+", encoding="utf-8")  # noqa: SIM115 -- held for the with-block
    try:
        if not _try_lock(f):
            holder = app.index.get_meta(_BUSY_KEY) or "another process"
            raise FactoryBusy(f"the factory is busy ({holder}); try again when it finishes")
        app.index.set_meta(_BUSY_KEY, f"{what} since {utcnow():%Y-%m-%d %H:%M} UTC, "
                                      f"pid {os.getpid()}")
        try:
            yield
        finally:
            app.index.set_meta(_BUSY_KEY, None)
            _unlock(f)
    finally:
        f.close()


# -- deciding what to do -------------------------------------------------------------------

@dataclass
class FactoryState:
    now: datetime
    last_ingest: datetime | None
    last_sleep: datetime | None
    """Start of the last sleep, whether it succeeded or not."""
    pending_chunks: int
    open_fixes: int
    """Open flags that carry a suggested correction."""
    has_units: bool
    last_sleep_failed: bool = False


def last_scheduled(cfg: AutoConfig, now: datetime) -> datetime | None:
    """The most recent nightly slot at or before ``now`` (``sleep_at`` is local time)."""
    if cfg.sleep_at is None:
        return None
    h, m = (int(x) for x in cfg.sleep_at.split(":"))
    local = now.astimezone()
    slot = local.replace(hour=h, minute=m, second=0, microsecond=0)
    return slot if slot <= local else slot - timedelta(days=1)


def next_scheduled(cfg: AutoConfig, now: datetime) -> datetime | None:
    last = last_scheduled(cfg, now)
    return None if last is None else last + timedelta(days=1)


def plan(cfg: AutoConfig, st: FactoryState) -> tuple[bool, str | None]:
    """Whether an ingest is due, and why a sleep should run now (None: it should not)."""
    ingest_due = (st.last_ingest is None
                  or st.now - st.last_ingest >= timedelta(minutes=cfg.ingest_every_minutes))
    if not st.has_units and st.pending_chunks:
        return ingest_due, "first knowledge"           # a new factory should not wait a night
    if st.last_sleep is not None and (
            st.now - st.last_sleep < timedelta(minutes=cfg.min_minutes_between_sleeps)):
        return ingest_due, None
    if st.last_sleep_failed and st.last_sleep is not None and (
            st.now - st.last_sleep < timedelta(minutes=cfg.retry_failed_after_minutes)):
        return ingest_due, None       # the model server is likely still down: don't hammer it
    slot = last_scheduled(cfg, st.now)
    if slot is not None and (st.pending_chunks or st.open_fixes or st.has_units) and (
            st.last_sleep is None or st.last_sleep < slot):
        return ingest_due, "nightly"
    if cfg.sleep_when_buffer and st.pending_chunks >= cfg.sleep_when_buffer:
        return ingest_due, f"{_plural(st.pending_chunks, 'chunk')} waiting"
    if cfg.sleep_when_flags and st.open_fixes >= cfg.sleep_when_flags:
        return ingest_due, f"{_plural(st.open_fixes, 'correction')} from agents and people"
    return ingest_due, None


def _parse(v: str | None) -> datetime | None:
    return datetime.fromisoformat(v) if v else None


def read_state(app: App, now: datetime | None = None) -> FactoryState:
    runs = app.index.runs(1)
    fixes = sum(1 for s in app.index.signals(SignalStatus.OPEN)
                if s.kind == SignalKind.FLAG and s.suggested_update)
    return FactoryState(
        now=now or utcnow(),
        last_ingest=_parse(app.index.get_meta("last_ingest_at")),
        last_sleep=_parse(runs[0]["started_at"]) if runs else None,
        last_sleep_failed=bool(runs) and runs[0]["status"] == "failed",
        pending_chunks=app.index.count_chunks().get("pending", 0),
        open_fixes=fixes,
        has_units=sum(app.index.count_units().values()) > 0,
    )


# -- telling people ------------------------------------------------------------------------

Notifier = Callable[[str], None]


def webhook_notifier(cfg: AutoConfig) -> Notifier | None:
    url = os.environ.get(cfg.notify_webhook_env, "") if cfg.notify_webhook_env else ""
    if not url:
        return None

    def post(text: str) -> None:
        try:
            httpx.post(url, json={"text": text}, timeout=10).raise_for_status()
        except httpx.HTTPError as e:
            log.warning("notification failed", error=str(e))

    return post


def waiting_for_people(app: App) -> dict[str, int]:
    pending = [c for c in app.index.changes(status=ChangeStatus.PENDING) if c.needs_review]
    by_op: dict[str, int] = {}
    for c in pending:
        by_op[c.op.value] = by_op.get(c.op.value, 0) + 1
    return by_op


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


_OP_WORDS = {Op.CONTRADICT.value: "contradiction", Op.SUPERSEDE.value: "replacement",
             Op.ARCHIVE.value: "retirement", Op.UPDATE.value: "update", Op.ADD.value: "addition",
             Op.MERGE.value: "merge"}


# -- the loop ------------------------------------------------------------------------------

class Automation:
    def __init__(self, app: App, *, tick_seconds: float = 30,
                 notify: Notifier | None = None) -> None:
        self.app = app
        self.cfg = app.cfg.auto
        self.tick_seconds = tick_seconds
        self.notify = notify if notify is not None else webhook_notifier(self.cfg)
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._requests: set[str] = set()
        self._req_lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._told: set[str] = set()
        self.running: str | None = None
        self.last_ingest: dict[str, Any] | None = None
        self.last_sleep: dict[str, Any] | None = None
        self.last_error: str | None = None
        self.started_at: datetime | None = None

    # control --------------------------------------------------------------------------------

    def start(self) -> None:
        if self._thread is not None:
            return
        self.started_at = utcnow()
        self._thread = threading.Thread(target=self._loop, name="distill-auto", daemon=True)
        self._thread.start()
        log.info("automation started", ingest_every_minutes=self.cfg.ingest_every_minutes,
                 sleep_at=self.cfg.sleep_at)

    def stop(self, timeout: float = 5) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(timeout)
            self._thread = None

    def request(self, job: str) -> None:
        """Ask for an ingest or a sleep now, ahead of schedule (the web app's buttons)."""
        if job not in ("ingest", "sleep"):
            raise ValueError(job)
        with self._req_lock:
            self._requests.add(job)
        self._wake.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception as e:  # the loop must outlive any one failure
                log.exception("automation tick failed")
                self._problem(f"automation: {type(e).__name__}: {e}")
            self._wake.wait(self.tick_seconds)
            self._wake.clear()

    # one step -------------------------------------------------------------------------------

    def tick(self, now: datetime | None = None) -> list[str]:
        """Do whatever is due. Returns what ran (tests call this directly)."""
        with self._req_lock:
            forced, self._requests = self._requests, set()
        done: list[str] = []
        st = read_state(self.app, now)
        ingest_due, _ = plan(self.cfg, st)
        if ingest_due or "ingest" in forced or "sleep" in forced:
            if self._ingest():
                done.append("ingest")
            st = read_state(self.app, now)
        _, reason = plan(self.cfg, st)
        if "sleep" in forced:
            reason = "requested"
        if reason and self._sleep(reason):
            done.append(f"sleep: {reason}")
        return done

    def _ingest(self) -> bool:
        from .wake.ingest import ingest

        try:
            with factory_lock(self.app, "ingest"):
                self.running = "ingest"
                try:
                    stats = ingest(self.app, tolerant=True)
                finally:
                    self.running = None
        except FactoryBusy:
            return False
        self.last_ingest = {"at": utcnow().isoformat(),
                            "sources": [s.__dict__ for s in stats]}
        for s in stats:
            for err in s.errors:
                self._problem(f"source {s.source} failed: {err}")
            if not s.errors:
                self._told.discard(f"source {s.source} failed")
        return True

    def _sleep(self, reason: str) -> bool:
        from .sleep.cycle import run_sleep

        before = waiting_for_people(self.app)
        try:
            with factory_lock(self.app, f"sleep ({reason})"):
                self.running = f"sleep ({reason})"
                try:
                    rep = run_sleep(self.app)
                finally:
                    self.running = None
        except FactoryBusy:
            return False
        except Exception as e:
            self.last_sleep = {"at": utcnow().isoformat(), "reason": reason, "ok": False,
                               "error": f"{type(e).__name__}: {e}"}
            self._problem(f"sleep failed ({reason}): {type(e).__name__}: {e}")
            return True
        self.last_sleep = {"at": utcnow().isoformat(), "reason": reason, "ok": not rep.errors,
                           "stats": rep.stats()}
        self._told = {t for t in self._told if not t.startswith("sleep failed")}
        self._after_sleep(before, rep)
        return True

    def _after_sleep(self, before: dict[str, int], rep: Any) -> None:
        if self.notify is None:
            return
        now = waiting_for_people(self.app)
        new = {op: n - before.get(op, 0) for op, n in now.items() if n > before.get(op, 0)}
        lines = []
        if new:
            parts = ", ".join(_plural(n, _OP_WORDS.get(op, op.lower())) for op, n in new.items())
            lines.append(f"{parts} need a person's decision "
                         f"({sum(now.values())} waiting in total).")
        if rep.rehearsal is not None and rep.rehearsal.regression_opened:
            lines.append("Retention dropped: previously known answers no longer come back. "
                         "Automatic changes are paused until a reviewer looks.")
        gaps = sum(1 for s in self.app.index.signals(SignalStatus.OPEN)
                   if s.kind == SignalKind.UNANSWERED)
        if lines and gaps:
            lines.append(f"Agents and people asked {_plural(gaps, 'question')} nothing written "
                         "down answers yet.")
        if lines:
            link = f"\n{self.cfg.public_url.rstrip('/')}/#/" if self.cfg.public_url else ""
            self.notify(f"*{self.app.cfg.org} knowledge*: " + " ".join(lines) + link)

    def _problem(self, text: str) -> None:
        self.last_error = text
        key = text.split(":")[0]
        if key in self._told:   # say it once, not every ten minutes
            return
        self._told.add(key)
        if self.notify is not None:
            self.notify(f"*{self.app.cfg.org} knowledge factory*: {text}")

    # reporting ------------------------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        st = read_state(self.app)
        nxt = next_scheduled(self.cfg, st.now)
        _, reason = plan(self.cfg, st)
        return {
            "enabled": True,
            "running": self.running,
            "started_at": self.started_at.isoformat() if self.started_at else None,
            "ingest_every_minutes": self.cfg.ingest_every_minutes,
            "last_ingest_at": st.last_ingest.isoformat() if st.last_ingest else None,
            "last_sleep_at": st.last_sleep.isoformat() if st.last_sleep else None,
            "next_nightly_sleep": nxt.isoformat() if nxt else None,
            "sleep_due": reason,
            "buffer": st.pending_chunks,
            "sleep_when_buffer": self.cfg.sleep_when_buffer,
            "open_fixes": st.open_fixes,
            "sleep_when_flags": self.cfg.sleep_when_flags,
            "last_ingest": self.last_ingest,
            "last_sleep": self.last_sleep,
            "last_error": self.last_error,
            "notifications": self.notify is not None,
        }
