"""The data model: raw documents, buffer chunks, knowledge units, signals and changes.

A *knowledge unit* is the thing the factory produces. Every unit cites the material it came
from, carries the access list of that material, and is never silently overwritten: a change
in the world produces a new unit that supersedes the old one, which stays on file.
"""

from __future__ import annotations

import hashlib
import secrets
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field


def utcnow() -> datetime:
    return datetime.now(UTC)


def new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(6)}"


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


EVERYONE = "everyone"
"""The group every caller belongs to. Material from a public source carries ``[EVERYONE]``."""

ADMIN = "*"
"""A caller holding this group sees every unit regardless of its access list (the curator)."""


class Kind(StrEnum):
    FACT = "fact"
    PROCEDURE = "procedure"
    DATA_ACCESS = "data_access"
    DECISION = "decision"
    GLOSSARY = "glossary"
    BRIEF = "brief"


class UnitStatus(StrEnum):
    DRAFT = "draft"
    ACTIVE = "active"
    SUPERSEDED = "superseded"
    ARCHIVED = "archived"


class Op(StrEnum):
    ADD = "ADD"
    MERGE = "MERGE"
    UPDATE = "UPDATE"
    SUPERSEDE = "SUPERSEDE"
    CONTRADICT = "CONTRADICT"
    NOOP = "NOOP"
    ARCHIVE = "ARCHIVE"


class ChangeStatus(StrEnum):
    PENDING = "pending"
    APPLIED = "applied"
    REJECTED = "rejected"
    STALE = "stale"


class ChunkStatus(StrEnum):
    PENDING = "pending"
    """In the episodic buffer, waiting for the next sleep."""
    CONSOLIDATED = "consolidated"
    """The sleep cycle has read it. Kept, because units cite it."""
    RETIRED = "retired"
    """Its document changed or was deleted after it was consolidated. Kept for provenance."""


class SignalKind(StrEnum):
    FLAG = "flag"
    FEEDBACK = "feedback"
    UNANSWERED = "unanswered"


class SignalStatus(StrEnum):
    OPEN = "open"
    CONSUMED = "consumed"
    DISMISSED = "dismissed"


class RawDocument(BaseModel):
    """One document as a connector delivers it, already reduced to plain text."""

    source: str
    connector: str
    uri: str
    title: str
    text: str
    author: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None
    acl: list[str] = Field(default_factory=lambda: [EVERYONE])
    metadata: dict[str, Any] = Field(default_factory=dict)

    @property
    def id(self) -> str:
        return "doc_" + sha256(f"{self.source}\0{self.uri}")[:16]

    @property
    def content_hash(self) -> str:
        return sha256(f"{self.title}\0{self.text}\0{','.join(sorted(self.acl))}")

    @property
    def date(self) -> datetime | None:
        return self.updated_at or self.created_at


class Chunk(BaseModel):
    """A slice of a document in the buffer, with the document fields prompts need."""

    id: str
    doc_id: str
    ord: int
    text: str
    acl: list[str]
    status: ChunkStatus = ChunkStatus.PENDING
    doc_title: str = ""
    doc_uri: str = ""
    connector: str = ""
    author: str | None = None
    doc_date: datetime | None = None


class SourceRef(BaseModel):
    """A citation: where a unit's claim came from, with the supporting passage."""

    uri: str
    title: str = ""
    quote: str = ""
    timestamp: datetime | None = None
    connector: str = ""
    chunk_id: str | None = None
    doc_id: str | None = None
    author: str | None = None
    """Who wrote the cited material, when the source says (used to find experts)."""


