"""The ``distill`` command line."""

from __future__ import annotations

import json
import os
import shutil
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import structlog
import typer
from rich.console import Console
from rich.markdown import Markdown
from rich.panel import Panel
from rich.table import Table

from .app import App, open_app
from .config import (
    CONFIG_FILENAME,
    DEFAULT_CONFIG_YAML,
    NO_MODEL,
    load_config,
    models_block,
)
from .errors import DistillError
from .model import ADMIN, ChangeStatus, Signal, SignalKind, SignalStatus, UnitStatus

console = Console()
cli = typer.Typer(no_args_is_help=True, add_completion=False,
                  help="distill: an AI knowledge factory for your organization.")
review_cli = typer.Typer(no_args_is_help=True, help="Review the curator's proposed changes.")
eval_cli = typer.Typer(no_args_is_help=True, help="Measure answer quality and efficiency.")
export_cli = typer.Typer(no_args_is_help=True, help="Export knowledge to other formats.")
cli.add_typer(review_cli, name="review")
cli.add_typer(eval_cli, name="eval")
cli.add_typer(export_cli, name="export")
import_cli = typer.Typer(no_args_is_help=True, help="Bring in knowledge written elsewhere.")
cli.add_typer(import_cli, name="import")
topics_cli = typer.Typer(no_args_is_help=True, help="Keep topic names consistent.")
cli.add_typer(topics_cli, name="topics")
train_cli = typer.Typer(no_args_is_help=True,
                        help="Consolidate knowledge into model weights (LoRA).")
cli.add_typer(train_cli, name="train")

_state: dict[str, Any] = {"config": None}


def _configure_logging(verbose: bool) -> None:
    import logging

    structlog.configure(
        wrapper_class=structlog.make_filtering_bound_logger(
            logging.DEBUG if verbose else logging.WARNING),
        logger_factory=structlog.PrintLoggerFactory(file=sys.stderr),
    )


def _print_version(value: bool) -> None:
    if value:
        from . import __version__

        console.print(f"distill {__version__}")
        raise typer.Exit()


@cli.callback()
def _main(
    config: Path | None = typer.Option(None, "--config", "-c",
                                       help=f"Path to {CONFIG_FILENAME} (default: search upward)."),
    verbose: bool = typer.Option(False, "--verbose", "-v"),
    version: bool = typer.Option(False, "--version", is_eager=True, callback=_print_version,
                                 help="Print the version and exit."),
) -> None:
    _state["config"] = config
    _configure_logging(verbose)


@contextmanager
def _app() -> Iterator[App]:
    app = open_app(config_path=_state["config"])
    try:
        yield app
    finally:
        app.close()


def _groups(as_: str | None) -> list[str]:
    return [g.strip() for g in as_.split(",") if g.strip()] if as_ else [ADMIN]


def _who() -> str:
    return os.environ.get("USERNAME") or os.environ.get("USER") or "cli"


# -- setup ----------------------------------------------------------------------------------

@cli.command()
def init(
    directory: Path = typer.Argument(Path("."), help="Folder for the new knowledge factory."),
    org: str = typer.Option("My organization", help="Organization name used in prompts."),
    model: str | None = typer.Option(None, help="The model that does the work: any model your "
                                     "server has (e.g. from `ollama list`). No default."),
) -> None:
    """Create a distill.yaml and an empty docs/ folder."""
    directory.mkdir(parents=True, exist_ok=True)
    cfg_path = directory / CONFIG_FILENAME
    if cfg_path.exists():
        raise DistillError(f"{cfg_path} already exists")
    cfg_path.write_text(DEFAULT_CONFIG_YAML.replace("{org}", org)
                        .replace("{models}", models_block(model)), encoding="utf-8")
    (directory / "docs").mkdir(exist_ok=True)
    console.print(f"Created [bold]{cfg_path}[/]. Put documents in {directory / 'docs'} (or "
                  "point sources: at your folders), set auth: owners to yourself, then run "
                  "[bold]distill serve[/] -- it reads and curates on its own.")


@cli.command()
def demo(
    directory: Path = typer.Argument(..., help="Empty folder to create the Acme demo in."),
    offline: bool = typer.Option(False, "--offline",
                                 help="Also ingest and sleep with a scripted model (no LLM "
                                      "server needed), to see the pipeline end to end."),
    model: str | None = typer.Option(None, help="The model to run it with (any model your "
                                     "server has). Not needed with --offline."),
) -> None:
    """Create the Acme demo organization (planted policy change, contradiction, private fact)."""
    from .fixtures.demo import ACME_SCRIPT, write_demo
    from .testing import ScriptedLLM
    from .wake.ingest import ingest

    write_demo(directory, embedding="hash" if offline else None, model=model)
    console.print(f"Acme demo written to [bold]{directory}[/].")
    if not offline:
        console.print(f"Next: cd {directory}; distill doctor; distill serve   (it ingests and "
                      "sleeps on its own)")
        return
    app = open_app(config_path=directory / CONFIG_FILENAME, llm=ScriptedLLM(ACME_SCRIPT))
    try:
        for st in ingest(app):
            console.print(f"ingest {st.source}: {st.new_or_changed} docs, {st.chunks} chunks, "
                          f"{st.redactions} secrets redacted")
        from .sleep.cycle import run_sleep

        rep = run_sleep(app, progress=lambda m: console.print(f"[dim]{m}[/]"))
        _print_sleep(rep)
    finally:
        app.close()
    console.print(f"\nTry: cd {directory}; distill review list; distill units\n"
                  "Permissions: distill search --as everyone \"acquisition\" finds nothing "
                  "(it is leadership-only); --as everyone,leadership finds it.")


