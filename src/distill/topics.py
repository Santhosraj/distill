"""Topic names: one name per subject.

Topics drive briefs, browsing and the session-start summary, so a topic split across
spellings (``dashboard`` / ``dashboards``) or named after the *kind* of knowledge rather than
its subject (``fact``, ``procedure``, ``data-access``) makes all three worse. Small models do
both. Every topic the curator writes passes through :class:`TopicNamer`, which

* normalizes the spelling (lowercase, hyphens),
* applies the organization's aliases (``topics.aliases`` in distill.yaml),
* drops kind names, placeholders and ``topics.ignore``,
* maps a plural or singular variant onto the form already in use, so the first spelling of a
  subject is the one that stays,
* lets a broad topic (``topics.broad``: data, system, process ...) give way to a specific
  one, and when there is none, looks for a topic already in use among the folder names of
  the unit's source ("PriceWatch/app/..." -> ``price-watch``).

``distill topics tidy`` applies the same rules to units that already exist.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from .config import TopicsConfig
from .model import ChangeStatus, Kind, KnowledgeUnit, UnitStatus, utcnow

if TYPE_CHECKING:
    from .app import App

_TOPIC = re.compile(r"[^a-z0-9-]+")

KIND_WORDS = frozenset({
    "fact", "facts", "procedure", "procedures", "data-access", "data-accesses", "decision",
    "decisions", "glossary", "glossaries", "brief", "briefs",
})
"""Names of unit kinds: they say what kind of knowledge a unit is, never what it is about."""

PLACEHOLDERS = frozenset({
    "general", "misc", "miscellaneous", "other", "others", "info", "information", "knowledge",
    "notes", "note", "documentation", "docs", "topic", "topics", "unknown", "none", "n-a",
})


STRUCTURAL_FOLDERS = frozenset({
    "src", "source", "sources", "app", "apps", "lib", "libs", "pkg", "packages", "docs", "doc",
    "skills", "skill", "references", "reference", "assets", "static", "public", "scripts",
    "test", "tests", "examples", "example", "components", "pages", "config", "utils", "util",
    "common", "shared", "core", "internal", "templates", "template", "archive", "old", "misc",
})
"""Folder names that describe a repository's layout, not its subject: never a topic's source."""


def norm_topic(t: str) -> str:
    t = _TOPIC.sub("-", t.strip().lower().replace(" ", "-").replace("_", "-")).strip("-")
    return re.sub(r"-{2,}", "-", t)[:40]


def _singular(word: str) -> str:
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 4 and word.endswith(("sses", "xes", "ches", "shes")):
        return word[:-2]
    if len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us", "is")):
        return word[:-1]
    return word


def variant_key(topic: str) -> str:
    """The same key for a topic's singular and plural spellings (on its last word)."""
    head, _, last = topic.rpartition("-")
    return f"{head}-{_singular(last)}" if head else _singular(last)


class TopicNamer:
    """Names topics consistently with the ones already in use.

    ``known`` lists the topics in use, most used first, so when two spellings of one subject
    exist the more common one wins."""

    def __init__(self, cfg: TopicsConfig, known: Iterable[str] = ()) -> None:
        self.aliases = {norm_topic(k): norm_topic(v) for k, v in cfg.aliases.items()}
        self.ignore = KIND_WORDS | PLACEHOLDERS | {norm_topic(t) for t in cfg.ignore}
        self.broad = {variant_key(norm_topic(t)) for t in cfg.broad}
        self.by_key: dict[str, str] = {}
        for t in known:
            name = self._clean(t)
            if name:
                self.by_key.setdefault(variant_key(name), name)
        # Topics in use, found by a folder name however it is written: "PriceWatch",
        # "price_watch" and "price-watch" all reach price-watch.
        self.by_compact = {variant_key(n).replace("-", ""): n for n in self.by_key.values()
                           if not self.is_broad(n)}

    def is_broad(self, topic: str) -> bool:
        return variant_key(topic) in self.broad

    def from_path(self, uri: str | None) -> str | None:
        """A topic already in use named by a folder of ``uri``, nearest the root first (the
        project, not the sub-folder), or None."""
        if not uri:
            return None
        folders = [p for p in re.split(r"[/\\]", uri)[:-1] if p and ":" not in p]
        for f in folders:
            spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "-", f)   # PriceWatch -> Price-Watch
            if norm_topic(f) in STRUCTURAL_FOLDERS:
                continue
            key = variant_key(norm_topic(spaced)).replace("-", "")
            t = self.by_compact.get(key)
            if t is not None:
                return t
        return None

    def _clean(self, raw: str) -> str | None:
        t = norm_topic(raw)
        t = self.aliases.get(t, t)
        return t if t and t not in self.ignore else None

    def name(self, raw: str) -> str | None:
        """The topic to use for ``raw``, or None when it names no subject."""
        t = self._clean(raw)
        if t is None:
            return None
        return self.by_key.setdefault(variant_key(t), t)

    def names(self, raws: Sequence[str], path: str | None = None) -> list[str]:
        """The topics to use for ``raws``; ``path`` is the unit's source, to look in when
        nothing specific is left."""
        out: list[str] = []
        for r in raws:
            t = self.name(r)
            if t and t not in out:
                out.append(t)
        specific = [t for t in out if not self.is_broad(t)]
        if specific:
            return specific
        found = self.from_path(path)
        return [found] if found else out