class KnowledgeUnit(BaseModel):
    id: str = Field(default_factory=lambda: new_id("ku"))
    kind: Kind
    title: str
    body: str
    topics: list[str] = Field(default_factory=list)
    entities: list[str] = Field(default_factory=list)
    sources: list[SourceRef] = Field(default_factory=list)
    status: UnitStatus = UnitStatus.ACTIVE
    supersedes: list[str] = Field(default_factory=list)
    superseded_by: str | None = None
    valid_from: datetime | None = None
    confidence: float = 0.5
    owner: str | None = None
    acl: list[str] = Field(default_factory=lambda: [EVERYONE])
    version: int = 1
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)
    last_verified: datetime | None = None
    verified_by: str | None = None
    """Who last confirmed the unit is still true (a person, by name)."""
    generated_by: str | None = None
    """What wrote this version: a model id (``qwen3:4b``, ``gpt-4.1-mini@hosted``) or
    ``human:<name>``. Knowledge outlives the models that produced it; this keeps the trail."""
    review_every_days: int | None = None
    """Overrides ``lifecycle.review_every_days`` for this unit."""

    def newest_source_date(self) -> datetime | None:
        dates = [s.timestamp for s in self.sources if s.timestamp is not None]
        if self.valid_from is not None:
            dates.append(self.valid_from)
        return max(dates) if dates else None

    def embed_text(self) -> str:
        return f"{self.title}\n{self.body}"


class Signal(BaseModel):
    """Something an agent or person reported: a gap, a wrong unit, an unanswered question."""

    id: str = Field(default_factory=lambda: new_id("sg"))
    kind: SignalKind
    text: str
    suggested_update: str | None = None
    source_ref: str | None = None
    unit_id: str | None = None
    reporter: str = "anonymous"
    acl: list[str] = Field(default_factory=lambda: [EVERYONE])
    status: SignalStatus = SignalStatus.OPEN
    created_at: datetime = Field(default_factory=utcnow)


class Candidate(BaseModel):
    """A piece of knowledge extracted during sleep, before it is reconciled with the store."""

    kind: Kind
    title: str
    body: str
    topics: list[str] = Field(default_factory=list)
    entities: list[str] = Field(default_factory=list)
    sources: list[SourceRef]
    confidence: float = 0.5
    acl: list[str] = Field(default_factory=lambda: [EVERYONE])
    valid_from: datetime | None = None
    from_signal: str | None = None
    target_hint: str | None = None
    quarantine: bool = False
    """Extracted from material containing text addressed to AI systems: never auto-applied."""
    unverified: list[str] = Field(default_factory=list)
    """Numbers and names in the body that none of the cited sources contain."""
    generated_by: str | None = None

    def newest_date(self) -> datetime | None:
        dates = [s.timestamp for s in self.sources if s.timestamp is not None]
        if self.valid_from is not None:
            dates.append(self.valid_from)
        return max(dates) if dates else None

    def to_unit(self) -> KnowledgeUnit:
        return KnowledgeUnit(
            kind=self.kind,
            title=self.title,
            body=self.body,
            topics=self.topics,
            entities=self.entities,
            sources=self.sources,
            confidence=self.confidence,
            acl=self.acl,
            valid_from=self.valid_from,
            generated_by=self.generated_by,
        )


class Change(BaseModel):
    """One proposed edit to the knowledge store. A sleep run produces a list of these.

    ``unit`` is the state the change would write: the new unit for ADD and SUPERSEDE, the
    target's next version for MERGE, UPDATE and ARCHIVE, and the challenger for CONTRADICT.
    ``target_versions`` pins the version of each target the decision was made against, so a
    change approved after its target moved on is refused as stale instead of clobbering it.
    """

    id: str = Field(default_factory=lambda: new_id("ch"))
    run_id: str
    op: Op
    unit: KnowledgeUnit | None = None
    target_ids: list[str] = Field(default_factory=list)
    target_versions: dict[str, int] = Field(default_factory=dict)
    depends_on: str | None = None
    rationale: str = ""
    confidence: float = 0.5
    needs_review: bool = False
    status: ChangeStatus = ChangeStatus.PENDING
    created_at: datetime = Field(default_factory=utcnow)
    decided_at: datetime | None = None
    decided_by: str | None = None
    unverified: list[str] = Field(default_factory=list)
    """Numbers and names the change asserts that neither its sources nor the units it builds on
    contain: a person checks them."""
    note: str | None = None
    signal_id: str | None = None
    quarantine: bool = False

    @property
    def title(self) -> str:
        return self.unit.title if self.unit else "(no unit)"
