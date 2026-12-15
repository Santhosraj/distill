"""Sleep stage 3 -- consolidation: reconcile each candidate with what is already known.

This is SLEEP's "consolidate without overwriting" in context form. A candidate never
replaces a unit in place: a change in the world becomes a *new* unit that supersedes the old
one (which stays on file, marked superseded), and a disagreement that dates cannot settle
becomes a CONTRADICT for a human, not a coin flip.

The consolidator keeps a working view of the store as this run has proposed to change it,
so the tenth restatement of a fact in one night's material merges into the unit the first
one created rather than adding nine duplicates. A change that builds on another change still
waiting for review records that dependency and waits with it.

Two guards sit on top of the model's choice:

* **dates** -- SUPERSEDE needs the candidate's evidence to be newer than the unit's. Older
  evidence describing a different state is history: it is filed as a superseded unit linked
  to the current one, which is left alone.
* **audiences** -- folding material into a unit must not change who can read it. If the
  candidate's audience differs from the unit's, MERGE and UPDATE become a separate unit (or
  nothing, if the unit already reaches everyone the candidate would), and SUPERSEDE becomes
  CONTRADICT so a reviewer decides.
"""

from __future__ import annotations

import json
import re
from datetime import datetime

import numpy as np
import numpy.typing as npt
import structlog

from ..app import App
from ..model import (
    Candidate,
    Change,
    Kind,
    KnowledgeUnit,
    Op,
    SourceRef,
    UnitStatus,
    utcnow,
)
from ..prompts import CONSOLIDATE_SYSTEM, consolidation_schema
from ..wake import acl as acl_mod
from .extract import still_unverified

log = structlog.get_logger(__name__)

_NON_BRIEF = [k.value for k in Kind if k != Kind.BRIEF]


def _merge_sources(a: list[SourceRef], b: list[SourceRef]) -> list[SourceRef]:
    seen = {(s.chunk_id or s.uri, s.quote) for s in a}
    out = list(a)
    for s in b:
        key = (s.chunk_id or s.uri, s.quote)
        if key not in seen:
            seen.add(key)
            out.append(s)
    return out


_NUM = re.compile(r"\d[\d,]*(?:\.\d+)?")
_STEP = re.compile(r"(?:^|(?<=\s))\d{1,2}[.)](?=\s)")


def _lost_numbers(candidate: str, merged: str) -> list[str]:
    """Numbers stated by the candidate that the merged body no longer contains."""
    have = {n.replace(",", "") for n in _NUM.findall(_STEP.sub(" ", merged))}
    return [n for n in _NUM.findall(_STEP.sub(" ", candidate)) if n.replace(",", "") not in have]


def _union(a: list[str], b: list[str]) -> list[str]:
    return list(dict.fromkeys([*a, *b]))


def _date(d: datetime | None) -> str | None:
    return d.strftime("%Y-%m-%d") if d is not None else None