@cli.command()
def doctor() -> None:
    """Check the configuration, every model provider, each role's model and each pipeline
    step's routing, and the embedder."""
    from .config import PURPOSE_ROLES
    from .llm import LLMRouter
    from .wake.embed import make_embedder

    cfg = load_config(_state["config"])
    console.print(f"config: {cfg.root / CONFIG_FILENAME}")
    console.print(f"data:   {cfg.data_path}")
    for s in cfg.sources:
        where = s.path if s.path else s.options
        ok = s.path.exists() if s.path else True
        console.print(f"source {s.name} ({s.type}, acl={s.acl}): {where} "
                      + ("[green]ok[/]" if ok else "[red]missing[/]"))
    llm = LLMRouter(cfg.llm)
    available: dict[str, list[str] | None] = {}
    failed = False
    for name in {ref.provider for ref in cfg.llm.models.values()}:
        ep = llm.endpoint(name)
        try:
            available[name] = llm.ping(name)
            console.print(f"provider {name} ({ep.api}, {ep.cfg.base_url}): [green]reachable[/]")
        except DistillError as e:
            available[name] = None
            failed = True
            console.print(f"[red]provider {name}: {e}[/]")
    for role, ref in cfg.llm.models.items():
        have = available.get(ref.provider)
        if have is None:
            state = "[red]provider unreachable[/]"
        elif not have or ref.model in have or f"{ref.model}:latest" in have:
            state = "[green]available[/]"  # an empty listing: the server does not enumerate
        else:
            pull = (f" -- run `ollama pull {ref.model}`"
                    if llm.endpoint(ref.provider).api == "ollama" else "")
            state = f"[yellow]not listed by the provider{pull}[/]"
        console.print(f"  role {role}: {ref.id} {state}")
    if not cfg.llm.models:
        console.print(f"  [red]{NO_MODEL}[/]")
    else:
        steps = ", ".join(f"{p}->{cfg.llm.role_for(r, p)}" for p, r in PURPOSE_ROLES.items())
        console.print(f"  steps: {steps}")
    try:
        emb = make_embedder(cfg.embedding)
        emb.embed(["distill doctor"])
        console.print(f"embeddings: [green]{emb.name}[/]")
    except Exception as e:  # a diagnostic: report whatever went wrong
        failed = True
        console.print(f"[red]embeddings ({cfg.embedding.provider}): {e}[/]")
    if failed:
        raise typer.Exit(1)


# -- wake & sleep ---------------------------------------------------------------------------

@cli.command("ingest")
def ingest_cmd(source: list[str] = typer.Option(None, "--source", "-s",
                                                help="Only these sources.")) -> None:
    """Pull configured sources into the episodic buffer (no LLM calls)."""
    from .auto import factory_lock
    from .wake.ingest import ingest

    with _app() as app, factory_lock(app, "ingest (command line)"):
        t = Table("source", "seen", "new/changed", "unchanged", "deleted", "chunks", "redacted")
        stats = ingest(app, source or None)
        for st in stats:
            t.add_row(st.source, str(st.seen), str(st.new_or_changed), str(st.unchanged),
                      str(st.deleted), str(st.chunks), str(st.redactions))
        console.print(t)
        for st in stats:
            for note in st.notes:
                console.print(f"[yellow]{st.source}:[/] {note}")
        pending = app.index.count_chunks().get("pending", 0)
        console.print(f"{pending} chunks waiting in the buffer for the next "
                      "[bold]distill sleep[/].")


def _print_sleep(rep: Any) -> None:
    ops = ", ".join(f"{k} {v}" for k, v in sorted(rep.ops.items())) or "none"
    lines = [
        f"run {rep.run_id}",
        f"read {rep.chunks_read} chunks in {rep.batches} batches ({rep.chunks_skipped} trivial "
        f"skipped)",
        f"candidates {rep.candidates} ({rep.ungrounded_dropped} dropped as ungrounded), "
        f"signals used {rep.signals_used}",
        f"decisions: {ops}",
        f"applied {rep.applied}, waiting for review {rep.pending} "
        f"(incl. {rep.archive_proposals} archive proposals)",
        f"briefs refreshed {rep.briefs}, probes created {rep.probes_created}",
    ]
    if rep.rehearsal is not None and rep.rehearsal.sampled:
        r = rep.rehearsal
        lines.append(f"rehearsal: {r.passed}/{r.sampled} probes passed, "
                     f"{len(r.regressions)} regressions"
                     + (" -- [red]retention regression opened[/]" if r.regression_opened else ""))
    if rep.commit:
        lines.append(f"knowledge commit {rep.commit}")
    for e in rep.errors:
        lines.append(f"[red]error:[/] {e}")
    console.print(Panel("\n".join(lines), title="sleep"))


@cli.command("sleep")
def sleep_cmd(
    max_chunks: int | None = typer.Option(None, help="Read at most this many buffer chunks."),
    briefs: bool = typer.Option(True, help="Refresh topic briefs for changed topics."),
    rehearsal: bool = typer.Option(True, help="Generate probes and check retention."),
) -> None:
    """Run the curator now: consolidate the buffer and open flags into knowledge.
    (`distill serve` does this on its own; this is for running it by hand.)"""
    from .auto import factory_lock
    from .sleep.cycle import run_sleep

    with _app() as app, factory_lock(app, "sleep (command line)"):
        rep = run_sleep(app, max_chunks=max_chunks, briefs=briefs, rehearsal=rehearsal,
                        progress=lambda m: console.print(f"[dim]{m}[/]"))
        _print_sleep(rep)


# -- review ---------------------------------------------------------------------------------

@review_cli.command("list")
def review_list(all_: bool = typer.Option(False, "--all", help="Include decided changes.")) -> None:
    """List changes waiting for review."""
    with _app() as app:
        changes = app.index.changes(status=None if all_ else ChangeStatus.PENDING)
        if not all_:
            changes = [c for c in changes if c.needs_review]
        t = Table("id", "op", "status", "title", "targets", "conf", "note")
        for c in changes:
            t.add_row(c.id, c.op.value, c.status.value, c.title[:60], ", ".join(c.target_ids),
                      f"{c.confidence:.2f}",
                      ("after " + c.depends_on) if c.depends_on else (c.note or "")[:40])
        console.print(t)
        gaps = [s for s in app.index.signals(SignalStatus.OPEN)]
        if gaps:
            console.print(f"\n{len(gaps)} open knowledge gaps (flags without a suggested fix, "
                          "unanswered questions): [bold]distill gaps[/]")
        if app.index.get_meta("regression_open"):
            console.print("[red]A retention regression is open; auto-apply is paused. "
                          "Inspect, then `distill review clear-regression`.[/]")


