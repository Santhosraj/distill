"""Import an Open Knowledge Format (OKF) bundle: knowledge written down elsewhere becomes
knowledge the factory curates.

An import is not a copy. Each concept becomes a candidate that goes through the same
consolidation and review gate as anything the factory reads: it is compared with what the
factory already knows, so it may merge into a unit, replace one (which a person approves),
or be recognised as already known. Nothing in a bundle can skip that gate.

How a concept maps onto a unit:

* ``type`` -> kind. distill's own types map back exactly; other types by their words
  ("Playbook", "Runbook", "How-to" -> procedure; "Table", "Dataset", "API Endpoint" -> data
  access; "Decision", "ADR" -> decision; "Glossary Term", "Metric" -> glossary; anything
  else -> fact). ``kinds`` overrides the mapping per type. Topic briefs are skipped: the
  factory rebuilds its own from its units.
* ``tags`` -> topics, named like the factory's existing topics.
* ``sources`` -> citations. The concept itself is always the first citation; a footnote's
  sentence in the body becomes the quote of the source it cites.
* ``status``: deprecated concepts are skipped (they are history); drafts, concepts past their
  ``stale_after`` and concepts with an unknown status wait for a reviewer.
* ``verified``: the trust tier (OKF section 7) sets the candidate's confidence, so by the
  default review settings human-reviewed concepts can apply on their own and unverified
  ones wait for a reviewer. ``trust`` takes the bundle at its word instead (for moving
  knowledge between your own factories); ``review`` holds every concept.

Who may read imported knowledge is decided by whoever runs the import (``acl``), never by
the bundle. An import remembers what it brought in, so running it again only picks up
concepts that are new or changed.
"""

from __future__ import annotations

import json
import os
import posixpath
import re
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import yaml

from .app import App
from .errors import DistillError, LLMError, ReviewError
from .llm import is_outage
from .model import (
    EVERYONE,
    Candidate,
    ChangeStatus,
    Kind,
    Op,
    SourceRef,
    UnitStatus,
    new_id,
    sha256,
    utcnow,
)
from .sleep.consolidate import Consolidator
from .sleep.rehearse import REGRESSION_KEY
from .sleep.review import apply_change, needs_review
from .topics import TopicNamer
from .wake import acl as acl_mod
from .wake.injection import suspicious
from .wake.scrub import scrub

OKF_READS = "0.3"
"""The OKF version this reader is written against. Other versions are read best-effort."""
CONNECTOR = "okf"
RESERVED = {"index.md", "log.md"}
_SEEN_PREFIX = "okf_import:"

# Words in an OKF type that say which kind of knowledge a concept is, checked in this order
# ("Data Access Guide" is data access, not a guide).
_TYPE_WORDS: list[tuple[Kind, tuple[str, ...]]] = [
    (Kind.BRIEF, ("topic brief",)),
    (Kind.DATA_ACCESS, ("data access", "table", "dataset", "data set", "view", "schema",
                        "database", "endpoint", "api", "query", "computation", "column",
                        "bucket", "data source")),
    (Kind.PROCEDURE, ("playbook", "procedure", "runbook", "how-to", "how to", "howto", "guide",
                      "process", "checklist", "sop", "skill", "workflow", "instructions")),
    (Kind.DECISION, ("decision", "adr")),
    (Kind.GLOSSARY, ("glossary", "term", "definition", "metric", "acronym", "abbreviation")),
]
# What the default review gate makes of each OKF trust tier (review.min_confidence is 0.6).
_TIER_CONFIDENCE = {"human-reviewed": 0.8, "machine-confirmed": 0.6, "unverified": 0.5}

_SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
_FOOTNOTE_DEF = re.compile(r"^\[\^([^\]\s]+)\]:\s?(.*)$")
_FOOTNOTE_REF = re.compile(r"\[\^([^\]\s]+)\](?!:)")
_OUR_FOOTNOTE = re.compile(r'^(?P<title>.*?)\s+--\s+"(?P<quote>.*)"\s*$')
_LINK = re.compile(r"(?<!!)\[([^\]]+)\]\(\s*<?([^)\s>]+)>?(?:\s+\"[^\"]*\")?\s*\)")
# Footnote references follow the sentence's full stop ("...schema.[^src] Next"); they are
# swapped for one private-use character each so the split can look past them.
_SENTENCE_END = re.compile(
    r"(?:(?<=[.!?])|(?<=[.!?][\ue000-\uf8ff])|(?<=[.!?][\ue000-\uf8ff]{2}))\s+")
_MARK = re.compile(r"[\ue000-\uf8ff]")


