# Connecting agents to distill

distill is your organization's knowledge factory. It runs on one server, keeps the
organization's knowledge curated and cited, and serves it to agents. This guide is for the
people connecting their own Claude, their tools and their agents to it.

Every connection uses **a key**. The key decides what that agent can read, and its questions
and reports carry the key's name.

## 1. Get a key

- **Web app:** open the factory (e.g. `https://distill.acme.internal`) → **Connect an agent**
  → *Issue key*. Choose who holds it and what it may read. The key is shown **once**.
- **Command line, on the server:**
  `distill keys add priya-laptop --groups everyone,engineering`
- **Revoking** takes effect immediately: the *Revoke* button, or `distill keys revoke <name>`.

Use one key per agent or laptop. Then the Agents page shows who uses what, and you can
revoke one without breaking the others.

## 2. Install `distill-agent` (people's machines)

`distill-agent` is one small program (about 2 MB, nothing else to install). It installs the
platform integrations, acts as a local MCP server for apps that need one, and sends finished
Claude Code sessions to the curator.

```sh
distill-agent login --url https://distill.acme.internal --key dk_...
distill-agent status                     # who the factory says you are
distill-agent connect                    # list platforms
```

Build it with `cargo build --release` in `agent/` (Rust 1.80+), or take the binary for your OS
from whoever runs the factory. The Python package has the same `connect` command
(`pip install "distill[mcp]"`, then `distill connect ...`) if you'd rather use that.

## 3. Connect your platform

`distill-agent connect <platform>` prints the setup with your URL and key filled in. The web
app's Connect page shows the same thing.

| Platform | How |
|---|---|
| **Claude Code** | `distill-agent connect claude-code --install`, which installs the plugin (below) |
| **Claude Desktop** | `distill-agent connect claude-desktop --install`: Desktop runs `distill-agent mcp` as a local server |
| **Claude (claude.ai)** | Settings → Connectors → *Add custom connector*: URL `https://<factory>/mcp`, request header `Authorization: Bearer <key>`. Needs the factory on public HTTPS |
| **Cursor** | `~/.cursor/mcp.json`: `{"mcpServers": {"distill": {"url": "https://<factory>/mcp", "headers": {"Authorization": "Bearer <key>"}}}}` |
| **VS Code** (Copilot agent mode) | `.vscode/mcp.json`: `{"servers": {"distill": {"type": "http", "url": "https://<factory>/mcp", "headers": {...}}}}` |
| **Any MCP client** | Streamable HTTP at `https://<factory>/mcp` with the bearer key. Stdio-only clients run `distill-agent mcp` (`DISTILL_URL`, `DISTILL_KEY`) |
| **Claude Agent SDK** | `mcp_servers={"distill": {"type": "http", "url": ..., "headers": ...}}`, and `system_prompt=Distill(url, key).context()` |
| **OpenAI Agents SDK** | `MCPServerStreamableHttp(params={"url": ..., "headers": ...})`, with the context in `instructions` |
| **LangChain / LangGraph** | `MultiServerMCPClient({"distill": {"transport": "streamable_http", "url": ..., "headers": ...}})` |
| **Any model with function calling** | `from distill.client import Distill`: `kb.tools("openai" \| "anthropic")`, `kb.call(name, args)`, `kb.context()` |
| **Anything that speaks HTTP** | `GET /api/tools?format=openai\|anthropic\|mcp` and `POST /api/tools/call` give the tools without MCP; `/api/context`, `/api/ask` and the rest are at `/docs` |

### The Claude Code plugin

`distill-agent connect claude-code --install` adds a local marketplace and installs the
`distill` plugin. It stores the URL in the plugin's settings and the key in your system's
credential store. The plugin gives you:

- **The knowledge as tools**, limited to what your key may read.
- **The organization's summary at session start.** This covers the most-used knowledge, the
  topics, and the questions nothing answers yet, so Claude neither guesses nor searches blind.
- **A skill (`org-knowledge`)** that tells Claude to check before answering anything
  organization-specific, and to report what turns out wrong.
- **Finished sessions sent to the curator.** Corrections you make in conversation ("no, that
  table moved to `finance.churn_v2`") can become knowledge, after a reviewer approves them.
  Turn this off with `--no-sessions`, or limit it to some folders with
  `--trace-dirs "C:\work\acme"`.

Change settings later with `claude plugin configure distill@distill`. Remove the plugin with
`claude plugin uninstall distill@distill`.

## What agents get

Each tool is the same over MCP, the bridge, the REST tools endpoint and the client library:

| Tool | Use |
|---|---|
| `ask` | A cited answer. If nothing is written down it says so, and logs the question as a gap |
| `search_knowledge`, `get_unit` | Units with sources, owner, freshness and staleness warnings |
| `list_topics`, `browse_topic`, `get_brief` | What exists; a topic's precomputed brief |
| `find_experts` | Who knows, when nothing is written down |
| `whats_new` | What changed recently |
| `get_context` | The session-start summary, for clients that don't load it on their own |
| `flag_knowledge` | Report something wrong or missing. Agents never edit; a curator and a reviewer do |

## What people see

On the factory's web app:

- **Inbox:** decisions waiting, reports from agents, questions nothing answered, and what was
  applied automatically this week (with *Retire*).
- **Agents:** each key's tool calls, questions, answer rate and last visit.
- **Connect an agent:** keys and setup for every platform above.

## Privacy and access

- A key reads only its groups. A unit learned from a private source keeps that source's
  audience. Briefs, the injected summary and search all respect it.
- Questions are logged with the key's name. The digest reports them as counts only.
- Session transcripts are scrubbed of secrets, never served raw, and every change learned
  from them waits for a reviewer.
- The factory uses no hosted AI unless you configure one: models run wherever `llm` in
  `distill.yaml` points (Ollama by default).

## Running the factory

See the README. In short: `distill serve` on a machine, or `deploy/docker-compose.yml`
(distill + Ollama) on a server. For HTTPS, put a reverse proxy in front and set
`auto.public_url`. Agents then use `https://<that host>/mcp`.