class Consolidator:
    def __init__(self, app: App, run_id: str) -> None:
        self.app = app
        self.run_id = run_id
        self.working: dict[str, KnowledgeUnit] = {}
        self.vectors: dict[str, npt.NDArray[np.float32]] = {}
        self.pending_owner: dict[str, str] = {}
        """unit id -> id of the pending change that introduced or modified it this run."""

    # -- view of the store as this run has changed it ---------------------------------------

    def current(self, unit_id: str) -> KnowledgeUnit | None:
        return self.working.get(unit_id) or self.app.index.unit(unit_id)

    def related(self, cand: Candidate) -> list[tuple[KnowledgeUnit, float]]:
        cfg = self.app.cfg.sleep
        qv = self.app.embedder.embed([f"{cand.title}\n{cand.body}"])[0]
        scored: dict[str, float] = {}
        rowids, _, mat = self.app.index.unit_vectors([UnitStatus.ACTIVE], _NON_BRIEF)
        if rowids and mat.shape[1] == qv.shape[0]:
            sims = mat @ qv
            order = np.argsort(-sims)[: cfg.similar_k * 3]
            units = self.app.index.units_by_rowid([rowids[i] for i in order])
            for i in order:
                u = units.get(rowids[i])
                if u is not None:
                    scored[u.id] = float(sims[i])
        for uid, v in self.vectors.items():
            scored[uid] = max(scored.get(uid, -1.0), float(v @ qv))
        if cand.target_hint:
            scored[cand.target_hint] = 1.0
        out: list[tuple[KnowledgeUnit, float]] = []
        for uid, sim in sorted(scored.items(), key=lambda kv: -kv[1]):
            if sim < cfg.similarity_floor and uid != cand.target_hint:
                continue
            u = self.current(uid)
            if u is None or u.status != UnitStatus.ACTIVE or u.kind == Kind.BRIEF:
                continue
            out.append((u, sim))
            if len(out) >= cfg.similar_k:
                break
        return out

    def record(self, change: Change) -> None:
        """Fold a decided change into the working view."""
        u = change.unit
        pending = change.needs_review and change.op != Op.NOOP
        if change.op in (Op.ADD, Op.MERGE, Op.UPDATE, Op.SUPERSEDE) and u is not None:
            self._put(u)
            if pending:
                self.pending_owner[u.id] = change.id
        if change.op == Op.SUPERSEDE and u is not None:
            for t in change.target_ids:
                old = self.current(t)
                if old is not None:
                    self._put(old.model_copy(update={"status": UnitStatus.SUPERSEDED,
                                                     "superseded_by": u.id}))
                    if pending:
                        self.pending_owner[t] = change.id

    def _put(self, u: KnowledgeUnit) -> None:
        self.working[u.id] = u
        self.vectors[u.id] = self.app.embedder.embed([u.embed_text()])[0]

    # -- the decision ---------------------------------------------------------------------

    def _change(self, op: Op, unit: KnowledgeUnit | None, cand: Candidate,
                targets: list[KnowledgeUnit], rationale: str, confidence: float) -> Change:
        c = Change(
            run_id=self.run_id, op=op, unit=unit,
            target_ids=[t.id for t in targets],
            target_versions={t.id: t.version for t in targets},
            rationale=rationale, confidence=confidence, signal_id=cand.from_signal,
            quarantine=cand.quarantine,
        )
        # A detail the unit being merged into (or confirmed) already states is not new.
        c.unverified = still_unverified(
            cand.unverified, [f"{t.title}\n{t.body}" for t in targets]
            if op in (Op.MERGE, Op.UPDATE, Op.NOOP) else [], [self.app.cfg.org])
        if c.unverified:
            c.rationale = ("Not found in the cited sources: " + ", ".join(c.unverified[:8])
                           + ". " + c.rationale)
        if cand.quarantine:
            c.rationale = ("QUARANTINED: the source contains text addressed to AI systems "
                           "(possible prompt injection). " + c.rationale)
        for t in targets:
            owner = self.pending_owner.get(t.id)
            if owner is not None:
                c.depends_on = owner
                break
        return c

    def undecided(self, cand: Candidate, error: str) -> Change:
        """A candidate the model could not place (its reply timed out or was unusable): kept
        as its own unit, for a person to check against similar ones. Losing it would be
        silent; ending the sleep for it would cost every candidate after it."""
        return self._change(
            Op.ADD, cand.to_unit(), cand, [],
            f"The model could not compare this with similar units ({error}). Check it "
            "against them before approving: it may repeat or replace one.",
            cand.confidence)

    def decide(self, cand: Candidate) -> Change:
        related = self.related(cand)
        if not related:
            return self._change(Op.ADD, cand.to_unit(), cand, [],
                                "nothing similar in the knowledge store", cand.confidence)

        payload = {
            "candidate": {
                "kind": cand.kind.value, "title": cand.title, "body": cand.body,
                "evidence_date": _date(cand.newest_date()),
                "sources": [s.title or s.uri for s in cand.sources],
            },
            "existing": [
                {"id": u.id, "kind": u.kind.value, "title": u.title, "body": u.body,
                 "evidence_date": _date(u.newest_source_date()), "n_sources": len(u.sources),
                 "similarity": round(sim, 3)}
                for u, sim in related
            ],
        }
        by_id = {u.id: u for u, _ in related}
        out = self.app.llm.json(
            "strong", CONSOLIDATE_SYSTEM.format(org=self.app.cfg.org),
            json.dumps(payload, indent=1, ensure_ascii=False), consolidation_schema(list(by_id)),
            purpose="consolidate",
        )
        op = Op(out.op)
        targets = [by_id[t] for t in dict.fromkeys(out.target_ids) if t in by_id]
        rationale = out.rationale.strip()
        conf = min(1.0, max(0.0, out.confidence)) * 0.5 + cand.confidence * 0.5
        sim_of = {u.id: s for u, s in related}

        if op in (Op.MERGE, Op.UPDATE) and not targets:
            # Folding knowledge into a guessed unit can lose it; keeping it separate cannot.
            return self._change(Op.ADD, cand.to_unit(), cand, [],
                                f"model chose {op.value} without naming a unit; kept "
                                f"separate. {rationale}", conf)
        if op in (Op.SUPERSEDE, Op.CONTRADICT) and not targets:
            # These always go to a reviewer, so an inferred target costs nothing but a look.
            targets = [related[0][0]]
            rationale = f"(target inferred: the most similar unit) {rationale}"
            conf *= 0.8
        if op in (Op.MERGE, Op.UPDATE):
            floor = self.app.cfg.sleep.merge_similarity
            if sim_of.get(targets[0].id, 0.0) < floor:
                return self._change(
                    Op.ADD, cand.to_unit(), cand, [],
                    f"model chose {op.value} into {targets[0].id}, but similarity "
                    f"{sim_of.get(targets[0].id, 0.0):.2f} < {floor}; kept separate. "
                    f"{rationale}", conf)
        if op == Op.NOOP:
            draft = cand.to_unit().model_copy(update={"status": UnitStatus.DRAFT})
            return self._change(Op.NOOP, draft, cand, targets, rationale, conf)
        if op == Op.ADD:
            return self._change(Op.ADD, cand.to_unit(), cand, [], rationale, conf)

        target = targets[0]

        # -- date guard ------------------------------------------------------------------
        cand_date, unit_date = cand.newest_date(), target.newest_source_date()
        older = cand_date is not None and unit_date is not None and cand_date < unit_date
        if op in (Op.SUPERSEDE, Op.CONTRADICT) and older:
            hist = cand.to_unit().model_copy(update={
                "status": UnitStatus.SUPERSEDED, "superseded_by": target.id})
            return self._change(
                Op.ADD, hist, cand, [],
                f"historical: evidence ({_date(cand_date)}) predates current unit "
                f"{target.id} ({_date(unit_date)}); filed as superseded. {rationale}", conf)

        # -- audience guard --------------------------------------------------------------
        if not acl_mod.same_audience(target.acl, cand.acl):
            if op == Op.MERGE and acl_mod.covers(target.acl, cand.acl):
                draft = cand.to_unit().model_copy(update={"status": UnitStatus.DRAFT})
                return self._change(Op.NOOP, draft, cand, [target],
                                    f"already known to a wider audience via {target.id}", conf)
            if op in (Op.MERGE, Op.UPDATE):
                return self._change(
                    Op.ADD, cand.to_unit(), cand, [],
                    f"related to {target.id} but readable by a different audience; kept "
                    f"separate. {rationale}", conf)
            op = Op.CONTRADICT
            rationale = f"audiences differ from {target.id}; needs a reviewer. {rationale}"

        now = utcnow()
        if op in (Op.MERGE, Op.UPDATE):
            body = (out.body or "").strip() or target.body
            if op == Op.UPDATE and not (out.body or "").strip():
                op = Op.MERGE
            lost = _lost_numbers(cand.body, body)
            if lost:
                return self._change(
                    Op.ADD, cand.to_unit(), cand, [],
                    f"merging into {target.id} would drop {', '.join(lost)}; kept separate. "
                    f"{rationale}", conf)
            unit = target.model_copy(update={
                "title": (out.title or "").strip() or target.title if op == Op.UPDATE
                else target.title,
                "body": body,
                "sources": _merge_sources(target.sources, cand.sources),
                "topics": _union(target.topics, cand.topics)[:5],
                "entities": _union(target.entities, cand.entities)[:15],
                "confidence": max(target.confidence, cand.confidence),
                "version": target.version + 1,
                "updated_at": now,
                "generated_by": (self.app.llm.model_id("strong", "consolidate")
                                 if (out.body or "").strip() else target.generated_by),
            })
            return self._change(op, unit, cand, [target], rationale, conf)

        # SUPERSEDE or CONTRADICT: the candidate is the challenger.
        challenger = cand.to_unit()
        if out.title and out.title.strip():
            challenger.title = out.title.strip()
        if op == Op.SUPERSEDE:
            challenger.supersedes = [t.id for t in targets]
            return self._change(Op.SUPERSEDE, challenger, cand, targets, rationale, conf)
        challenger.status = UnitStatus.DRAFT
        return self._change(Op.CONTRADICT, challenger, cand, [target], rationale, conf)