def okf_kind(okf_type: str, overrides: Mapping[str, Kind] | None = None) -> Kind:
    """The kind of knowledge an OKF ``type`` names."""
    t = " ".join(okf_type.lower().split())
    if overrides and t in overrides:
        return overrides[t]
    for kind, words in _TYPE_WORDS:
        if any(re.search(rf"(?<![a-z0-9]){re.escape(w)}(?![a-z0-9])", t) for w in words):
            return kind
    return Kind.FACT


def parse_kinds(pairs: Sequence[str]) -> dict[str, Kind]:
    """``["BigQuery Table=data_access", ...]`` -> {"bigquery table": Kind.DATA_ACCESS}."""
    out: dict[str, Kind] = {}
    for p in pairs:
        okf_type, sep, kind = p.rpartition("=")
        if not sep or not okf_type.strip():
            raise DistillError(f"--kind takes TYPE=KIND, got {p!r}")
        try:
            out[" ".join(okf_type.lower().split())] = Kind(kind.strip().lower())
        except ValueError:
            raise DistillError(f"unknown kind {kind.strip()!r} in {p!r}; one of "
                               + ", ".join(k.value for k in Kind if k != Kind.BRIEF)) from None
    return out


# -- reading a bundle ----------------------------------------------------------------------------

def _as_list(v: Any) -> list[Any]:
    """OKF: null, empty and absent are the same; a single value where a list belongs is a
    one-item list."""
    if v is None or v == "":
        return []
    return list(v) if isinstance(v, list) else [v]


def _when(v: Any) -> datetime | None:
    if isinstance(v, datetime):
        return v if v.tzinfo else v.replace(tzinfo=UTC)
    if isinstance(v, date):
        return datetime(v.year, v.month, v.day, tzinfo=UTC)
    if isinstance(v, str) and v.strip():
        try:
            d = datetime.fromisoformat(v.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
        return d if d.tzinfo else d.replace(tzinfo=UTC)
    return None


def split_front_matter(text: str) -> tuple[dict[str, Any] | None, str]:
    """(front matter, body). None when the file has no front matter block; raises
    ``yaml.YAMLError`` or ``ValueError`` when it has one that is not a YAML mapping."""
    text = text.lstrip("\ufeff")
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].rstrip("\r\n") != "---":
        return None, text
    for i in range(1, len(lines)):
        if lines[i].rstrip("\r\n") == "---":
            front = yaml.safe_load("".join(lines[1:i]))
            if front is None:
                front = {}
            if not isinstance(front, dict):
                raise ValueError("front matter is not a mapping")
            return front, "".join(lines[i + 1:])
    raise ValueError("front matter is never closed")


@dataclass
class Concept:
    """One concept of a bundle, read and mapped onto distill's model."""

    path: str
    """Its path within the bundle, e.g. ``playbooks/rotate-keys.md``."""
    okf_type: str
    kind: Kind
    title: str
    body: str
    tags: list[str]
    sources: list[SourceRef]
    tier: str
    status: str
    digest: str
    hold: list[str] = field(default_factory=list)
    """Why it must wait for a reviewer whatever the gate says (draft, stale ...)."""
    skip: str | None = None
    """Why it is not imported at all."""
    verified_by: list[str] = field(default_factory=list)
    distill_id: str | None = None
    distill_confidence: float | None = None
    entities: list[str] = field(default_factory=list)
    generated_by: str | None = None


def _tier(front: Mapping[str, Any]) -> tuple[str, list[str], datetime | None]:
    """The OKF trust tier from the *current* verification events (those not older than
    ``generated.at``), the humans behind them, and ``generated.at``."""
    gen = front.get("generated")
    gen_at = _when(gen.get("at")) if isinstance(gen, dict) else None
    current: list[str] = []
    for e in _as_list(front.get("verified")):
        if not isinstance(e, dict) or not e.get("by"):
            continue
        at = _when(e.get("at"))
        if at is None or (gen_at is not None and at < gen_at):
            continue
        current.append(str(e["by"]))
    humans = [b for b in current if b.startswith("human:")]
    tier = "human-reviewed" if humans else "machine-confirmed" if current else "unverified"
    return tier, humans, gen_at


def _resolve(target: str, concept_path: str) -> str | None:
    """A path field or link target -> its path within the bundle, or None when it is an
    absolute URL or points outside the bundle (OKF section 6)."""
    if _SCHEME.match(target):
        return None
    target = target.split("#", 1)[0]
    if not target:
        return None
    p = target.lstrip("/") if target.startswith("/") else posixpath.join(
        posixpath.dirname(concept_path), target)
    p = posixpath.normpath(p)
    return None if p.startswith("..") or p == "." else p


