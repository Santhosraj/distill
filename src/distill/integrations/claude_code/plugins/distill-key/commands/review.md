---
description: Go through the knowledge factory's waiting changes one at a time and decide each
argument-hint: "[change number or id — default: all, in order]"
---

Help me review the changes waiting in our distill knowledge factory. $ARGUMENTS

Use the distill `list_pending` tool (or start from the change I named). For each change, one
at a time:

1. Call `show_change` and show me:
   - what it would change: the current text next to the proposed text, with the differences
     pointed out (numbers, names, dates);
   - the evidence: the quoted source, who wrote it, and when;
   - why the factory held it back (replacement, contradiction, came from an agent session,
     low confidence …).
2. Give me your read in one or two sentences. Does the evidence support it? Is anything
   ambiguous? But **I decide**.
3. Wait for my answer:
   - **approve**: call `approve_change`. If I corrected the wording, pass it as
     `edited_body`.
   - **reject**: call `reject_change` with my reason as `note`.
   - **skip**: move on.

Never approve or reject without my explicit decision on that specific change. When none are
left, summarize what was decided.
