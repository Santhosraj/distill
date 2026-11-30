"""The operator agent: run the factory from a terminal by talking to it.

``distill-agent`` (the console) sends what the person types here; the agent answers using
the factory's own model and the same operations as the web app. Two kinds of tools:

* **look-ups** (inbox, pending changes, a change's diff, the factory's state, keys, agents,
  the knowledge itself) run straight away and their results go back to the model;
* **changes** (approve, reject, retire, verify, write, dismiss, issue or revoke a key, run a
  sleep) are never executed by the agent. They come back as a *proposal* the console shows
  the person, who confirms it; the console then calls :func:`execute`. The model can
  misread an instruction -- a person still decides every change.

The loop asks the model for one JSON step at a time (an action and its arguments) instead
of native tool calling, so it works the same on any server and with small local models.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, Field, create_model

from ..app import App
from ..prompts import ASSISTANT_SYSTEM

MAX_STEPS = 5
MAX_OBS = 3500


@dataclass
class Tool:
    name: str
    doc: str
    run: Callable[[dict[str, Any]], Any]
    change: bool = False
    reviewer: bool = False
    describe: Callable[[dict[str, Any]], str] | None = None


@dataclass
class Turn:
    reply: str
    proposal: dict[str, Any] | None = None
    steps: list[dict[str, Any]] = field(default_factory=list)


SYSTEM = ASSISTANT_SYSTEM


def _tool_lines(tools: dict[str, Tool]) -> str:
    out = []
    for t in tools.values():
        kind = "change, needs confirmation" if t.change else "look-up"
        out.append(f"- {t.name} ({kind}): {t.doc}")
    out.append('- reply: answer the person. args: {} and the answer in "message".')
    return "\n".join(out)


def _step_model(names: list[str]) -> type[BaseModel]:
    action_type: Any = Literal[tuple(names)]
    model: type[BaseModel] = create_model(
        "AssistantStep",
        action=(action_type, Field(description="a tool name, or reply")),
        args=(dict[str, Any], Field(default_factory=dict)),
        message=(str, Field(default="", description="the answer, when action is reply")),
    )
    return model


def _clip(v: Any) -> str:
    s = v if isinstance(v, str) else json.dumps(v, default=str, ensure_ascii=False)
    return s if len(s) <= MAX_OBS else s[:MAX_OBS] + " …(truncated)"


def run_turn(app: App, tools: dict[str, Tool], messages: list[dict[str, str]], *,
             who: str, reviewer: bool) -> Turn:
    """One person turn: look things up as needed, then reply or propose one change."""
    system = SYSTEM.format(org=app.cfg.org, who=who,
                           role=" (a reviewer)" if reviewer else "", tools=_tool_lines(tools))
    step_model = _step_model([*tools, "reply"])
    history = "\n".join(f"{m.get('role', 'user').upper()}: {m.get('content', '')}"
                        for m in messages[-12:])
    observations: list[str] = []
    turn = Turn(reply="")
    done: set[str] = set()

    def prompt(ending: str) -> str:
        return (f"Conversation:\n{history}\n\n"
                + (("Results so far this turn:\n" + "\n".join(observations) + "\n\n")
                   if observations else "")
                + ending)

    for _ in range(MAX_STEPS):
        step: Any = app.llm.json(
            "strong", system,
            prompt("Choose the next action. If the results above already answer the person, "
                   "choose reply." if observations else "Choose the next action."),
            step_model, purpose="assistant", cache=False, max_tokens=1200)
        action, args = str(step.action), dict(step.args or {})
        if action == "reply":
            turn.reply = str(step.message).strip() or "(no answer)"
            return turn
        call = f"{action}{json.dumps(args, sort_keys=True)}"
        if call in done:      # a small model may loop on a look-up it already has
            break
        done.add(call)
        tool = tools[action]
        if tool.change:
            if tool.reviewer and not reviewer:
                observations.append(f"{action}: refused -- only a reviewer can do that.")
                turn.steps.append({"tool": action, "args": args, "ok": False})
                continue
            try:
                summary = tool.describe(args) if tool.describe else f"{action} {args}"
            except Exception as e:  # bad id or arguments: tell the model, let it fix them
                observations.append(f"{action}{json.dumps(args)} -> error: {e}")
                turn.steps.append({"tool": action, "args": args, "ok": False})
                continue
            turn.proposal = {"tool": action, "args": args, "summary": summary}
            turn.reply = str(step.message).strip() or f"Shall I {summary[0].lower()}{summary[1:]}?"
            return turn
        try:
            result = tool.run(args)
            observations.append(f"{action}{json.dumps(args)} -> {_clip(result)}")
            turn.steps.append({"tool": action, "args": args, "ok": True})
        except Exception as e:
            observations.append(f"{action}{json.dumps(args)} -> error: {e}")
            turn.steps.append({"tool": action, "args": args, "ok": False})
    # Out of steps, or looping: answer from what was found.
    if observations:
        final: Any = app.llm.json(
            "strong", system,
            prompt("Now answer the person: put the answer in message, using only the "
                   "results above. Mention ids or numbers they can act on."),
            _step_model(["reply"]), purpose="assistant", cache=False, max_tokens=1200)
        turn.reply = str(final.message).strip()
    if not turn.reply:
        turn.reply = ("I couldn't work that out. Try a direct command, e.g. /inbox, /review "
                      "or /show <n>.")
    return turn


def build_tools(app: App, actor: Any, automation: Any = None) -> dict[str, Tool]:
    """The operator agent's tools, acting as ``actor`` (an :class:`operator.Actor`)."""
    from datetime import timedelta

    from ..model import utcnow
    from ..people.lifecycle import stale_units
    from ..store.search import search_units
    from ..wake.acl import visible
    from . import operator as op
    from .answer import answer

    def s(a: dict[str, Any], k: str, default: Any = None) -> Any:
        v = a.get(k, default)
        if v is None:
            raise ValueError(f"missing argument {k!r}")
        return v

    def unit_title(uid: str) -> str:
        u = app.index.unit(uid)
        if u is None or not visible(u.acl, actor.groups):
            raise ValueError(f"no unit {uid}")
        return f"'{u.title}' ({uid})"

    def change_title(ref: str) -> str:
        c = op.resolve_change(app, actor, ref)
        return f"{c.op.value} '{c.unit.title if c.unit else ''}' ({c.id})"

    tools = [
        Tool("inbox", "what waits for a person: decisions, reports, unanswered questions, "
             "stale count, what was applied automatically. args: {}",
             lambda a: _inbox_summary(op.inbox(app, actor, automation))),
        Tool("list_pending", "changes waiting for a decision, numbered. args: {}",
             lambda a: op.pending(app, actor)),
        Tool("show_change", "one change in full: proposed text, what it replaces, evidence. "
             'args: {"ref": "<change id or its number>"}',
             lambda a: op.show_change(app, actor, str(s(a, "ref")))),
        Tool("factory_status", "the factory's state: automation, buffer, recent sleeps. "
             "args: {}", lambda a: op.factory_status(app, automation)),
        Tool("search", 'search the knowledge. args: {"query": "..."}',
             lambda a: [{"id": h.unit.id, "kind": h.unit.kind.value, "title": h.unit.title,
                         "body": h.unit.body[:300]}
                        for h in search_units(app.index, app.embedder, str(s(a, "query")),
                                              actor.groups, k=6)]),
        Tool("ask", "answer a question from the organization's knowledge, cited. "
             'args: {"question": "..."}',
             lambda a: (lambda r: {"answer": r.text, "answered": r.answered,
                                   "citations": [c.title for c in r.citations]})(
                 answer(app, str(s(a, "question")), actor.groups, reporter=actor.name))),
        Tool("get_unit", 'one unit in full. args: {"unit_id": "ku_..."}',
             lambda a: op._short_unit(next(
                 (u for u in [app.index.unit(str(s(a, "unit_id")))]
                  if u is not None and visible(u.acl, actor.groups)), None))
             or {"error": "no such unit"}),
        Tool("agents", "which agents read the knowledge, how much, how often unanswered. "
             "args: {}", lambda a: app.index.activity(utcnow() - timedelta(days=30))),
        Tool("stale", "knowledge past its review date. args: {}",
             lambda a: [{"id": x.unit.id, "title": x.unit.title, "overdue_days": x.overdue_days}
                        for x in stale_units(app, actor.groups)][:30]),
        Tool("keys", "keys that can connect, and what each reads. args: {}",
             lambda a: op.list_keys(app, actor), reviewer=True),
        # -- changes: proposed to the person, executed only after they confirm -------------
        Tool("approve", 'approve a waiting change. args: {"ref": "<id or number>", '
             '"note": "optional why"}',
             lambda a: op.approve_change(app, actor, str(s(a, "ref")), a.get("note")),
             change=True, reviewer=True,
             describe=lambda a: f"Approve {change_title(str(s(a, 'ref')))}"),
        Tool("reject", 'reject a waiting change. args: {"ref": "<id or number>", '
             '"note": "optional why"}',
             lambda a: op.reject_change(app, actor, str(s(a, "ref")), a.get("note")),
             change=True, reviewer=True,
             describe=lambda a: f"Reject {change_title(str(s(a, 'ref')))}"),
        Tool("retire", 'take a unit out of circulation (kept in history). args: {"unit_id": '
             '"ku_...", "note": "why"}',
             lambda a: op.retire(app, actor, str(s(a, "unit_id")), a.get("note")),
             change=True, describe=lambda a: f"Retire {unit_title(str(s(a, 'unit_id')))}"),
        Tool("verify", 'confirm a unit is still true. args: {"unit_id": "ku_..."}',
             lambda a: op.verify(app, actor, str(s(a, "unit_id")), a.get("note")),
             change=True,
             describe=lambda a: f"Confirm {unit_title(str(s(a, 'unit_id')))} is still true"),
        Tool("dismiss", 'dismiss a report or unanswered question. args: {"signal_id": '
             '"sg_..."}', lambda a: op.dismiss(app, actor, str(s(a, "signal_id"))),
             change=True, reviewer=True,
             describe=lambda a: f"Dismiss report {s(a, 'signal_id')}"),
        Tool("issue_key", 'issue a key for an agent or person. args: {"name": "cursor-priya", '
             '"groups": ["everyone"]}',
             lambda a: op.issue_key(app, actor, str(s(a, "name")), list(a.get("groups") or [])),
             change=True, reviewer=True,
             describe=lambda a: f"Issue a key named {s(a, 'name')} that reads "
                                f"{', '.join(a.get('groups') or ['everyone'])}"),
        Tool("revoke_key", 'revoke a key. args: {"name": "..."}',
             lambda a: op.revoke_key(app, actor, str(s(a, "name"))),
             change=True, reviewer=True, describe=lambda a: f"Revoke the key {s(a, 'name')}"),
        Tool("run", 'run an ingest or a sleep now. args: {"job": "ingest" or "sleep"}',
             lambda a: op.run_now(actor, str(s(a, "job")), automation),
             change=True, reviewer=True, describe=lambda a: f"Run a {s(a, 'job')} now"),
    ]
    return {t.name: t for t in tools}