def ranked(counts: Counter[str]) -> list[str]:
    """Topics most used first (ties alphabetical), the order :class:`TopicNamer` expects."""
    return [t for t, _ in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))]


@dataclass
class TidyReport:
    units: int = 0
    """Units whose topics change."""
    renamed: Counter[tuple[str, str]] = field(default_factory=Counter)
    """(old, new) -> units."""
    dropped: Counter[str] = field(default_factory=Counter)
    """Topics removed because they name no subject -> units."""
    untopiced: int = 0
    """Units left with no topic (their only topics named no subject)."""
    from_path: int = 0
    """Units given a topic found in their source's path."""
    changes: int = 0
    """Pending changes whose proposed unit was renamed the same way."""
    briefs_archived: int = 0
    """Briefs of topics that no longer exist under that name; the next sleep rewrites them."""
    paths: list[Path] = field(default_factory=list)


def tidy_topics(app: App, *, apply: bool) -> TidyReport:
    """Apply the topic rules to every unit and pending change. Topics are metadata: versions
    are kept, so no pending decision goes stale, and the vectors are kept, since topics are
    not embedded. With ``apply`` false, only report what would change."""
    rep = TidyReport()
    units = [u for u in app.index.units(statuses=None) if u.kind != Kind.BRIEF]
    counts: Counter[str] = Counter(
        t for u in units if u.status == UnitStatus.ACTIVE for t in u.topics)
    namer = TopicNamer(app.cfg.topics, ranked(counts))

    def source(u: KnowledgeUnit) -> str | None:
        return u.sources[0].uri if u.sources else None

    for u in units:
        new = namer.names(u.topics, source(u))
        if new == u.topics:
            continue
        rep.units += 1
        for t in u.topics:
            n = namer.name(t)
            if n is None or n not in new:
                rep.dropped[t] += 1
            elif n != t:
                rep.renamed[(t, n)] += 1
        rep.from_path += any(t not in {namer.name(o) for o in u.topics} for t in new)
        rep.untopiced += not new
        if apply:
            fixed = u.model_copy(update={"topics": new})
            rep.paths.append(app.store.write(fixed))
            app.index.upsert_unit(fixed, None)

    for c in app.index.changes(status=ChangeStatus.PENDING):
        if c.unit is not None and \
                (new := namer.names(c.unit.topics, source(c.unit))) != c.unit.topics:
            rep.changes += 1
            if apply:
                c.unit = c.unit.model_copy(update={"topics": new})
                app.index.save_change(c)

    for b in app.index.units(kinds=[Kind.BRIEF.value]):
        if b.topics and namer.name(b.topics[0]) != b.topics[0]:
            rep.briefs_archived += 1
            if apply:
                gone = b.model_copy(update={"status": UnitStatus.ARCHIVED,
                                            "version": b.version + 1, "updated_at": utcnow()})
                rep.paths.append(app.save_unit(gone))

    if apply and rep.paths:
        app.store.commit(
            f"Tidy topics: {rep.units} units, {len(rep.renamed)} renames, "
            f"{len(rep.dropped)} topics dropped", rep.paths)
    return rep
