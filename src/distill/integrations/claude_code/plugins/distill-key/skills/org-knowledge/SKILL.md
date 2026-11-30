---
name: org-knowledge
description: Use the organization's curated knowledge (the distill MCP server) whenever a task depends on how this organization does things — its policies, prices, systems, data locations, procedures, decisions, internal terms, or who owns what — and report anything there that turns out wrong or missing.
---

# Using the organization's knowledge (distill)

The `distill` MCP server holds what the organization has written down, curated: every unit
cites its sources, has an owner, says when it was last confirmed, and only shows what your
key may read. A summary — the most-used knowledge, the topics, and questions nobody has
answered — was loaded when this session started.

## Before acting on anything organization-specific

- **A specific question** ("how do we deploy billing?", "what's the Enterprise price?"):
  call `ask`. It answers with numbered citations; keep them when you relay the answer.
- **Details or the exact wording**: `search_knowledge`, then `get_unit` for the full unit
  and its sources.
- **Getting oriented on an area**: `get_brief` or `browse_topic` (a precomputed summary and
  the likely questions — cheaper than many searches). `list_topics` shows what exists.
- **Procedures** ("skills"): `list_skills`, then follow the steps of the unit you pick.

If a unit carries a warning that it may be outdated, say so to the user. If nothing is
written down, say that plainly — do not fill the gap from general knowledge — and use
`find_experts` to tell the user whom to ask.

## When the knowledge is wrong or missing

Call `flag_knowledge` as soon as you notice, with what is wrong, the correct version if you
know it, and where you learned it (`source_ref`: a file, a ticket, "the user said so"). Do
this especially when the user corrects you about how the organization works. You never
edit knowledge yourself: a curator consolidates flags on its next pass and a person reviews
anything that changes what the organization believes.

Your finished session is also sent to the curator (unless the user turned that off), so
corrections the user makes in conversation can become knowledge after review.

## If you run the factory (reviewer keys)

With a reviewer key, the server also offers tools to run the factory:
- `inbox`, `list_pending`, `show_change`: look up what needs a decision.
- `approve_change`, `reject_change`, `retire_unit`, `confirm_unit`, `dismiss_report`: act on it.
- `issue_key`, `revoke_key`: manage agents' access.
- `factory_status`, `run_now`: check and drive the factory.

`/distill:inbox` and `/distill:review` walk through them. Show the person what a change would
do before they decide, and never approve, reject, retire or revoke anything they did not
explicitly decide on.