def _inbox_summary(box: dict[str, Any]) -> dict[str, Any]:
    """The inbox, small enough for a model's context."""
    return {
        "waiting_for_decision": box["review"], "by_kind": box["review_by_op"],
        "reports": [{"id": r["id"], "text": r["text"], "fix": r.get("suggested_update"),
                     "by": r["reporter"]} for r in box["reports"][:10]],
        "unanswered_questions": [{"id": g["id"], "text": g["text"], "by": g["reporter"]}
                                 for g in box["gaps"][:10]],
        "stale_units": box["stale"],
        "applied_automatically_this_week": [
            {"unit": a["unit"]["id"], "title": a["unit"]["title"], "op": a["op"]}
            for a in box["automatic"][:10] if a.get("unit")],
        "factory": {k: box["auto"].get(k) for k in ("running", "last_sleep_at",
                                                     "next_nightly_sleep", "buffer")},
    }


def execute(tools: dict[str, Tool], name: str, args: dict[str, Any], *, reviewer: bool) -> Any:
    """Carry out a change the person confirmed."""
    tool = tools.get(name)
    if tool is None or not tool.change:
        raise ValueError(f"{name!r} is not a change the assistant can make")
    if tool.reviewer and not reviewer:
        raise PermissionError("only a reviewer can do that")
    return tool.run(args)