@review_cli.command("show")
def review_show(change_id: str) -> None:
    """Show a proposed change next to what it would replace."""
    from .sleep.review import describe

    with _app() as app:
        c = app.index.change(change_id)
        if c is None:
            raise DistillError(f"no change {change_id}")
        d = describe(app, c)
        console.print(Panel(f"{c.op.value} | {c.status.value} | confidence {c.confidence:.2f}\n"
                            f"{c.rationale}", title=c.id))
        for t in d["targets"]:  # type: ignore[attr-defined]
            _print_unit(t, title=f"current {t.id} v{t.version}")
        if c.unit is not None:
            _print_unit(c.unit, title="proposed")


@review_cli.command("approve")
def review_approve(
    change_id: str,
    by: str = typer.Option(None, help="Reviewer name (default: OS user)."),
    note: str | None = typer.Option(None),
    body: str | None = typer.Option(None, help="Replace the proposed body before applying."),
) -> None:
    """Apply a pending change."""
    from .sleep.review import approve

    with _app() as app:
        c = approve(app, change_id, by or _who(), body=body, note=note)
        console.print(f"[green]applied[/] {c.op.value} {c.title}")


@review_cli.command("reject")
def review_reject(change_id: str, by: str = typer.Option(None),
                  note: str | None = typer.Option(None)) -> None:
    """Reject a pending change (and mark changes built on it stale)."""
    from .sleep.review import reject

    with _app() as app:
        c = reject(app, change_id, by or _who(), note)
        console.print(f"[yellow]rejected[/] {c.op.value} {c.title}")


@review_cli.command("clear-regression")
def review_clear_regression() -> None:
    """Resume auto-apply after inspecting a retention regression."""
    with _app() as app:
        app.index.set_meta("regression_open", None)
        console.print("retention regression cleared; auto-apply resumes next sleep")


# -- reading --------------------------------------------------------------------------------

def _print_unit(u: Any, title: str | None = None) -> None:
    head = (f"{u.kind.value} | {u.status.value} | v{u.version} | acl={','.join(u.acl)} | "
            f"topics={','.join(u.topics)}")
    if u.superseded_by:
        head += f" | superseded by {u.superseded_by}"
    head += f"\nby {u.generated_by or 'unknown'}" + (f" | owner {u.owner}" if u.owner else "")
    if u.verified_by and u.last_verified:
        head += f" | verified by {u.verified_by} {u.last_verified:%Y-%m-%d}"
    src = "\n".join(
        f"  - {s.title or s.uri}" + (f" ({s.timestamp:%Y-%m-%d})" if s.timestamp else "")
        + (f': "{s.quote[:100]}"' if s.quote else "")
        for s in u.sources[:6]
    )
    console.print(Panel(f"[dim]{head}[/]\n\n{u.body}\n\n[dim]sources:\n{src}[/]",
                        title=title or f"{u.title} ({u.id})"))


@cli.command()
def ask(
    question: str,
    as_: str | None = typer.Option(None, "--as", help="Comma-separated groups to ask as."),
    no_briefs: bool = typer.Option(False, "--no-briefs"),
) -> None:
    """Answer a question from the knowledge base, with citations."""
    from .serve.answer import answer

    with _app() as app:
        a = answer(app, question, _groups(as_), use_briefs=not no_briefs, reporter=_who())
        console.print(Markdown(a.text))
        for c in a.citations:
            console.print(f"[dim][{c.n}] {c.kind} {c.title} ({c.id})"
                          + (f" {c.uri}" if c.uri else "") + "[/]")
        console.print(f"[dim]{a.latency_ms} ms, {a.prompt_tokens or '?'} prompt tokens[/]")


@cli.command()
def search(
    query: str,
    as_: str | None = typer.Option(None, "--as"),
    raw: bool = typer.Option(False, "--raw", help="Search the unconsolidated buffer instead."),
    k: int = typer.Option(8),
) -> None:
    """Search knowledge units (or the raw buffer)."""
    from .store.search import search_chunks, search_units

    with _app() as app:
        if raw:
            for h in search_chunks(app.index, app.embedder, query, _groups(as_), k=k):
                console.print(f"[bold]{h.chunk.doc_title}[/] [dim]{h.chunk.doc_uri} "
                              f"sim={h.similarity:.2f}[/]\n{h.chunk.text[:300]}\n")
            return
        hits = search_units(app.index, app.embedder, query, _groups(as_), k=k)
        if not hits:
            console.print("no results")
        for uh in hits:
            u = uh.unit
            console.print(f"[bold]{u.title}[/] [dim]{u.id} {u.kind.value} "
                          f"sim={uh.similarity:.2f}[/]"
                          f"\n{u.body[:300]}\n")


@cli.command()
def units(
    kind: str | None = typer.Option(None),
    topic: str | None = typer.Option(None),
    status: str = typer.Option("active", help="active, superseded, archived, draft or all"),
) -> None:
    """List knowledge units."""
    with _app() as app:
        statuses = None if status == "all" else [UnitStatus(status)]
        us = app.index.units(statuses=statuses, kinds=[kind] if kind else None, topic=topic)
        t = Table("id", "kind", "status", "title", "topics", "acl", "v", "sources")
        for u in us:
            t.add_row(u.id, u.kind.value, u.status.value, u.title[:60], ",".join(u.topics),
                      ",".join(u.acl), str(u.version), str(len(u.sources)))
        console.print(t)


