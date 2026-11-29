"""API keys issued by people, for agents (and people) to connect with.

``distill keys add claude-code --groups everyone`` or the web app's Connect page creates a
key, shows it once, and keeps only its SHA-256 hash in ``<data_dir>/keys.json``. Keys take
effect immediately (no restart, no environment variables) and can be revoked the same way.
Keys configured in ``serve.api_keys`` (secrets in environment variables) keep working
alongside, for deployments that manage secrets elsewhere.

A key's groups decide what its holder reads. Whoever issues a key can only grant groups they
belong to themselves, and nobody can issue an administrator key this way.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import threading
from dataclasses import asdict, dataclass, field
from pathlib import Path

from ..errors import DistillError
from ..model import ADMIN, utcnow

_NAME = re.compile(r"^[a-z0-9][a-z0-9._-]{0,59}$")


def _hash(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


@dataclass
class KeyRecord:
    name: str
    groups: list[str]
    hash: str
    prefix: str
    created_at: str
    created_by: str
    revoked_at: str | None = None
    note: str = ""
    extra: dict[str, str] = field(default_factory=dict)

    @property
    def active(self) -> bool:
        return self.revoked_at is None

    def public(self) -> dict[str, object]:
        return {"name": self.name, "groups": self.groups, "prefix": self.prefix,
                "created_at": self.created_at, "created_by": self.created_by,
                "revoked_at": self.revoked_at, "note": self.note, "source": "issued"}


class KeyStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()

    def _load(self) -> list[KeyRecord]:
        if not self.path.exists():
            return []
        data = json.loads(self.path.read_text(encoding="utf-8"))
        return [KeyRecord(**r) for r in data.get("keys", [])]

    def _save(self, recs: list[KeyRecord]) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"keys": [asdict(r) for r in recs]}, indent=2),
                       encoding="utf-8")
        os.replace(tmp, self.path)

    def all(self) -> list[KeyRecord]:
        return self._load()

    def add(self, name: str, groups: list[str], *, by: str, by_groups: list[str],
            note: str = "") -> tuple[KeyRecord, str]:
        """Issue a key. Returns the record and the secret, which is not stored."""
        name = name.strip().lower()
        if not _NAME.match(name):
            raise DistillError("a key name is 1-60 lowercase letters, digits, '.', '_' or "
                               "'-', e.g. claude-code or exec-assistant")
        groups = sorted({g.strip() for g in groups if g.strip()}) or ["everyone"]
        if ADMIN in groups:
            raise DistillError("administrator keys cannot be issued; use serve.api_keys")
        if ADMIN not in by_groups and not set(groups) <= {*by_groups, "everyone"}:
            raise DistillError(f"{by} can only grant groups they belong to "
                               f"({', '.join(sorted({*by_groups, 'everyone'} - {ADMIN}))})")
        with self._lock:
            recs = self._load()
            if any(r.name == name and r.active for r in recs):
                raise DistillError(f"a key named {name!r} already exists; revoke it first")
            secret = "dk_" + secrets.token_urlsafe(24)
            rec = KeyRecord(name=name, groups=groups, hash=_hash(secret), prefix=secret[:7],
                            created_at=utcnow().isoformat(), created_by=by, note=note)
            self._save([*recs, rec])
        return rec, secret

    def revoke(self, name: str) -> KeyRecord:
        with self._lock:
            recs = self._load()
            for r in recs:
                if r.name == name and r.active:
                    r.revoked_at = utcnow().isoformat()
                    self._save(recs)
                    return r
        raise DistillError(f"no active key named {name!r}")

    def verify(self, token: str) -> KeyRecord | None:
        h = _hash(token)
        for r in self._load():
            if r.active and hmac.compare_digest(r.hash, h):
                return r
        return None