def _cited_sentences(line: str) -> list[tuple[str, str]]:
    """(footnote label, the sentence that cites it) for each reference in ``line``."""
    labels: list[str] = []

    def mark(m: re.Match[str]) -> str:
        labels.append(m.group(1))
        return chr(0xE000 + min(len(labels) - 1, 0x18FF))

    out: list[tuple[str, str]] = []
    for sentence in _SENTENCE_END.split(_FOOTNOTE_REF.sub(mark, line)):
        text = _MARK.sub("", sentence).strip(" -*>#")[:400]
        out += [(labels[ord(ch) - 0xE000], text) for ch in _MARK.findall(sentence)
                if ord(ch) - 0xE000 < len(labels)]
    return out


def _clean_body(body: str, title: str, concept_path: str
                ) -> tuple[str, dict[str, str], dict[str, str]]:
    """(body without its title heading and footnotes, footnote text by label, the sentence
    citing each label). Links to other concepts in the bundle become plain text: the
    files are not part of the factory."""
    lines = body.strip("\n").splitlines()
    if lines and re.match(r"#\s+", lines[0]) and \
            " ".join(lines[0][1:].split()).lower() == " ".join(title.split()).lower():
        lines = lines[1:]
    notes: dict[str, str] = {}
    kept: list[str] = []
    label: str | None = None
    for line in lines:
        m = _FOOTNOTE_DEF.match(line)
        if m:
            label = str(m.group(1))
            notes[label] = str(m.group(2)).strip()
            continue
        if label is not None and (line.startswith(("    ", "\t")) and line.strip()):
            notes[label] = f"{notes[label]} {line.strip()}".strip()
            continue
        label = None
        kept.append(line)
    cited: dict[str, str] = {}
    out: list[str] = []
    for line in kept:
        refs = _FOOTNOTE_REF.findall(line)
        bare = _FOOTNOTE_REF.sub("", line).rstrip()
        if refs and re.fullmatch(r"\s*(sources?|references?|citations?)\s*:?\s*", bare, re.I):
            continue  # a line that only lists the citations ("Sources: [^s1] [^s2]")
        for ref, sentence in _cited_sentences(line):
            cited.setdefault(ref, sentence)
        out.append(bare)

    def unlink(m: re.Match[str]) -> str:
        inside = _resolve(m.group(2), concept_path)
        return m.group(1) if inside is not None and inside.endswith(".md") else m.group(0)

    text = _LINK.sub(unlink, "\n".join(out))
    return re.sub(r"\n{3,}", "\n\n", text).strip(), notes, cited


def _sources(front: Mapping[str, Any], root: Path, bundle: str, concept_path: str,
             notes: dict[str, str], cited: dict[str, str], warn: Callable[[str], None]
             ) -> list[SourceRef]:
    refs: list[SourceRef] = []
    for i, e in enumerate(_as_list(front.get("sources")), 1):
        if not isinstance(e, dict) or not str(e.get("resource") or "").strip():
            warn(f"{concept_path}: source {i} has no resource; ignored")
            continue
        raw = str(e["resource"]).strip()
        # A path naming a file of the bundle cites that file. Anything else is kept as
        # written: a scope descriptor, or a path in the producer's own world (distill's
        # folder sources are paths relative to the source folder).
        inside = _resolve(raw, concept_path)
        uri = (f"okf:{bundle}/{inside}" if inside is not None and (root / inside).is_file()
               else raw)
        sid = str(e["id"]) if e.get("id") is not None else None
        note = notes.get(sid, "") if sid else ""
        ours = _OUR_FOOTNOTE.match(note)
        quote = ours.group("quote") if ours else cited.get(sid or "", "")
        title = str(e.get("title") or "") or (ours.group("title") if ours else note)
        author = e.get("author")
        refs.append(SourceRef(
            uri=uri, title=title[:200], quote=quote[:400], connector=CONNECTOR,
            timestamp=_when(e.get("last_modified")),
            author=str(author).removeprefix("human:") if author else None))
    return refs