@cli.command()
def show(unit_id: str) -> None:
    """Show one knowledge unit with its sources and history links."""
    with _app() as app:
        u = app.index.unit(unit_id)
        if u is None:
            raise DistillError(f"no unit {unit_id}")
        _print_unit(u)
        for sid in u.supersedes:
            old = app.index.unit(sid)
            if old:
                console.print(f"[dim]supersedes {old.id}: {old.title} -- {old.body[:120]}[/]")


@cli.command()
def flag(
    what: str = typer.Argument(..., help="What is missing or wrong."),
    suggest: str | None = typer.Option(None, help="The corrected knowledge, if you know it."),
    unit: str | None = typer.Option(None, help="The unit that is wrong, if any."),
    by: str | None = typer.Option(None),
    as_: str | None = typer.Option(None, "--as", help="Audience of the flag (default everyone)."),
) -> None:
    """Report missing or wrong knowledge for the next sleep."""
    with _app() as app:
        s = Signal(kind=SignalKind.FLAG, text=what, suggested_update=suggest, unit_id=unit,
                   reporter=by or _who(), acl=_groups(as_) if as_ else ["everyone"])
        app.index.add_signal(s)
        console.print(f"flag {s.id} recorded; the next sleep will consider it")


@cli.command()
def gaps() -> None:
    """List open signals: flags without a fix and questions nobody could answer."""
    with _app() as app:
        t = Table("id", "kind", "reporter", "text", "when")
        for s in app.index.signals(SignalStatus.OPEN):
            t.add_row(s.id, s.kind.value, s.reporter, s.text[:80], f"{s.created_at:%Y-%m-%d}")
        console.print(t)


# -- people: write, steward, keep up, find who knows ------------------------------------------

def _report_change(c: Any) -> None:
    if c.needs_review:
        console.print(f"{c.op.value} {c.id} waits for a reviewer: distill review show {c.id}")
    else:
        console.print(f"{c.op.value} applied: {c.unit.id if c.unit else ''} {c.title}")


@cli.command()
def write(
    title: str = typer.Option(..., help="What this knowledge is about."),
    body: str | None = typer.Option(None, help="The knowledge itself (or --file)."),
    file: Path | None = typer.Option(None, "--file", help="Read the body from a file."),
    kind: str = typer.Option("fact", help="fact, procedure, data_access, decision, glossary"),
    topic: list[str] = typer.Option(None, "--topic"),
    acl: str = typer.Option("everyone", help="Comma-separated groups that may read it."),
    owner: str | None = typer.Option(None),
    by: str | None = typer.Option(None, help="Author (default: your user name)."),
    as_: str | None = typer.Option(None, "--as", help="Groups you write as (default: admin)."),
) -> None:
    """Write knowledge directly. Reviewers' writes apply at once; others' wait for review."""
    from .model import Kind
    from .people.authoring import write_unit

    text = file.read_text(encoding="utf-8") if file else body
    if not text:
        raise DistillError("give the knowledge with --body or --file")
    with _app() as app:
        c = write_unit(app, author=by or _who(), groups=_groups(as_), title=title, body=text,
                       kind=Kind(kind), topics=topic or [], owner=owner,
                       acl=[g.strip() for g in acl.split(",") if g.strip()])
        _report_change(c)


@cli.command()
def edit(
    unit_id: str,
    body: str | None = typer.Option(None),
    file: Path | None = typer.Option(None, "--file"),
    title: str | None = typer.Option(None),
    note: str | None = typer.Option(None, help="Why: becomes part of the history."),
    by: str | None = typer.Option(None),
    as_: str | None = typer.Option(None, "--as"),
) -> None:
    """Correct a unit. Makes a new version; the old one stays in history."""
    from .people.authoring import edit_unit

    text = file.read_text(encoding="utf-8") if file else body
    with _app() as app:
        c = edit_unit(app, unit_id, author=by or _who(), groups=_groups(as_), body=text,
                      title=title, note=note)
        _report_change(c)


@cli.command()
def verify(unit_id: str, by: str | None = typer.Option(None),
           note: str | None = typer.Option(None)) -> None:
    """Confirm a unit is still true as written (resets its review clock)."""
    from .people.lifecycle import verify as do

    with _app() as app:
        u = do(app, unit_id, by=by or _who(), groups=[ADMIN], note=note)
        console.print(f"verified {u.id}: {u.title}")


@cli.command()
def own(unit_id: str, owner: str, by: str | None = typer.Option(None)) -> None:
    """Make someone (a person or a team) answerable for a unit."""
    from .people.lifecycle import set_owner

    with _app() as app:
        u = set_owner(app, unit_id, owner, by=by or _who(), groups=[ADMIN])
        console.print(f"{u.id} is now owned by {owner}")


@cli.command()
def stale(owner: str | None = typer.Option(None, help="Only this owner's units."),
          as_: str | None = typer.Option(None, "--as")) -> None:
    """Units overdue for re-confirmation, most overdue first."""
    from .people.lifecycle import stale_units

    with _app() as app:
        t = Table("id", "title", "owner", "last confirmed", "overdue (days)")
        for s in stale_units(app, _groups(as_), owner=owner):
            t.add_row(s.unit.id, s.unit.title[:60], s.owner or "-",
                      f"{s.fresh_since:%Y-%m-%d}", str(s.overdue_days))
        console.print(t)


@cli.command()
def digest(days: int = typer.Option(7), as_: str | None = typer.Option(None, "--as"),
           out: Path | None = typer.Option(None, help="Write Markdown here instead.")) -> None:
    """What the organization learned and changed its mind about, and what needs people."""
    from .people.digest import build_digest

    with _app() as app:
        md = build_digest(app, _groups(as_), days).to_markdown(app.cfg.org)
    if out:
        out.write_text(md, encoding="utf-8")
        console.print(f"wrote {out}")
    else:
        console.print(Markdown(md))


