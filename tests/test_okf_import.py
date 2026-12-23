"""Importing Open Knowledge Format bundles: distill's own exports and bundles written by
other tools, read by the rules of OKF v0.3."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from distill.app import App, open_app
from distill.errors import DistillError
from distill.export import export_okf
from distill.fixtures.demo import ACME_SCRIPT, write_demo
from distill.model import ChangeStatus, Kind, KnowledgeUnit, Op, UnitStatus
from distill.okf_import import import_okf, okf_kind, parse_kinds, split_front_matter
from distill.sleep.cycle import run_sleep
from distill.sleep.review import approve
from distill.testing import ScriptedLLM
from distill.wake.embed import HashEmbedder
from distill.wake.ingest import ingest


@pytest.fixture
def fresh(tmp_path: Path) -> Iterator[App]:
    """A factory that has read nothing yet."""
    d = write_demo(tmp_path / "fresh", embedding="hash")
    a = open_app(config_path=d / "distill.yaml", llm=ScriptedLLM(ACME_SCRIPT),
                 embedder=HashEmbedder())
    yield a
    a.close()


def _write(root: Path, rel: str, text: str) -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


def _active(app: App) -> dict[str, KnowledgeUnit]:
    return {u.title: u for u in app.index.units(statuses=[UnitStatus.ACTIVE])}


def test_okf_kind_mapping() -> None:
    # distill's own types map back exactly ...
    assert okf_kind("Fact") == Kind.FACT
    assert okf_kind("Playbook") == Kind.PROCEDURE
    assert okf_kind("Data Access Guide") == Kind.DATA_ACCESS
    assert okf_kind("Decision") == Kind.DECISION
    assert okf_kind("Glossary Term") == Kind.GLOSSARY
    assert okf_kind("Topic Brief") == Kind.BRIEF
    # ... and other tools' types by their words.
    assert okf_kind("BigQuery Table") == Kind.DATA_ACCESS
    assert okf_kind("API Endpoint") == Kind.DATA_ACCESS
    assert okf_kind("Attested Computation") == Kind.DATA_ACCESS
    assert okf_kind("Runbook") == Kind.PROCEDURE
    assert okf_kind("How-to") == Kind.PROCEDURE
    assert okf_kind("ADR") == Kind.DECISION
    assert okf_kind("Metric") == Kind.GLOSSARY
    assert okf_kind("Reference") == Kind.FACT
    assert okf_kind("Overview") == Kind.FACT        # "view" only as a whole word
    assert okf_kind("Determination") == Kind.FACT   # "term" only as a whole word
    over = parse_kinds(["Reference = glossary"])
    assert okf_kind("reference", over) == Kind.GLOSSARY
    with pytest.raises(DistillError):
        parse_kinds(["Reference"])
    with pytest.raises(DistillError):
        parse_kinds(["Reference=recipe"])


def test_front_matter_rules() -> None:
    assert split_front_matter("# no front matter\n") == (None, "# no front matter\n")
    front, body = split_front_matter("---\ntype: Metric\n---\nBody\n")
    assert front == {"type": "Metric"} and body == "Body\n"
    with pytest.raises(ValueError):
        split_front_matter("---\ntype: Metric\n")       # never closed
    with pytest.raises(ValueError):
        split_front_matter("---\n- a list\n---\n")      # not a mapping


def test_round_trip_of_distill_export(app: App, fresh: App, tmp_path: Path) -> None:
    ingest(app)
    run_sleep(app)
    sup = next(c for c in app.index.changes(status=ChangeStatus.PENDING) if c.op == Op.SUPERSEDE)
    approve(app, sup.id, "finance-lead")
    bundle = tmp_path / "acme-okf"
    export_okf(app, bundle, include_history=True)

    dry = import_okf(fresh, bundle, dry_run=True)
    assert dry.by_kind and dry.okf_version == "0.3"
    assert dry.skipped["deprecated"] >= 1          # the superseded meal limit is history
    assert not fresh.index.units() and not fresh.index.changes()   # a dry run writes nothing

    rep = import_okf(fresh, bundle)
    assert rep.applied + rep.pending == sum(rep.by_kind.values())
    assert not rep.errors and not rep.warnings
    units = _active(fresh)
    # A human-approved concept carries a human verification: it applies on its own ...
    meal = units["Travel meal reimbursement limit"]
    assert meal.sources[0].uri.startswith("okf:acme-okf/facts/") 
    assert meal.sources[0].connector == "okf"                     
    # ... citing what the concept cites, with the quote its footnote carried.
    original = next(u for u in app.index.units(statuses=[UnitStatus.ACTIVE])
                    if u.title == "Travel meal reimbursement limit")
    assert [s.uri for s in meal.sources[1:]] == [s.uri for s in original.sources]
    assert meal.sources[1].quote == original.sources[0].quote.strip()
    assert meal.body == original.body.strip()                     
    # Concepts nobody verified wait for a reviewer, with the reason on file.
    pending = fresh.index.changes(status=ChangeStatus.PENDING)
    assert pending and all("Imported from OKF bundle acme-okf" in c.rationale for c in pending)
    assert any("unverified" in c.rationale for c in pending)

    before = len(fresh.index.changes())
    again = import_okf(fresh, bundle)
    assert again.unchanged == sum(rep.by_kind.values()) and not again.by_kind
    assert len(fresh.index.changes()) == before        # nothing proposed twice


BUNDLE = {
    "index.md": "---\nokf_version: \"0.3\"\ntitle: Kestrel Forge data\n---\n\n# Data\n",
    "README.md": "# Not a concept: no front matter\n",
    ".drafts/hidden.md": "---\ntype: Reference\n---\nNever read.\n",
    "tables/orders.md": """---
