# Getting started

distill turns what you or your organization writes into curated, cited knowledge. Your agents
(Claude Code, Claude, Codex, Cursor, VS Code ...) read it, and people review what changes. It
has two parts:

- **The factory** (`distill serve`, Python). It runs on one machine or server. It reads your
  sources, curates them with a model you choose, and serves agents over MCP and HTTP.
- **`distill-agent`** (Rust, about 2 MB). It runs on each person's machine. It connects their
  Claude Code, Codex and Claude Desktop to the factory, signs them in, and gives them a
  terminal console.

Nobody handles keys: people sign in with their account, and their agent platform keeps the
token.

Pick your path: **[Just me](#just-me)** or **[An organization](#an-organization)**.

---

## Just me

The factory runs on your own computer and reads your own folders. Nothing leaves the machine
when you use a local model.

### 1. Install (about 10 minutes)

You need Python 3.11+, git, and [Ollama](https://ollama.com) (or any OpenAI-compatible model
server). On Windows, tick *Add python.exe to PATH* in the Python installer.

```sh
git clone https://github.com/Santhosraj/distill && cd distill
python -m venv .venv
.venv\Scripts\activate            # Windows;  source .venv/bin/activate  on macOS/Linux
pip install -e ".[embed,mcp,server]"
ollama pull qwen3:4b              # fits a 4 GB GPU; qwen3:8b or larger if you can
```

Qwen is only an example. distill works with any model your server has, and with any
OpenAI-compatible endpoint; see [Any model, any server](README.md#any-model-any-server).

Then install `distill-agent` (it goes to `~/.distill/bin`, checked against the release's
SHA-256 sums):

```sh
# macOS / Linux
curl -fsSL https://github.com/Santhosraj/distill/releases/latest/download/install.sh | sh
```

```powershell
# Windows (PowerShell)
irm https://github.com/Santhosraj/distill/releases/latest/download/install.ps1 | iex
```

Then open a new terminal, so the `PATH` change applies.

Or download the binary for your system from
[Releases](https://github.com/Santhosraj/distill/releases), or build it with
[Rust](https://rustup.rs): `cd agent && cargo build --release`.

### 2. Create your factory

```sh
distill init ~/my-knowledge --org "Your name" --model qwen3:4b
```

Edit `~/my-knowledge/distill.yaml`. The generated file already has a `sources:` block, an
`auto:` block, and `auth:` commented out. Replace `sources:`, uncomment `auth:`, and add
`public_url` under the existing `auto:`, so that it contains:

```yaml
sources:
  - name: work
    type: folder
    path: /path/to/your/documents      # Markdown, text, PDF, Word, HTML
    acl: [everyone]
    options:
      exclude: [personal, archive]       # folders to leave out

auth:
  sign_in: [{type: local}]             # one-click sign-in, only on this computer
  owners: [you@example.com]            # you: reviewer + admin

auto:
  public_url: http://127.0.0.1:8780
```

distill never reads secret files (`.env`, keys, credentials), editor lock files, or
dependency and build folders (`node_modules`, `site-packages`, `dist` ...).

### 3. Run it

```sh
cd ~/my-knowledge
distill doctor        # checks the model server, models and embedder
distill serve         # reads, curates and serves on its own; leave it running
```

To have it start at login, run `python -m distill serve` from that folder:

- **Windows:** Task Scheduler, *At log on*, running `pythonw.exe -m distill serve`.
- **macOS:** a `launchd` agent.
- **Linux:** a systemd user service.

The first build takes a while on a small local model. Knowledge appears as it goes.

### 4. Connect your agents (2 minutes)

```sh
distill-agent login http://127.0.0.1:8780          # browser: Continue
distill-agent connect claude-code --install
```

Then, in Claude Code: `/mcp`, choose **distill**, choose **Authenticate**.

For other platforms, `distill-agent connect` lists every platform, and
`distill-agent connect codex` prints the setup for Codex.

`local` sign-in only lets in the person at this computer. To let other people use your
factory, set it up as in [An organization](#an-organization): on a server, behind HTTPS,
with Google or Microsoft sign-in.

### Common snags

| Problem | Fix |
|---|---|
| `distill` is not recognized | The virtual environment isn't active in this terminal. Run `.venv\Scripts\activate` (macOS/Linux: `source .venv/bin/activate`) from the clone. |
| PowerShell won't run the activate script | Run `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` once. |
| `distill-agent` is not recognized | Open a new terminal after installing it. |
| `distill doctor` can't reach the model server | Start Ollama, and pull the model named in `distill.yaml`. |
| `distill-agent login` says it can't reach the factory | `distill serve` isn't running, or the URL differs from `auto.public_url`. |

### 5. Use it

- **Ask** your agent anything about your work. It checks distill first and cites the source.
- **Review** what the factory wants to change: `/distill:inbox` and `/distill:review` in
  Claude Code, or `distill-agent` in a terminal (`/inbox`, `/show 1`, `/approve 1`, or plain
  questions).
- **Correct it:** tell your agent "that's wrong, it's X". It reports the correction, and the
  next sleep proposes the fix for you to approve.
- **Look around** in the web app at http://127.0.0.1:8780: the review queue with side-by-side
  changes, every unit's trace from source to use, the knowledge graph, and who reads what.
  Press ⌘K (Ctrl+K) anywhere to search or jump.

---

## An organization

The factory runs on a server. Everyone signs in with their company account, and their access
follows rules you set.

### 1. Deploy the factory

On a Linux VM (a GPU helps with local models):

```sh
git clone https://github.com/Santhosraj/distill && cd distill/deploy
# edit factory/distill.yaml (below), then:
docker compose up -d --build
docker compose exec ollama ollama pull qwen3:8b
# then set llm.models.strong: qwen3:8b in factory/distill.yaml (there is no default model)
# and restart: docker compose restart distill
```

Put HTTPS in front of it, for example with Caddy (`distill.example.com { reverse_proxy
localhost:8780 }`), and set `auto.public_url: https://distill.example.com`.

Instead of local Ollama you can point `llm:` at any OpenAI-compatible endpoint: one your
company runs (vLLM, an internal gateway ...), a rented GPU, or a hosted provider (OpenAI,
Azure, Gemini, Mistral, Groq, Together, OpenRouter ...). Each step can use a different model,
so the routine extraction can stay on a small local model while consolidation and judging go
to a stronger one; see [Any model, any server](README.md#any-model-any-server). A hosted
provider receives the text of your documents. distill does not call any hosted model unless
you configure one.

### 2. Turn on sign-in

Google and Microsoft sign-in are covered by tests but haven't yet been tried with live
accounts. Please report anything that goes wrong.

Register an OAuth app with your identity provider, with redirect URI
`https://distill.example.com/auth/callback`:

- **Google Workspace:** Google Cloud console, *APIs & Services*, *Credentials*, *OAuth
  client ID* (web application).
- **Microsoft Entra ID:** *App registrations*, *New registration* (web redirect URI), then
  create a client secret.

```yaml
auth:
  sign_in:
    - {type: google, client_id: "...apps.googleusercontent.com", client_secret_env: GOOGLE_SECRET}
    # - {type: microsoft, tenant: "<tenant id>", client_id: "...", client_secret_env: MS_SECRET}
  allow_domains: [example.com]         # every company account may sign in
  owners: [admin@example.com]          # runs the factory
  groups:
    - {domains: [example.com], groups: [staff]}
    - {emails: [lead@example.com, ops@example.com], groups: [reviewers]}
    - {emails: [cfo@example.com], groups: [finance, leadership]}
```

Put the client secret in the environment, never in the file. With Docker, add
`GOOGLE_SECRET: ${GOOGLE_SECRET}` under the distill service's `environment:`.

- **Domains are checked strictly.** A personal Gmail account using a company address is
  refused, and Microsoft accounts are accepted only from tenants you name.
- **Access changes take effect quickly.** Rules are re-checked at every token refresh, so
  removing someone takes effect within an hour.

### 3. Add your sources

Each source has an `acl`: the groups that may read what is learned from it. A unit learned
from several sources is readable only by groups allowed by all of them.

```yaml
sources:
  - {name: handbook, type: folder, path: /data/handbook, acl: [staff]}
  - {name: eng, type: github, options: {repos: [example/platform], token_env: GITHUB_TOKEN},
     acl: [staff]}
  - {name: wiki, type: confluence, options: {base_url: "https://example.atlassian.net/wiki"},
     acl: [staff]}
  - {name: leadership, type: folder, path: /data/leadership, acl: [leadership]}
```

For GitHub, create a fine-grained personal access token limited to those repositories, with
read-only access to *Contents*, *Issues* and *Pull requests*, and put it in the environment
as `GITHUB_TOKEN`. Public repositories work without one, at 60 requests an hour. A large first
sync then finishes over several hours.

Slack (export), Notion, Google Drive and agent session transcripts are also supported. See
the README for each source's options.

### 4. Roll it out to people

Send everyone the URL and two lines: install `distill-agent` (above), then

```sh
distill-agent connect claude-code --install --url https://distill.example.com
```

To serve the installers from inside your network, mirror a release's files and point people
at it with `DISTILL_DOWNLOAD_URL=https://mirror.example.com/distill`.

Then, in Claude Code: `/mcp`, choose **distill**, choose **Authenticate**, and sign in with
their company account. For other platforms:

| Platform | Setup |
|---|---|
| **Claude (claude.ai)** | Settings, *Connectors*, *Add custom connector*: `https://distill.example.com/mcp`, then sign in |
| **Codex** | In `~/.codex/config.toml`: `[mcp_servers.distill]` with `url = "https://distill.example.com/mcp"` |
| **Cursor / VS Code** | The `/mcp` URL in their MCP config; they sign in when it connects |
| **Claude Desktop** | `distill-agent login` then `distill-agent connect claude-desktop --install` |
| **Your own agents** | `pip install "distill @ git+https://github.com/Santhosraj/distill"`, then `from distill.client import Distill` (tool definitions for any model). Or plain HTTP at `/api`, documented at `/docs` |

Headless bots that can't sign in get a key: `distill keys add support-bot --groups staff`.

### 5. Run it

- **Reviewers** decide what the factory holds back: corrections, replacements,
  contradictions, and anything learned from agent sessions. They can do this in Claude Code
  (`/distill:review`), with `distill-agent`, or in the web app.
- **Notifications:** set `auto.notify_webhook_env` to a Slack or Teams incoming webhook, and
  reviewers are told when something needs them.
- **Usage:** the web app's *Agents* page shows who uses what, and which questions went
  unanswered.

---

## What runs where

| | Individual | Organization |
|---|---|---|
| Factory | your computer (`distill serve`) | a server (Docker), behind HTTPS |
| Model | Ollama locally | Ollama on a GPU, or your company's OpenAI-compatible endpoint |
| Sign-in | `local` (one click), or GitHub/Google | Google Workspace or Microsoft Entra |
| People | you, as owner | everyone in your domain; reviewers by rule |
| Agents | Claude Code, Codex, Claude Desktop ... | the same, for everyone, plus your own agents |
| Data | never leaves your machine | stays on your server |