@cli.command()
def experts(query: str, as_: str | None = typer.Option(None, "--as"),
            k: int = typer.Option(5)) -> None:
    """Who knows about this? People ranked by what they wrote, own, verified and reviewed."""
    from .people.experts import find_experts

    with _app() as app:
        found = find_experts(app, query, _groups(as_), k=k)
        if not found:
            console.print("nobody yet -- no curated knowledge on this has a known author")
        for e in found:
            roles = ", ".join(f"{r} {n}" for r, n in sorted(e.roles.items()))
            console.print(f"[bold]{e.name}[/] [dim]({roles})[/] -- " + "; ".join(e.units[:3]))


@cli.command()
def history(unit_id: str) -> None:
    """Every version, approval and verification a unit went through."""
    with _app() as app:
        u = app.index.unit(unit_id)
        if u is None:
            raise DistillError(f"no unit {unit_id}")
        for h in app.store.history(u):
            console.print(f"{h['date']} {h['commit']} {h['message']}")


@cli.command()
def context(as_: str | None = typer.Option(None, "--as", help="Groups to build it for "
                                            "(default: serve.default_groups)."),
            max_chars: int | None = typer.Option(None)) -> None:
    """Print the injected context agents get at the start of a session."""
    from .serve.context import build_context

    with _app() as app:
        groups = [g.strip() for g in as_.split(",")] if as_ else app.cfg.serve.default_groups
        console.print(build_context(app, groups, max_chars=max_chars), markup=False,
                      highlight=False)


@cli.command()
def trace(file: Path, agent: str = typer.Option("agent", help="Who ran the session."),
          as_: str = typer.Option("everyone", "--as", help="Groups that may read what it "
                                  "yields (comma-separated)."),
          fmt: str = typer.Option("auto", "--format",
                                  help="auto, claude_code, messages or text")) -> None:
    """Queue an agent session transcript for the curator (it learns from it on the next
    sleep; what it yields waits for a reviewer)."""
    from .wake.ingest import IngestStats, ingest_document
    from .wake.traces import trace_document

    with _app() as app:
        doc = trace_document(agent=agent, session_id=file.stem,
                             transcript=file.read_text(encoding="utf-8", errors="replace"),
                             acl=[g.strip() for g in as_.split(",")], fmt=fmt,
                             max_chars=app.cfg.traces.max_chars)
        if doc is None:
            console.print("Nothing to learn from: no person speaks in this transcript.")
            return
        st = IngestStats(source=doc.source)
        ingest_document(app, doc, st)
        console.print(f"queued {doc.title!r}: {st.chunks} chunks, {st.redactions} secrets "
                      "redacted" if st.new_or_changed else "already queued (unchanged)")


@cli.command()
def status() -> None:
    """Show the state of the factory: buffer, knowledge, review queue, recent runs, and when
    it next ingests and sleeps on its own."""
    from .auto import next_scheduled as next_nightly
    from .auto import plan, read_state
    from .eval.metrics import collect

    with _app() as app:
        m = collect(app)
        st = read_state(app)
        nxt = next_nightly(app.cfg.auto, st.now)
        m["auto"] = {"enabled": app.cfg.auto.enabled,
                     "busy": app.index.get_meta("factory_busy"),
                     "last_ingest_at": st.last_ingest, "last_sleep_at": st.last_sleep,
                     "next_nightly_sleep": nxt, "sleep_due_now": plan(app.cfg.auto, st)[1]}
        console.print_json(json.dumps(m, default=str))


@cli.command()
def reindex() -> None:
    """Rebuild the unit index and all vectors from the knowledge store (e.g. new embedder)."""
    from .store.index import to_blob

    cfg = load_config(_state["config"])
    from .store.index import Index
    from .wake.embed import make_embedder

    index = Index(cfg.db_path)
    emb = make_embedder(cfg.embedding)
    from .store.git_store import GitStore

    store = GitStore(cfg.knowledge_path)
    index.clear_units()
    n = 0
    for u in store.iter_units():
        index.upsert_unit(u, emb.embed([u.embed_text()])[0])
        n += 1
    rows = index._q(
        "SELECT c.id, c.text, d.title FROM chunks c JOIN documents d ON d.id=c.doc_id")
    for r in rows:
        v = emb.embed([f"{r['title']}\n{r['text']}"])[0]
        index._x("UPDATE chunks SET embedding=? WHERE id=?", (to_blob(v), r["id"]))
    index.set_meta("embedder", emb.name)
    index.close()
    console.print(f"reindexed {n} units and {len(rows)} chunks with {emb.name}")


# -- serving --------------------------------------------------------------------------------

@cli.command()
def serve(
    host: str | None = typer.Option(None),
    port: int | None = typer.Option(None),
    no_auth: bool = typer.Option(False, "--no-auth",
                                 help="Accept unauthenticated callers with default_groups."),
    auto: bool | None = typer.Option(None, "--auto/--no-auto",
                                     help="Ingest and sleep on schedule (default: auto.enabled)."),
) -> None:
    """Run the knowledge factory: it ingests and sleeps on its own, serves agents over MCP
    (/mcp) and REST (/api), and serves the web app where people review and correct."""
    import uvicorn

    from .auto import Automation, next_scheduled
    from .serve.api import create_app

    cfg = load_config(_state["config"])
    bind = host or cfg.serve.host
    cfg.serve.host = bind       # the MCP endpoint's rebinding guard follows the real address
    app = open_app(cfg)
    local = bind in ("127.0.0.1", "localhost", "::1")
    if no_auth and not local:
        console.print("[yellow]--no-auth on a non-loopback address: anonymous callers get "
                      "default_groups only and cannot review.[/]")
    run_auto = cfg.auto.enabled if auto is None else auto
    automation = Automation(app) if run_auto else None
    api = create_app(app, no_auth=no_auth, local_admin=no_auth and local, automation=automation)
    base = f"http://{bind}:{port or cfg.serve.port}"
    console.print(f"distill on [bold]{base}[/]")
    console.print(f"  agents   MCP  {base}/mcp   REST {base}/api  (spec {base}/docs)")
    console.print(f"  people   web  {base}/")
    if automation is not None:
        nxt = next_scheduled(cfg.auto, automation_now())
        console.print(f"  factory  ingests every {cfg.auto.ingest_every_minutes:g} min; sleeps "
                      + (f"nightly at {cfg.auto.sleep_at} (next {nxt:%a %H:%M})" if nxt
                         else "on triggers only")
                      + (f", or once {cfg.auto.sleep_when_buffer} new chunk(s) wait"
                         if cfg.auto.sleep_when_buffer else "")
                      + ("; notifications on" if automation.notify else
                         "; no webhook set (auto.notify_webhook_env)"))
    else:
        console.print("  factory  automation off: run `distill ingest` / `distill sleep` "
                      "yourself")
    from .serve.loop import LOOP

    uvicorn.run(api, host=bind, port=port or cfg.serve.port, log_level="warning", loop=LOOP)


