"""Sleep stage 7 -- pruning: retire what the world has removed.

SLEEP resets its short-term parameters after consolidation; here the buffer chunks the run
read are already marked consolidated by the cycle. What remains is knowledge whose every
source has disappeared (the document was deleted, the repository file removed). That is
proposed for archiving -- never archived automatically, because "the doc was deleted" and
"the fact stopped being true" are different things a person should tell apart.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

from ..app import App
from ..model import Change, ChangeStatus, Kind, Op, UnitStatus, utcnow

STALE_AFTER = timedelta(days=365)


@dataclass
class PruneReport:
    archive_proposals: list[Change]
    stale_units: int


def prune(app: App, run_id: str) -> PruneReport:
    deleted = app.index.deleted_doc_ids()
    already = {
        t for c in app.index.changes(status=ChangeStatus.PENDING) if c.op == Op.ARCHIVE
        for t in c.target_ids
    }
    proposals: list[Change] = []
    stale = 0
    now = utcnow()
    for u in app.index.units(kinds=[k.value for k in Kind if k != Kind.BRIEF]):
        newest = u.newest_source_date()
        if newest is not None and now - newest > STALE_AFTER:
            stale += 1
        doc_ids = {s.doc_id for s in u.sources if s.doc_id}
        if not doc_ids or not doc_ids <= deleted or u.id in already:
            continue
        c = Change(
            run_id=run_id, op=Op.ARCHIVE,
            unit=u.model_copy(update={"status": UnitStatus.ARCHIVED, "version": u.version + 1,
                                      "updated_at": now}),
            target_ids=[u.id], target_versions={u.id: u.version},
            rationale="every source this unit cites has been deleted", confidence=0.5,
            needs_review=True,
        )
        app.index.save_change(c)
        proposals.append(c)
    return PruneReport(archive_proposals=proposals, stale_units=stale)