def read_concept(root: Path, path: Path, bundle: str, overrides: Mapping[str, Kind],
                 warn: Callable[[str], None]) -> Concept | None:
    """Read one Markdown file of a bundle. None when it is not a concept (no front matter, or
    no ``type``)."""
    rel = path.relative_to(root).as_posix()
    text = path.read_text(encoding="utf-8", errors="replace")
    try:
        front, body = split_front_matter(text)
    except (yaml.YAMLError, ValueError) as e:
        warn(f"{rel}: front matter unreadable ({str(e).splitlines()[0]}); skipped")
        return None
    if front is None or not str(front.get("type") or "").strip():
        return None
    okf_type = " ".join(str(front["type"]).split())
    kind = okf_kind(okf_type, overrides)
    heading = re.search(r"^#\s+(.+)$", body, re.M)
    title = (str(front.get("title") or "").strip()
             or (heading.group(1).strip() if heading else "")
             or path.stem.replace("-", " ").replace("_", " ").strip())
    clean, notes, cited = _clean_body(body, title, rel)
    description = str(front.get("description") or "").strip()
    resource = str(front.get("resource") or "").strip()
    if resource and resource not in clean:
        clean = f"{clean}\n\nResource: {resource}".strip()
    clean = clean or description
    tier, humans, gen_at = _tier(front)
    gen = front.get("generated")
    produced_by = str(gen.get("by")) if isinstance(gen, dict) and gen.get("by") else None
    status = str(front.get("status") or "stable").strip().lower()

    own = SourceRef(
        uri=f"okf:{bundle}/{rel}", title=title[:200], quote=(description or clean)[:400],
        timestamp=gen_at, connector=CONNECTOR,
        author=produced_by.removeprefix("human:") if produced_by and
        produced_by.startswith("human:") else None)
    c = Concept(
        path=rel, okf_type=okf_type, kind=kind, title=title, body=clean,
        tags=[str(t) for t in _as_list(front.get("tags")) if str(t).strip()],
        sources=[own, *_sources(front, root, bundle, rel, notes, cited, warn)],
        tier=tier, status=status, digest=sha256(text), verified_by=humans,
        generated_by=f"okf:{produced_by}" if produced_by else CONNECTOR)

    xid = front.get("x-distill-id")
    c.distill_id = str(xid) if xid else None
    xconf = front.get("x-distill-confidence")
    if isinstance(xconf, int | float) and not isinstance(xconf, bool) and 0 <= xconf <= 1:
        c.distill_confidence = float(xconf)
    c.entities = [str(e) for e in _as_list(front.get("x-distill-entities"))][:15]

    if kind == Kind.BRIEF:
        c.skip = "topic brief (the factory builds its own)"
    elif status == "deprecated":
        c.skip = "deprecated"
    elif not clean:
        c.skip = "empty"
    if status == "draft":
        c.hold.append("draft in the bundle")
    elif status not in ("stable", "deprecated"):
        c.hold.append(f"status {status!r} in the bundle")
    if "stale_after" in front and front["stale_after"] not in (None, ""):
        stale_after = _when(front["stale_after"])
        if stale_after is None or utcnow() >= stale_after:
            c.hold.append("past its stale_after date")
    return c


def concept_files(root: Path) -> list[Path]:
    """The Markdown files of a bundle that may be concepts: not index.md or log.md, nothing
    under a dot-folder, nothing reached through a link that leaves the bundle."""
    out: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
        for name in sorted(filenames):
            if name.startswith(".") or not name.lower().endswith(".md") or name in RESERVED:
                continue
            p = Path(dirpath) / name
            if p.is_symlink() and not p.resolve().is_relative_to(root):
                continue
            out.append(p)
    return out


# -- importing ------------------------------------------------------------------------------------

@dataclass
class ImportReport:
    bundle: str
    okf_version: str | None = None
    files: int = 0
    concepts: int = 0
    by_kind: Counter[str] = field(default_factory=Counter)
    """Concepts imported (or that would be, in a dry run), by kind."""
    skipped: Counter[str] = field(default_factory=Counter)
    unchanged: int = 0
    """Imported before and unchanged since."""
    left: int = 0
    """Left for the next run by ``limit``."""
    held: int = 0
    """Held for a reviewer because of their status or freshness in the bundle."""
    ops: Counter[str] = field(default_factory=Counter)
    applied: int = 0
    pending: int = 0
    undecided: int = 0
    commit: str | None = None
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def _seen_key(root: Path) -> str:
    return _SEEN_PREFIX + sha256(str(root))[:16]


def _candidate(app: App, c: Concept, namer: TopicNamer, acl: list[str], trust: bool
               ) -> Candidate:
    body, _ = scrub(c.body)
    tier_conf = _TIER_CONFIDENCE[c.tier]
    if trust:
        conf = c.distill_confidence if c.distill_confidence is not None else 0.8
    else:
        conf = min(tier_conf, c.distill_confidence) if c.distill_confidence is not None \
            else tier_conf
    hint = None
    if trust and c.distill_id:
        cur = app.index.unit(c.distill_id)
        if cur is not None and cur.status == UnitStatus.ACTIVE:
            hint = cur.id
    return Candidate(
        kind=c.kind, title=scrub(c.title)[0][:200], body=body,
        topics=namer.names(c.tags, c.path)[:5], entities=c.entities, sources=c.sources,
        confidence=conf, acl=acl, target_hint=hint,
        quarantine=suspicious(f"{c.title}\n{c.body}"), generated_by=c.generated_by)