def automation_now() -> Any:
    from .model import utcnow

    return utcnow()


@cli.command()
def mcp(
    url: str | None = typer.Option(
        None, "--url", envvar="DISTILL_URL",
        help="Bridge to a remote factory at this URL (its REST API, with --key). Nothing "
             "is needed locally but this command."),
    key: str | None = typer.Option(None, "--key", envvar="DISTILL_KEY",
                                   help="Your key for the remote factory."),
    groups: str | None = typer.Option(
        None, "--groups",
        help="Local mode: comma-separated groups this agent may read (default: "
             "serve.default_groups, i.e. public knowledge)."),
    name: str = typer.Option("mcp-agent", "--name",
                             help="Local mode: how this agent's questions and flags are "
                                  "attributed."),
) -> None:
    """Run an MCP server on stdio, for clients that only launch local commands (Claude
    Desktop, some IDEs and frameworks). Clients that speak HTTP should use <url>/mcp.

    With --url it is a bridge: the tools call the remote factory with your key, so what you
    read is what your key allows. Without --url it serves this machine's data folder directly
    as fixed --groups (anyone who can run it can already read that folder)."""
    if url:
        from .serve.mcp_bridge import run_bridge

        run_bridge(url, key)
        return
    from .serve.mcp_server import run

    run(_state["config"], [g.strip() for g in groups.split(",") if g.strip()] if groups
        else None, name)


# -- connecting agents ----------------------------------------------------------------------

keys_cli = typer.Typer(help="Issue and revoke keys for agents and people.", no_args_is_help=True)
cli.add_typer(keys_cli, name="keys")


@keys_cli.command("add")
def keys_add(name: str = typer.Argument(..., help="Who holds it, e.g. claude-code, "
                                        "support-bot, priya-laptop."),
             groups: str = typer.Option("everyone", help="Comma-separated groups it reads."),
             note: str = typer.Option("", help="What it is for.")) -> None:
    """Issue a key. It is shown once; only its hash is stored."""
    with _app() as app:
        rec, secret = app.keys.add(name, groups.split(","), by=_who(), by_groups=[ADMIN],
                                   note=note)
        console.print(f"key for [bold]{rec.name}[/] (reads: {', '.join(rec.groups)}):\n")
        console.print(secret, markup=False, highlight=False)
        console.print("\n[dim]Shown once. Next: distill connect <platform> --key <key>[/]")


@keys_cli.command("list")
def keys_list() -> None:
    """Keys that can connect: issued ones and those in serve.api_keys."""
    with _app() as app:
        t = Table("name", "reads", "issued", "by", "status")
        for k in app.cfg.serve.api_keys:
            t.add_row(k.name, ", ".join(k.groups), "(config)", "", "env " + k.key_env)
        for r in app.keys.all():
            t.add_row(r.name, ", ".join(r.groups), r.created_at[:10], r.created_by,
                      "revoked " + r.revoked_at[:10] if r.revoked_at else f"{r.prefix}…")
        console.print(t)


@keys_cli.command("revoke")
def keys_revoke(name: str) -> None:
    """Revoke an issued key; it stops working immediately."""
    with _app() as app:
        app.keys.revoke(name)
        console.print(f"revoked {name}")


@cli.command()
def connect(
    platform: str | None = typer.Argument(
        None, help="claude-code, claude-desktop, claude-ai, cursor, vscode, mcp, "
                   "claude-agent-sdk, openai-agents, langchain, function-calling, rest. "
                   "Omit to list them."),
    url: str | None = typer.Option(None, "--url", envvar="DISTILL_URL",
                                   help="The factory's URL (default: this config's server)."),
    key: str | None = typer.Option(None, "--key", envvar="DISTILL_KEY",
                                   help="The key to connect with."),
    issue: str | None = typer.Option(None, "--issue", help="Issue a new key with this name "
                                     "first (needs this factory's data folder)."),
    groups: str = typer.Option("everyone", help="Groups for --issue."),
    install: bool = typer.Option(False, "--install", help="Set it up now (Claude Code, "
                                 "Claude Desktop)."),
    no_sessions: bool = typer.Option(False, "--no-sessions", help="Claude Code: do not send "
                                     "finished sessions to the curator."),
    trace_dirs: str = typer.Option("", help="Claude Code: only send sessions started in "
                                   "these folders."),
) -> None:
    """Connect an agent platform to the knowledge factory: prints ready-to-paste setup, or
    does it (--install)."""
    from .connect import guides, install_claude_code, install_claude_desktop

    if url is None:
        try:
            cfg = load_config(_state["config"])
            wildcard = cfg.serve.host in ("0.0.0.0", "::")  # noqa: S104 -- mapped to loopback
            host = "127.0.0.1" if wildcard else cfg.serve.host
            url = cfg.auto.public_url or f"http://{host}:{cfg.serve.port}"
        except DistillError:
            url = "http://127.0.0.1:8780"
    if issue:
        with _app() as app:
            rec, key = app.keys.add(issue, groups.split(","), by=_who(), by_groups=[ADMIN])
            console.print(f"issued key [bold]{rec.name}[/] (reads: {', '.join(rec.groups)})")
    exe = shutil.which("distill") or "distill"
    try:
        signs_in = load_config(_state["config"]).auth.enabled and not key
    except DistillError:
        signs_in = False
    all_guides = guides(url, key, distill_cmd=exe, sign_in=signs_in)
    if platform is None:
        t = Table("platform", "how", "what you get")
        for item in all_guides.values():
            t.add_row(item.platform, item.kind + (" (--install)" if item.installable else ""),
                      item.summary.split(". ")[0])
        console.print(t)
        console.print("[dim]distill connect <platform> --key <key>   (no key yet: "
                      "distill keys add <name>)[/]")
        return
    g = all_guides.get(platform)
    if g is None:
        raise DistillError(f"unknown platform {platform!r}; one of {', '.join(all_guides)}")
    if install:
        if not key and platform != "claude-code":
            raise DistillError("--install needs a key: --key dk_... or --issue <name>")
        if platform == "claude-code":
            done = install_claude_code(url, key, send_sessions=not no_sessions,
                                       trace_dirs=trace_dirs)
        elif platform == "claude-desktop":
            done = install_claude_desktop(url, key or "", exe)
        else:
            raise DistillError(f"--install supports claude-code and claude-desktop; for "
                               f"{platform}, paste the snippet below")
        for line in done:
            console.print(f"[green]✓[/] {line}")
        return
    console.print(f"[bold]{g.title}[/]  {g.summary}\n")
    for st in g.steps:
        console.print(f"  - {st}", markup=False, highlight=False)
    if g.file:
        console.print(f"\n[dim]in {g.file}:[/]")
    console.print("\n" + g.snippet, markup=False, highlight=False)