type: BigQuery Table
title: Orders table
description: One row per customer order.
resource: bigquery://kestrel-forge/sales/orders
tags: sales
sources:
  - id: schema-doc
    resource: https://docs.example.com/orders-schema
    title: Orders schema
    last_modified: 2026-03-02
  - title: a source with no resource
verified:
  by: human:priya
  at: 2026-03-05T10:00:00Z
generated:
  by: catalog-bot/2.1
  at: 2026-03-01T09:00:00Z
---

# Orders table

Orders are partitioned by order_date.[^schema-doc] Refunds live in
[the refunds table](refunds.md), not here. See [the warehouse guide](https://example.com/wh).
""",
    "tables/refunds.md": """---
type: BigQuery Table
title: Refunds table
generated:
  by: catalog-bot/2.1
  at: 2026-04-01T00:00:00Z
verified:
  - by: human:priya
    at: 2026-03-05T10:00:00Z
---
One row per refund, keyed by order_id.
""",
    "runbooks/restart-press.md": """---
type: Runbook
title: Restart the stamping press
status: draft
---
1. Lock out the press. 2. Reset the controller.
""",
    "old/legacy-terms.md": "---\ntype: Glossary Term\nstatus: deprecated\n---\nGone.\n",
    "briefs/sales.md": "---\ntype: Topic Brief\n---\nA summary.\n",
    "notes/stale.md": """---
type: Reference
title: Shift pattern
stale_after: 2020-01-01
verified: {by: "human:sam", at: 2019-06-01}
---
The plant runs three shifts.
""",
}


def test_foreign_bundle(fresh: App, tmp_path: Path) -> None:
    root = tmp_path / "kestrel"
    for rel, text in BUNDLE.items():
        _write(root, rel, text)

    rep = import_okf(fresh, root, acl=["engineering"])
    assert rep.okf_version == "0.3"
    # README.md has no front matter and .drafts is hidden: neither is a concept.
    assert rep.concepts == 6
    assert rep.skipped == {"deprecated": 1, "topic brief (the factory builds its own)": 1}
    assert rep.by_kind == {"data_access": 2, "procedure": 1, "fact": 1}
    assert rep.held == 2                                       # the draft and the stale one
    assert any("source 2 has no resource" in w for w in rep.warnings)

    units = {u.title: u for u in fresh.index.units()}
    orders = units["Orders table"]
    assert orders.kind == Kind.DATA_ACCESS
    assert orders.acl == ["engineering"]                       # set by the importer
    assert "the refunds table, not here" in orders.body        # bundle link -> plain text
    assert "](https://example.com/wh)" in orders.body          # external link kept
    assert "[^" not in orders.body and "# Orders table" not in orders.body
    assert "Resource: bigquery://kestrel-forge/sales/orders" in orders.body
    assert orders.topics == ["sales"]                          # a scalar tag is a list of one
    own, schema = orders.sources
    assert own.uri == "okf:kestrel/tables/orders.md"
    assert schema.uri == "https://docs.example.com/orders-schema"
    assert schema.quote == "Orders are partitioned by order_date."
    assert schema.timestamp is not None and schema.timestamp.year == 2026
    assert orders.generated_by == "okf:catalog-bot/2.1"
    # Human-reviewed (a bare mapping is a one-item list): applied without review.
    applied = {c.unit.title for c in fresh.index.changes(status=ChangeStatus.APPLIED)
               if c.unit is not None}
    assert "Orders table" in applied

    pending = {c.unit.title: c for c in fresh.index.changes(status=ChangeStatus.PENDING)
               if c.unit is not None}
    # Verified before it was last regenerated: the verification is not current.
    assert "unverified" in pending["Refunds table"].rationale
    assert "draft in the bundle" in pending["Restart the stamping press"].rationale
    assert "past its stale_after date" in pending["Shift pattern"].rationale


def test_import_options(fresh: App, tmp_path: Path) -> None:
    root = tmp_path / "kestrel"
    for rel, text in BUNDLE.items():
        _write(root, rel, text)

    # Folders are read in order, so the first concept is notes/stale.md (a Reference).
    mapped = import_okf(fresh, root, kinds=parse_kinds(["Reference=glossary"]), dry_run=True)
    assert mapped.by_kind == {"data_access": 2, "procedure": 1, "glossary": 1}
    first = import_okf(fresh, root, limit=1, review=True)
    assert first.by_kind == {"fact": 1} and first.left == 3
    assert first.pending == 1 and first.applied == 0           # --review holds everything
    rest = import_okf(fresh, root)
    assert rest.unchanged == 1 and sum(rest.by_kind.values()) == 3
    assert import_okf(fresh, root, again=True, dry_run=True).unchanged == 0

    # A changed concept is picked up again; unchanged ones are not.
    p = root / "tables" / "refunds.md"
    p.write_text(p.read_text(encoding="utf-8").replace("order_id", "order_id and sku"),
                 encoding="utf-8")
    third = import_okf(fresh, root)
    assert third.by_kind == {"data_access": 1} and third.unchanged == 3

    with pytest.raises(DistillError):
        import_okf(fresh, root / "tables" / "orders.md")