def import_okf(
    app: App, bundle: Path, *, acl: Sequence[str] = (EVERYONE,), review: bool = False,
    trust: bool = False, kinds: Mapping[str, Kind] | None = None, limit: int | None = None,
    dry_run: bool = False, again: bool = False, progress: Callable[[str], None] | None = None,
) -> ImportReport:
    """Import the OKF bundle at ``bundle``. See the module docstring."""
    say = progress or (lambda _m: None)
    root = bundle.resolve()
    if not root.is_dir():
        raise DistillError(f"{bundle} is not a folder (an OKF bundle is a folder of Markdown)")
    name = re.sub(r"[^A-Za-z0-9._-]+", "-", root.name).strip("-") or "bundle"
    rep = ImportReport(bundle=name)
    readers = acl_mod.normalize(acl) or [EVERYONE]

    index = root / "index.md"
    if index.is_file():
        try:
            front, _ = split_front_matter(index.read_text(encoding="utf-8", errors="replace"))
        except (yaml.YAMLError, ValueError):
            front = None
        if front and front.get("okf_version") is not None:
            rep.okf_version = str(front["okf_version"])
    if rep.okf_version and rep.okf_version.split(".")[0] != OKF_READS.split(".")[0]:
        rep.warnings.append(f"bundle declares OKF {rep.okf_version}; this reader follows "
                            f"{OKF_READS}, so it is read best-effort")

    seen_key = _seen_key(root)
    seen: dict[str, str] = {} if again else json.loads(app.index.get_meta(seen_key) or "{}")
    todo: list[Concept] = []
    for p in concept_files(root):
        rep.files += 1
        c = read_concept(root, p, name, kinds or {}, rep.warnings.append)
        if c is None:
            continue
        rep.concepts += 1
        if c.skip:
            rep.skipped[c.skip] += 1
        elif seen.get(c.path) == c.digest:
            rep.unchanged += 1
        else:
            todo.append(c)
    if limit is not None and len(todo) > limit:
        rep.left = len(todo) - limit
        todo = todo[:limit]
    for c in todo:
        rep.by_kind[c.kind.value] += 1
        rep.held += bool(c.hold)
    if dry_run or not todo:
        return rep

    run_id = new_id("okf")
    cons = Consolidator(app, run_id)
    namer = TopicNamer(app.cfg.topics, app.index.all_topics(limit=1000))
    regression_open = app.index.get_meta(REGRESSION_KEY) is not None
    try:
        for i, c in enumerate(todo, 1):
            say(f"import {i}/{len(todo)}: {c.path}")
            cand = _candidate(app, c, namer, readers, trust)
            try:
                change = cons.decide(cand)
                change.needs_review = (review or bool(c.hold)
                                       or needs_review(app, change, regression_open))
            except LLMError as e:
                if is_outage(e):
                    raise
                change = cons.undecided(cand, str(e))
                change.needs_review = True
                rep.undecided += 1
            why = [c.tier, *(f"verified by {h}" for h in c.verified_by[:3]), *c.hold]
            change.rationale = (f"Imported from OKF bundle {name} ({c.path}; "
                                f"{', '.join(why)}). {change.rationale}")
            rep.ops[change.op.value] += 1
            if change.op == Op.NOOP:
                change.status = ChangeStatus.APPLIED
                app.index.save_change(change)
            elif change.needs_review:
                app.index.save_change(change)
                rep.pending += 1
            else:
                app.index.save_change(change)
                try:
                    apply_change(app, change)
                except ReviewError as e:
                    change.status = ChangeStatus.STALE
                    change.note = str(e)
                    app.index.save_change(change)
                    rep.errors.append(str(e))
                else:
                    rep.applied += 1
            cons.record(change)
            seen[c.path] = c.digest
    finally:
        # Whatever was decided stays decided: a rerun picks up where this one stopped.
        app.index.set_meta(seen_key, json.dumps(seen, sort_keys=True))
        rep.commit = app.store.commit(
            f"Import OKF bundle {name}: {rep.applied} applied, {rep.pending} for review\n\n"
            + ", ".join(f"{k} {v}" for k, v in sorted(rep.ops.items())))
    return rep