@cli.command()
def slackbot() -> None:
    """Run the Slack bot (socket mode; needs SLACK_BOT_TOKEN and SLACK_APP_TOKEN)."""
    from .serve.slackbot import run

    run(_state["config"])


# -- topics ---------------------------------------------------------------------------------

@topics_cli.command("tidy")
def topics_tidy(apply: bool = typer.Option(
        False, "--apply", help="Write the changes. Without it, only show them.")) -> None:
    """Rename and drop topics by the rules new knowledge already follows: no kind names
    (fact, procedure, glossary ...) or placeholders, one spelling per subject, broad topics
    (topics.broad) giving way to specific ones, and topics.aliases / topics.ignore from
    distill.yaml."""
    from .auto import factory_lock
    from .topics import tidy_topics

    with _app() as app, factory_lock(app, "topics tidy (command line)"):
        rep = tidy_topics(app, apply=apply)
        for (old, new), n in rep.renamed.most_common():
            console.print(f"  {old} -> {new}  [dim]({n} units)[/]")
        for old, n in rep.dropped.most_common():
            console.print(f"  {old} -> [red]dropped[/]  [dim]({n} units)[/]")
        verb = "changed" if apply else "would change"
        console.print(
            f"{rep.units} units {verb}"
            + (f", {rep.from_path} given a topic from their source's folder"
               if rep.from_path else "")
            + (f", {rep.untopiced} of them left with no topic" if rep.untopiced else "")
            + (f"; {rep.changes} pending changes" if rep.changes else "")
            + (f"; {rep.briefs_archived} briefs archived (rewritten at the next sleep)"
               if rep.briefs_archived else ""))
        if not apply and rep.units:
            console.print("[dim]Run again with --apply to write them.[/]")


# -- evals ----------------------------------------------------------------------------------

@eval_cli.command("accuracy")
def eval_accuracy(as_: str | None = typer.Option(None, "--as")) -> None:
    """Answer the golden questions (golden.yaml plus approved fixes from flags) and judge
    them against the expected answers."""
    from .eval.golden import run_accuracy

    with _app() as app:
        res = run_accuracy(app, _groups(as_))
        for r in res["items"]:
            mark = "[green]✓[/]" if r["correct"] else "[red]✗[/]"
            origin = "" if r["origin"] == "golden.yaml" else f" [dim]({r['origin']})[/]"
            console.print(f"{mark} {r['question']}{origin}\n   [dim]{r['answer'][:200]}[/]")
        console.print(f"accuracy {res['accuracy']:.0%} ({res['correct']}/{res['n']})")


@eval_cli.command("efficiency")
def eval_efficiency(as_: str | None = typer.Option(None, "--as")) -> None:
    """Compare answering with precomputed briefs against without (sleep-time compute)."""
    from .eval.golden import run_efficiency

    with _app() as app:
        res = run_efficiency(app, _groups(as_))
        console.print_json(json.dumps(res, default=str))


# -- export ---------------------------------------------------------------------------------

@export_cli.command("skills")
def export_skills(out: Path) -> None:
    """Export procedures as an Agent Skills folder (one SKILL.md per procedure)."""
    from .export import export_skills as do

    with _app() as app:
        n = do(app, out)
        console.print(f"wrote {n} skills to {out}")


@export_cli.command("jsonl")
def export_jsonl(out: Path, include_history: bool = typer.Option(False)) -> None:
    """Export knowledge units as JSON Lines."""
    from .export import export_jsonl as do

    with _app() as app:
        n = do(app, out, include_history)
        console.print(f"wrote {n} units to {out}")


@export_cli.command("okf")
def export_okf(out: Path, include_history: bool = typer.Option(
        False, help="Also export superseded and archived units (as deprecated).")) -> None:
    """Export an Open Knowledge Format (OKF v0.3) bundle: Markdown concepts with YAML front
    matter, filed by kind, with index.md and log.md."""
    from .export import export_okf as do

    with _app() as app:
        n = do(app, out, include_history)
        console.print(f"wrote {n} concepts to {out}")


@export_cli.command("dream")
def export_dream(out: Path) -> None:
    """Export synthetic Q&A (probes and brief questions) as chat-format SFT JSONL, for
    LoRA fine-tuning an open-weight model on the organization's knowledge."""
    from .train.dream_export import export_dream as do

    with _app() as app:
        n = do(app, out)
        console.print(f"wrote {n} training examples to {out}")


