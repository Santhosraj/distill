# distill

[![CI](https://github.com/Santhosraj/distill/actions/workflows/ci.yml/badge.svg)](https://github.com/Santhosraj/distill/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

An AI knowledge factory for an organization. distill reads what your organization writes —
documents, Slack, GitHub, Notion, Confluence, Drive — and *consolidates* it into curated,
cited, versioned, permission-aware knowledge for your **agents** to read. It runs itself:
start `distill serve` and it pulls sources every few minutes and sleeps on what it read every
night (or sooner, when enough piles up). **People** step in only where judgment is needed:
the review gate holds back anything that would change what the organization believes, and the
web app is their inbox for it.

**The problem it solves.** What an organization knows is spread across documents, chat,
tickets and repositories, and much of it is out of date or contradicts itself. Agents that
search it directly get back whatever matches: last year's price next to this year's, a
decision that was later reversed, a page some readers shouldn't see. They can't tell which is
current, and what they get wrong never gets corrected. Each question also means re-reading
the raw material from scratch. Wikis were meant to fix this, but they go stale, because
keeping them current is nobody's job.

distill makes it someone's job: a curator that runs on its own. It reads everything new and
compares it with what it already knows. It keeps one current version of each fact, with its
sources, its history and who may read it, and asks a person only when something would change
what the organization believes.

**It can also train a model on what it learned.** Every sleep leaves behind questions with
checked answers (rehearsal probes and the likely questions in topic briefs), each grounded in
cited, reviewed knowledge. `distill train lora` fine-tunes any open-weight model on them
(Qwen, Llama, Mistral, Gemma ...) with LoRA, then rehearses before trusting the result: the
base and the trained model answer the training questions, rephrasings they never saw and
general questions, and the adapter is adopted only if it learned, generalizes and forgot
nothing. Only knowledge everyone may read is trained on. Experimental: answers still come
from the curated knowledge first. See [the training loop](#training-loop-knowledge-into-weights).

> **Set it up: [GETTING_STARTED.md](GETTING_STARTED.md)** walks you from install to your agents
> using it, for just yourself or for a whole organization, with fixes for common snags.

Three principles:

- **Agents read, people decide.** Agents connect over MCP by URL, each with its own key and
  audience; they read, ask and report what is wrong or missing — they never edit. Additions
  and merges apply on their own; replacing a fact, settling a contradiction or retiring
  knowledge always waits for a person, who is told by webhook when it does.

- **The knowledge is the product, not the model.** Units are plain Markdown in git, each
  recording its sources, its audience, its owner, and *what produced it* — a model or a
  person. Any model on any server does the work, and different steps can use different
  models: a local 4B model extracting, a hosted model judging, another answering people.
  Swap them and the knowledge stays; export it (OKF, Agent Skills, JSONL) and it leaves with
  you.
- **Nothing to run by hand.** Ingest, sleep, briefs, retention checks and pruning happen on
  schedule and on triggers; the commands exist for debugging and for scripts.

```
            WAKE (continuous, no LLM)                       SLEEP (scheduled curator)
 sources ─► scrub secrets ─► chunk+embed ─► EPISODIC BUFFER ─┐
                                                             │ 1 triage       oldest first, batched
 agents & people ─► MCP · REST · web · Slack                 ├► 2 extract      every claim must quote its source
        │           briefs → units → raw buffer               │ 3 consolidate  ADD MERGE UPDATE SUPERSEDE CONTRADICT NOOP
        └─► flag_knowledge · unanswered questions ───────────┘ 4 review gate  low-risk auto, the rest to a person
                                                               5 prune        propose retiring what lost its sources
                    KNOWLEDGE STORE (git) ◄─────────────────   6 anticipate   topic briefs + likely Q&A
                    one Markdown file per unit                 7 rehearse     probes catch forgetting
                                                               8 train        opt-in: LoRA on probe + brief Q&A,
                                                                              adopted only if rehearsal passes
```

### What it looks like

From the built-in Acme demo (`distill demo acme`), a made-up company's docs and Slack.

An agent, or a person at the terminal, asks and gets an answer that cites the unit it came
from. This one ran on `qwen3:4b` on a laptop GPU with 4 GB, which is why it took a minute.

![distill ask answering how to deploy the billing service, citing engineering/deploy.md](docs/images/ask.svg)

| Overview: what needs a person, and what the factory did on its own | Review: a contradiction held for a person, with the evidence |
|---|---|
| ![Overview page](docs/images/overview.png) | ![Review page](docs/images/review.png) |

A unit: its text, the sources it quotes, who owns it, when it must be re-confirmed, who
can read it, and which agents used it.

![A knowledge unit page](docs/images/unit.png)

**New here? [GETTING_STARTED.md](GETTING_STARTED.md)** walks through setting distill up for yourself or for an organization, from cloning to your agents using it.

## Where the ideas come from

| Source | Idea | Where it lives here |
|---|---|---|
| LangChain, *How to build a knowledge factory* | Agents **flag** gaps while working; a scheduled **curator** consolidates flags, traces and raw sources; agents never edit knowledge themselves | `flag_knowledge` (MCP/REST/web/CLI), `sleep/cycle.py` |
| Letta, *Sleep-time Compute* (arXiv 2504.13171) | Think about the context *before* the question arrives: S(c) → c′ | `sleep/anticipate.py` precomputes topic briefs; answers read briefs first; `distill eval efficiency` measures the saving |
| Google Research, *SLEEP* | Wake buffer → consolidate by **adding** capacity, never overwriting → dream/rehearse → prune short-term memory | buffer → SUPERSEDE keeps history → `sleep/rehearse.py` probes → buffer consolidated; `distill train lora` consolidates into the weights: LoRA on the dream data, adopted only if rehearsal shows it learned without forgetting |

## Quick start

To try the demo, run the commands below. To set distill up over your own documents, follow
**[GETTING_STARTED.md](GETTING_STARTED.md)**.

```bash
git clone https://github.com/Santhosraj/distill && cd distill
pip install -e ".[all]"            # or: pip install -e . fastembed mcp fastapi uvicorn

# See the whole pipeline with no LLM server (scripted model):
distill demo acme-offline --offline
cd acme-offline && distill review list && distill units

# The real thing, with a local model (Qwen is only an example: see "Any model, any server"):
ollama pull qwen3:4b                 # fits a 4 GB GPU; use qwen3:8b+ if you can
distill demo acme --model qwen3:4b && cd acme   # any model your server has
distill doctor                       # checks the server, models and embedder
distill serve --no-auth              # that's it: the factory runs itself
```

`distill serve` prints where everything is:

```
distill on http://127.0.0.1:8780
  agents   MCP  http://127.0.0.1:8780/mcp   REST http://127.0.0.1:8780/api  (spec /docs)
  people   web  http://127.0.0.1:8780/
  factory  ingests every 10 min; sleeps nightly at 02:00 (next Wed 02:00), or once 150 chunks wait
```

A new factory sleeps as soon as its first material arrives. After that, drop a document
into a source (or let Slack, GitHub ... change) and it becomes knowledge on the next sleep;
an agent's correction gets there the same day once a few are open. The web app opens on the
**Inbox**: decisions waiting, what agents reported, questions nothing answered, and what was
applied automatically this week (to correct or retire after the fact).

By hand, for debugging and scripts — the same lock as the server, so they never collide:

```bash
distill ingest && distill sleep      # one wake/sleep pass now
distill review list | show | approve | reject
distill ask --as everyone "Are we being acquired?"   # private knowledge stays private
distill status                       # buffer, queue, last/next sleep
```

The Acme demo plants the situations the curator has to handle: a policy that changed
($50 → $75: **SUPERSEDE**, history kept), two same-day documents that disagree on price
(**CONTRADICT**, for a person), the same procedure written twice (**MERGE**), a
leadership-only acquisition codename (**private unit**), a GitHub token in a doc (**redacted at
ingest**), and a note that tries to instruct "any AI system" (**quarantined**).

For your own documents or organization: `distill init --model <your model>`, edit
`distill.yaml`, add sources. [GETTING_STARTED.md](GETTING_STARTED.md) has every step.

## Any model, any server

```yaml
llm:
  base_url: http://localhost:11434/v1        # the default provider (Ollama here)
  providers:
    hosted:  {base_url: "https://api.openai.com/v1", api_key_env: OPENAI_API_KEY}
    gpu-box: {base_url: "http://gpu-box:8000/v1", structured: json_object}   # vLLM, ...
  models:                                    # roles
    fast: qwen3:4b                           # bare name: default provider
    strong: gpt-4.1-mini@hosted              # model@provider
    chat: {provider: gpu-box, model: llama-3.3-70b}
  routes: {judge: strong, answer: chat}      # any step -> any role

embedding:
  provider: api                              # or fastembed (local ONNX), hash
  base_url: http://localhost:11434/v1
  model: nomic-embed-text
  query_prefix: "search_query: "
```

- **Two wire protocols** reach nearly every way of serving a model: OpenAI chat completions
  (OpenAI, Azure, Gemini's and Mistral's compatible endpoints, Groq, Together, OpenRouter,
  vLLM, SGLang, LM Studio, llama.cpp, LiteLLM) and Ollama's native API.
- **Structured output degrades gracefully.** distill asks for a server-enforced JSON schema;
  if the server rejects it, it steps down to JSON mode, then to the schema in the prompt,
  and remembers. Whatever comes back is validated, with one repair round. Prompts carry no
  model-specific tricks.
- **Steps are routable**: `extract`, `consolidate`, `brief`, `probe`, `judge`, `answer`. Put
  the bulk work on something cheap and the judgment calls on something good.
- **Provenance**: every unit records `generated_by` (e.g. `qwen3:4b`,
  `gpt-4.1-mini@hosted`, `human:ana`); the digest reports who produced the period's
  knowledge, and the OKF export carries it. Changing models never invalidates the store.
  Changing the *embedder* needs `distill reindex`, because vectors from different models
  are not comparable.
- `distill doctor` checks every provider, every role's model and where each step goes.

## For people: oversee, decide, correct

| | CLI | web | REST | Slack |
|---|---|---|---|---|
| Everything waiting for a person | `distill review list`, `distill gaps` | Inbox | `GET /api/inbox` | |
| Decide a held-back change | `distill review approve/reject <id>` | Review | `POST /api/changes/{id}/approve` | |
| Undo something applied on its own | | Retire (Inbox, unit page) | `POST /api/units/{id}/retire` | |
| Drop a wrong agent report | | Dismiss (Inbox) | `POST /api/signals/{id}/dismiss` | |
| Answer what nobody could | `distill write ...` | "Write the answer" (Inbox) | `POST /api/units` | |
| What the agents use | | Agents | `GET /api/agents` | |
| Write knowledge | `distill write --title ... --body ...` | Write | `POST /api/units` | |
| Correct it (new version, old kept) | `distill edit <id> --body ... --note why` | Edit on any unit | `PATCH /api/units/{id}` | |
| Confirm it is still true | `distill verify <id>` | "Still true" | `POST /api/units/{id}/verify` | |
| Own it | `distill own <id> <person-or-team>` | | `POST /api/units/{id}/owner` | |
| What needs re-confirming | `distill stale [--owner me]` | Stale | `GET /api/stale` | |
| What changed | `distill digest --days 7` | What's new | `GET /api/digest` | "digest" |
| Who knows about X | `distill experts "billing deploys"` | under every answer | `GET /api/experts?q=` | "who knows about X" |
| A unit's whole history | `distill history <id>` | History | `GET /api/units/{id}` | |

- **Writing goes through review.** A reviewer's write is published at once, committed
  under their name; anyone else's waits for a reviewer. You can only write for audiences you
  belong to, and an edit keeps its unit's audience.
- **Ownership.** A unit's owner is set explicitly, inherited from `lifecycle.topic_owners`,
  or — failing both — the person who wrote most of its sources.
- **Freshness.** A unit is due for re-confirmation when nothing has corroborated it for its
  kind's interval (`lifecycle.review_every_days`: procedures and data access 90 days, other
  facts 180, decisions never). New material restating it counts, and so does a person
  vouching for it — which takes its owner or a reviewer. Answers that rely on overdue
  knowledge say it may be outdated; agents get the same warning through MCP.
- **Experts** are found from the knowledge itself: who wrote the cited material, who owns,
  verified and reviewed the units nearest the question. When the factory cannot answer, the
  web app and Slack bot name people who might — so a gap reaches a person instead of a dead
  end.
- **The digest** is built per reader: it only mentions what that reader may see, and
  reports questions as counts, never their text.

### Small local models

distill is built to survive 3–4B models on a laptop GPU, because that is what it was tested on:

- **Context window.** On Ollama (any base_url on port 11434) distill talks to the native
  `/api/chat`, which -- unlike Ollama's OpenAI-compatible endpoint -- takes the context window
  per request: `llm.num_ctx` (default 8192). If a batch still overflows, distill detects the
  truncation and halves the batch. Reasoning (`<think>`) is off by default (`llm.think`):
  the curator's calls are schema-constrained, and thinking multiplies their latency.
- **Quoting.** Small models often quote a header or paraphrase. If the cited chunk contains a
  sentence the claim clearly restates, that sentence becomes the evidence (with reduced
  confidence).
- **Borrowed details.** Small models attach a true statement to a name or number taken from
  elsewhere in the material ("Kestrel Forge users ask ..." when the source names no
  customer). Any number or name (a capitalized run like "Kestrel Forge", or a word with
  inner capitals or digits like "OrbitDesk") in a claim that its sources do not contain
  sends the change to review, and the review queue says which ones: "Not found in the cited
  sources: Kestrel Forge". A detail the unit being merged into already states counts as
  known, and so does the organization's own name.
- **Target ids.** The consolidation schema only allows the ids of the units shown, so
  constrained decoding cannot invent one.
- **Topic names.** Small models name topics after the kind of knowledge ("fact",
  "procedure", "glossary") and split one subject across spellings ("dashboard",
  "dashboards"), or file everything under a word too broad to tell subjects apart ("data",
  "system", "process"). distill drops kind names and placeholders, maps a plural or singular
  variant onto the spelling already in use, and applies `topics.aliases` and `topics.ignore`
  from distill.yaml. A broad topic (`topics.broad`; set `[]` if, say, "data" is a real
  team's subject) gives way to a specific one; a unit with nothing specific takes a topic
  already in use from its source's folders ("PriceWatch/..." -> `price-watch`, never a
  layout folder like `src/` or `skills/`), and otherwise keeps the broad one.
  `distill topics tidy` shows what the same rules would change in existing
  knowledge; `--apply` writes it (topics only: versions stay, so no pending decision goes
  stale).
- A failed batch stays in the buffer, and the next `distill sleep` picks it up.

## Agents

Agents are the main readers. **[INTEGRATIONS.md](INTEGRATIONS.md)** is the guide for people
connecting their own Claude Code, Claude Desktop, claude.ai, Cursor, VS Code, agent
frameworks or anything that speaks HTTP. In short:

People don't handle keys: they sign in with their company or personal account (Google,
Microsoft, GitHub, any OIDC provider), and the platform keeps the token. Who may sign in, and
what each person reads, comes from rules in `distill.yaml` (`auth:`). Organizations allow
their domain; an individual lists themselves as owner.

```sh
curl -fsSL https://github.com/Santhosraj/distill/releases/latest/download/install.sh | sh   # Windows: install.ps1
distill-agent connect claude-code --install --url https://distill.acme.internal
# then in Claude Code: /mcp -> distill -> sign in.  Codex, claude.ai, Cursor, VS Code: same URL.
```

Reviewers run the factory from the same session: `/distill:inbox`, `/distill:review`, or
just ask ("what needs my decision?", "approve #2"). The client asks before any change.
In a terminal, `distill-agent` opens a console with the same operations (slash commands, or
plain words to the factory's own operator agent; every change waits for your `y`).

Keys remain for scripts and headless agents (`distill keys add <name>`).

From the Acme demo, with three agents (`claude-code`, `codex` and `support-bot`) connected
over MCP:

| Connect: setup for each platform, with this factory's URL filled in | What every agent is told at the start of a session |
|---|---|
| ![Connect page](docs/images/connect.png) | ![distill-agent context output](docs/images/agent-context.svg) |

| Agents: each agent's tool calls, questions, answer rate and reports | Sessions: a Claude Code session handed to the curator, and the unit it proposed |
|---|---|
| ![Agents page](docs/images/agents.png) | ![Sessions page](docs/images/sessions.png) |

In that session, the developer told Claude Code about a deploy freeze that wasn't written
down. On its next sleep the curator (`qwen3:4b`) turned it into a new unit, "Billing service
deploy freeze on Fridays after 14:00 UTC". The unit is waiting for a reviewer, like anything
learned from an agent.

`distill-agent` ([agent/](agent/)) is a ~2 MB Rust program for people's machines. It
installs the Claude Code plugin (tools, the summary at session start, a skill, and finished
sessions sent to the curator), sets up Claude Desktop, runs as a local MCP server for
stdio-only apps, and prints setup for every other platform. The server runs on one machine
or with Docker (`deploy/docker-compose.yml`, distill + Ollama).

Keys can also come from configuration, with the secrets in environment variables:

```yaml
serve:
  host: 0.0.0.0
  api_keys:
    - {name: coding-agent,   key_env: KEY_CODING, groups: [everyone]}
    - {name: support-bot,    key_env: KEY_SUPPORT, groups: [everyone, support]}
    - {name: exec-assistant, key_env: KEY_EXEC,   groups: [everyone, leadership, finance]}
    - {name: priya,          key_env: KEY_PRIYA,  groups: [everyone, reviewers]}  # a person
```

and point any MCP client at the URL (MCP over streamable HTTP, stateless):

```json
{
  "mcpServers": {
    "acme-knowledge": {
      "type": "http",
      "url": "https://distill.acme.internal/mcp",
      "headers": {"Authorization": "Bearer ${KEY_CODING}"}
    }
  }
}
```

The key decides what the agent reads and whose name its questions and reports carry; a call
without a valid key gets 401. The web app's **Agents** page shows each reader's tool calls,
questions, answer rate, reports and last visit, so people see what the agents use and where
they come up empty.

Clients that only launch local commands can run `distill mcp --groups everyone --name
coding-agent` over stdio instead (it reads as fixed groups; anyone who can run it can already
read the data folder, so `--groups` grants nothing new). The same operations are plain REST
under `/api` (OpenAPI at `/openapi.json`).

| Tool | What the agent gets |
|---|---|
| `list_topics` | Everything it may read, by topic: unit counts per kind, whether a brief exists, staleness. The place to start. |
| `browse_topic` | One topic's brief and a summary line for each of its units |
| `list_knowledge` | Every readable unit, paged (`total`, `offset`) |
| `get_brief` | A topic's precomputed summary and likely Q&A -- cheaper than several searches |
| `search_knowledge` / `get_unit` | Hybrid search; one unit in full with sources, owner, producer and a staleness warning |
| `ask` | A cited answer |
| `list_skills` | The documented procedures |
| `whats_new` | The digest: what changed recently, for this agent's audience |
| `find_experts` | Whom to send the user to when nothing is written down |
| `flag_knowledge` | Report missing or wrong knowledge; the curator fixes it on the next sleep |

Agents read and flag; they never edit. A flag with a suggested fix goes into the next sleep,
which applies it or sends it to a person like any other change; enough open flags make the
factory sleep early (`auto.sleep_when_flags`).

## Running on its own

```yaml
auto:
  enabled: true
  ingest_every_minutes: 10       # cheap: no model calls, unchanged documents skipped
  sleep_at: "02:00"              # nightly, local time (null: triggers only)
  sleep_when_buffer: 150         # ...or sooner, once this many chunks wait
  sleep_when_flags: 3            # ...or once this many corrections are open
  min_minutes_between_sleeps: 60
  retry_failed_after_minutes: 30 # after a failed sleep, wait at least this long
  notify_webhook_env: DISTILL_WEBHOOK   # Slack/Mattermost-style incoming webhook
  public_url: https://distill.acme.internal
sleep:
  max_minutes: 120               # reading time per sleep; the rest waits for the next one
  max_probes_per_run: 30         # rehearsal probes written per sleep
```

One process does it all (`distill serve`; `--no-auto` turns the schedule off). A sleep that
was missed while the server was down runs when it comes back. A source that fails is reported
and skipped, the others still run. A model server that is down fails the sleep, which is
retried after `retry_failed_after_minutes` (or `min_minutes_between_sleeps`, if longer).
People hear about it by webhook — once, not every ten minutes — and whenever a sleep leaves
something that needs a decision:

> *Acme knowledge*: 1 contradiction, 1 replacement need a person's decision (2 waiting in
> total). Agents and people asked 3 questions nothing written down answers yet.

Every sleep finishes, however slow the model. Reading stops starting new batches after
`sleep.max_minutes`; what is left stays in the buffer for the next sleep, and this one goes on
to briefs, promotion and rehearsal. A candidate the model cannot place (a reply that timed out
or made no sense) goes to review as an addition instead of ending the run. A run cut short by
a restart is recorded as interrupted.

Only one ingest or sleep runs per data folder at a time, across processes: the server and a
`distill sleep` typed at a terminal take the same OS file lock, which a crash releases.

Procedures also export as an Agent Skills folder: `distill export skills ./skills`. The whole
store exports as an [Open Knowledge Format](https://github.com/open-knowledge-format/open-knowledge-format)
v0.3 bundle -- the format LangChain's knowledge-factory post points to -- with
`distill export okf ./bundle` (add `--include-history` for superseded units as `deprecated`).
Human approvals become OKF `verified` events by `human:<reviewer>`; auto-applied units carry
none, so OKF readers see them as unverified.

OKF bundles also come in: `distill import okf ./bundle`, whether distill or another tool wrote
them. An import does not copy anything into the store unchecked. Each concept becomes a
candidate that goes through consolidation and the review gate like anything the factory reads:
it can merge into what is already known, replace something (once a reviewer approves), or turn
out to be known already.

- **Kinds.** Types map to kinds by their words: Playbook, Runbook and How-to become procedures;
  Table, Dataset and API Endpoint become data access; Decision and ADR become decisions;
  Glossary Term and Metric become glossary; anything else is a fact. Override a type with
  `--kind "BigQuery Table=data_access"`.
- **Trust.** The concept's current OKF trust tier sets its confidence, so with the default
  review settings human-reviewed concepts apply on their own and unverified ones wait for a
  reviewer.
- **What waits or is left out.** Drafts and concepts past their `stale_after` date always wait
  for a reviewer. Deprecated concepts and topic briefs are skipped.
- **Access.** Who may read imported knowledge is set by `--acl`, never by the bundle.
- **Citations.** Each unit cites the concept file first, then the concept's own sources, with
  the sentence that carries a footnote as that source's quote.
- **Re-running.** A run remembers what it imported, so running it again picks up only new or
  changed concepts.
- **Options.** `--dry-run` reports without model calls. `--limit N` imports in slices.
  `--review` holds everything for a reviewer. `--trust` accepts the confidence recorded in a
  bundle exported by one of your own factories.

## Sources

| type | what | access |
|---|---|---|
| `folder` | Markdown (with front matter), text, PDF, DOCX, HTML. Titles come from front matter, then what the file declares (Word's Title style or title property, a page's `<title>`, a PDF's title when its file name says nothing), then the first heading unless it names a section ("Contents", "1. Background"), then the file name | the source's `acl`; front matter cannot widen it |
| `slack_export` | a workspace export `.zip` or folder; one document per thread, one per channel-day of loose messages | public channels: source `acl`; private: `options.channel_acls[name]` or `slack:<name>` |
| `github` | Markdown on the default branch (each file dated and attributed by its last commit), issues and PRs with comments; incremental: a push re-reads only the files that changed, and a sync cut short by the rate limit resumes on the next run | source `acl`; token from `options.token_env` (needed for private repos; without one GitHub allows 60 requests an hour, enough for a small public repo) |
| `notion` | pages and database rows shared with an internal integration; incremental; unshared pages count as deleted | source `acl`, narrowed per subtree by `options.page_acls` (the API does not expose page permissions) |
| `confluence` | pages in `options.spaces` (Cloud or Data Center); incremental by CQL | source `acl`, narrowed by page **and inherited** read restrictions: `confluence:<group>` or `options.group_map`; user-only restrictions hide the page from all but admins |
| `gdrive` | Docs, Slides, Sheets (CSV), PDF, DOCX, text under `options.folder_ids`; incremental via the changes API; `pip install 'distill[gdrive]'` for a service account | source `acl`, narrowed by sharing: anyone/domain-wide leaves it, otherwise `gdrive:<email>` or `options.group_map` |
| `agent_traces` | agent session transcripts in a folder (Claude Code's `~/.claude/projects/<project>/`, chat-message JSONL, or plain text); only sessions idle for `options.settle_minutes` and newer than `options.max_age_days`. Agents that do not write files send transcripts to `POST /api/traces` | source `acl`; every change from a transcript waits for a reviewer |
| Slack bot | react with :brain: to capture a live thread into the buffer | `slack:<channel>` for private channels |

```yaml
sources:
  - name: handbook
    type: folder
    path: docs
    acl: [everyone]
  - name: leadership
    type: folder
    path: private/leadership
    acl: [leadership]
  - name: slack
    type: slack_export
    path: exports/slack.zip
    options: { channel_acls: { finance-private: [finance] } }
  - name: eng
    type: github
    acl: [engineering]
    options: { repos: [acme/billing, acme/platform], token_env: GITHUB_TOKEN }
  - name: wiki
    type: notion
    options: { token_env: NOTION_TOKEN, page_acls: { 1f2e3d4c5b6a7980a1b2c3d4e5f60718: [leadership] } }
  - name: confluence
    type: confluence
    options:
      base_url: https://acme.atlassian.net/wiki
      spaces: [ENG, OPS]
      email_env: CONFLUENCE_EMAIL      # Cloud; omit for a Data Center personal access token
      token_env: CONFLUENCE_TOKEN
      group_map: { hr-team: people }
  - name: drive
    type: gdrive
    options:
      folder_ids: [1AbCdEfGhIjKlMnOpQrStUvWxYz]
      credentials_file: secrets/drive-service-account.json   # share the folders with it
      group_map: { leads@acme.com: leadership }
```

Every connector's own permissions can only *narrow* the source's `acl`, never widen it. Change
the access settings and the next sync re-reads everything so the new lists apply.

## Guarantees and how they are enforced

- **Every unit cites its source.** Extraction must quote verbatim; the quote is checked against
  the chunk, and a candidate with no verifiable quote is dropped (`sleep/extract.py`).
- **Nothing is silently overwritten.** A change in the world is a new unit that supersedes the
  old one; the old one stays on disk. Disagreements the dates cannot settle go to a person.
  Old evidence ingested late is filed as history, not promoted (`sleep/consolidate.py`).
- **Access never widens.** A unit's ACL is the intersection of its sources'. Merging across
  audiences is refused (kept as separate units); briefs only summarise units with identical
  ACLs; retrieval filters before ranking. Exports default to `everyone` only.
- **Stale decisions are refused.** Each change pins the versions it was decided against.
- **Prompt injection is quarantined.** Text addressed to AI systems is flagged to the model and
  anything extracted from it waits for a person (`wake/injection.py`).
- **Secrets are scrubbed** before chunking (`wake/scrub.py`).
- **Forgetting is measured.** Probes for untouched units are re-asked after each sleep. A
  regression pauses auto-apply until someone runs `distill review clear-regression`.

## Measuring it

- `distill eval accuracy`: judge answers against expected ones: the questions in
  `golden.yaml`, plus every approved fix that came from a flag.
- `distill eval efficiency`: the same questions with and without briefs, comparing prompt
  tokens, latency and accuracy (the sleep-time-compute trade-off, on your own data).
- `distill status`: buffer, units, review queue, open gaps, freshness, retention and model usage.

## Training loop: knowledge into weights

```bash
pip install -e ".[train]"      # torch, transformers, peft (install a CUDA torch first for GPU)
distill train lora --base Qwen/Qwen2.5-0.5B-Instruct --out adapters/2026-11
```

An experiment, not the main path: answers come from curated knowledge looked up at question
time, which cites its sources and changes the moment the knowledge does. Training is how to
find out whether a small model can also carry some of it in its weights.

`--base` takes any open-weight causal language model on the Hugging Face hub (Qwen, Llama,
Mistral, Gemma, Phi ...) or a local path. Models served only behind an API (GPT, Gemini,
Claude) cannot be trained this way: LoRA needs the weights. Use them as the curator instead.

This is SLEEP's last step: consolidating into the weights, then rehearsing before trusting
the result. `train lora` exports the dream data (probe and brief Q&A grounded in curated
units), holds out a share of the *questions*, trains a LoRA adapter on the answers only, then
asks base and adapted model -- with no retrieved context -- the training questions, the
held-out questions and six general questions unrelated to your organization. The curator's
model judges every answer. The verdict is **ADOPT** only if the adapter

- gets at least half the training questions right (`--min-trained 0.5`), more than the base;
- does clearly better than the base on the held-out phrasings (`--min-held-out-gain 0.2`): a
  model that only repeats its training answers is worse than looking them up;
- did not forget general ability beyond one question in six.

With fewer than 20 held-out questions (`--min-held-out`) the verdict is **NOT ENOUGH DATA**:
a fifth of the questions are held out, so that takes about a hundred probes and brief
questions, which rehearsal and briefs add as the factory runs. The scores and each rule's
result land in `distill_report.json` next to the adapter.

What to expect: a 0.5B model on CPU, 61 examples from a young factory and 3 epochs (about 10
minutes) memorized 6 of 40 training answers word for word, got none of the held-out
phrasings, and answered those confidently and wrongly -- rejected. Small data teaches a
model to recite, not to know. Training needs hundreds of examples, and beyond about 1B
parameters a GPU: roughly 4 GB for 0.5B-1.5B, 16-24 GB for 7B-8B with LoRA.

Only `everyone`-visible knowledge is trained on, because weights cannot enforce access
control. `distill export dream out.jsonl` gives the same data for TRL, Axolotl or Unsloth.

## Development

```bash
pip install -e ".[dev]"
pytest              # scripted model, hashing embedder: deterministic, no network
ruff check src tests && mypy src
```

Layout: `wake/` (ingest, chunk, embed, scrub, ACL, injection), `connectors/`, `sleep/` (the
seven stages), `serve/` (answer, REST + web, MCP, Slack), `store/` (SQLite index + FTS5 +
vectors, git store), `eval/`, `train/`.

The web app lives in `web/` (Next.js, Tailwind, shadcn/ui, Motion). `cd web && npm run export`
builds it into `src/distill/serve/web`, which `distill serve` serves at `/`. The build is
committed, so installing distill needs no Node. See [web/README.md](web/README.md) for running
it on its own server or in development.

## Contributing, security, license

Contributions are welcome: see [CONTRIBUTING.md](CONTRIBUTING.md) for setup and the checks CI
runs. Report vulnerabilities privately as described in [SECURITY.md](SECURITY.md), not in a
public issue. Everyone taking part follows the [Code of Conduct](CODE_OF_CONDUCT.md).

distill is released under the [MIT License](LICENSE).