# -- import ---------------------------------------------------------------------------------

@import_cli.command("okf")
def import_okf(
    bundle: Path = typer.Argument(..., help="The bundle's folder."),
    acl: str = typer.Option("everyone", help="Comma-separated groups that may read what is "
                            "imported. The bundle cannot set this."),
    kind: list[str] = typer.Option(None, "--kind", help='Map an OKF type to a kind, e.g. '
                                   '--kind "BigQuery Table=data_access". Repeatable.'),
    review: bool = typer.Option(False, "--review", help="Hold every concept for a reviewer."),
    trust: bool = typer.Option(False, "--trust", help="Take the bundle's confidence at its "
                               "word (for bundles exported by your own factories)."),
    limit: int | None = typer.Option(None, help="Import at most this many concepts now; "
                                     "run again for the rest."),
    again: bool = typer.Option(False, "--again", help="Also re-import concepts imported "
                               "before and unchanged since."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Only report what would be "
                                 "imported. No model calls, nothing written."),
) -> None:
    """Import an Open Knowledge Format (OKF) bundle. Each concept goes through consolidation
    and the review gate like anything the factory reads: it can merge into what is already
    known, replace it (after a reviewer approves), or wait for review."""
    from .auto import factory_lock
    from .okf_import import import_okf as do
    from .okf_import import parse_kinds

    kinds = parse_kinds(kind or [])
    groups = [g.strip() for g in acl.split(",") if g.strip()]
    with _app() as app:
        if dry_run:
            rep = do(app, bundle, acl=groups, kinds=kinds, limit=limit, again=again,
                     dry_run=True)
        else:
            with factory_lock(app, "import okf (command line)"):
                rep = do(app, bundle, acl=groups, review=review, trust=trust, kinds=kinds,
                         limit=limit, again=again,
                         progress=lambda m: console.print(f"[dim]{m}[/]"))
    for w in rep.warnings:
        console.print(f"[yellow]warning:[/] {w}")
    version = f"OKF {rep.okf_version}" if rep.okf_version else "no okf_version declared"
    console.print(f"{rep.bundle} ({version}): {rep.concepts} concepts in {rep.files} "
                  "Markdown files")
    if rep.by_kind:
        console.print(("would import " if dry_run else "imported ") + ", ".join(
            f"{n} {k}" for k, n in rep.by_kind.most_common())
            + (f" ({rep.held} held for review by their status)" if rep.held else ""))
    for why, n in rep.skipped.most_common():
        console.print(f"  skipped {n}: {why}")
    if rep.unchanged:
        console.print(f"  {rep.unchanged} imported before and unchanged (--again to redo)")
    if rep.left:
        console.print(f"  {rep.left} left for the next run (--limit)")
    if not dry_run and rep.ops:
        console.print(f"{rep.applied} applied, {rep.pending} waiting for review: "
                      + ", ".join(f"{k} {v}" for k, v in sorted(rep.ops.items()))
                      + (f"; {rep.undecided} the model could not place" if rep.undecided
                         else ""))
        if rep.pending:
            console.print("[dim]Review them with: distill review list[/]")
    for e in rep.errors:
        console.print(f"[red]error:[/] {e}")


# -- train ----------------------------------------------------------------------------------

@train_cli.command("lora")
def train_lora(
    base: str = typer.Option("Qwen/Qwen2.5-0.5B-Instruct",
                             help="Any open-weight Hugging Face chat model id, or a local path."),
    out: Path = typer.Option(Path("adapters/latest"), help="Where to write the adapter."),
    data: Path | None = typer.Option(None, help="Dream JSONL; default: export it now."),
    epochs: int = typer.Option(3),
    rank: int = typer.Option(16),
    lr: float = typer.Option(2e-4),
    no_eval: bool = typer.Option(False, "--no-eval", help="Skip the retention gate."),
    min_trained: float = typer.Option(
        0.5, help="Accuracy needed on the questions it trained on."),
    min_held_out_gain: float = typer.Option(
        0.2, help="Gain over the base model needed on held-out phrasings."),
    min_held_out: int = typer.Option(
        20, help="Fewer held-out questions than this: not enough data to adopt."),
) -> None:
    """Fine-tune a LoRA adapter on the dream data, then gate it: adopt only if it learned the
    organization's knowledge, does better on phrasings it never saw, and kept its general
    ability."""
    from .sleep.rehearse import judge as judge_answer
    from .train.dream_export import export_dream
    from .train.lora import LoraSettings, run

    with _app() as app:
        if data is None:
            data = app.cfg.data_path / "dream.jsonl"
            console.print(f"exported {export_dream(app, data)} examples to {data}")

        def judge(q: str, ref: str, cand: str) -> bool:
            return judge_answer(app, q, ref, cand).correct

        settings = LoraSettings(base_model=base, epochs=epochs, rank=rank, learning_rate=lr,
                                min_trained=min_trained, min_held_out_gain=min_held_out_gain,
                                min_held_out=min_held_out)
        rep = run(settings, data, out, None if no_eval else judge, progress=console.print)
        console.print(f"adapter written to {rep.adapter_dir}")
        if rep.base is not None and rep.adapted is not None:
            for name in ("trained", "held_out", "general"):
                console.print(f"  {name:9} base {getattr(rep.base, name):.2f} -> adapted "
                              f"{getattr(rep.adapted, name):.2f}")
            console.print({"adopt": "[green]ADOPT[/]", "reject": "[red]DO NOT ADOPT[/]"}
                          .get(rep.verdict or "", "[yellow]NOT ENOUGH DATA[/]"))
            for r in rep.reasons:
                console.print(f"  {r}")


def main() -> None:
    try:
        cli()
    except DistillError as e:
        console.print(f"[red]error:[/] {e}")
        raise SystemExit(1) from e


