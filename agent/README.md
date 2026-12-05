# distill-agent

A small program (about 2 MB, no runtime) for the machines where people and agents work.
It connects them to a distill knowledge factory.

## Install

```sh
# macOS / Linux
curl -fsSL https://github.com/Santhosraj/distill/releases/latest/download/install.sh | sh
```

```powershell
# Windows (PowerShell)
irm https://github.com/Santhosraj/distill/releases/latest/download/install.ps1 | iex
```

The installers put it in `~/.distill/bin` after checking it against the release's
`SHA256SUMS` (on Windows they also add that folder to your PATH). `DISTILL_VERSION=v0.1.0`
pins a release; `DISTILL_DOWNLOAD_URL` installs from your own mirror of a release's files.
Releases have builds for Linux (x86_64, aarch64; static, any distribution), macOS (Intel,
Apple silicon) and Windows (x64). Or build it yourself (below).

## Use

```sh
distill-agent login --url https://distill.acme.internal --key dk_...
distill-agent connect claude-code --install      # Claude Code plugin
distill-agent connect claude-desktop --install   # Claude Desktop (runs `distill-agent mcp`)
distill-agent connect cursor                     # paste-ready setup for any platform
distill-agent ask "How do I deploy billing?"
distill-agent search "churn table"
distill-agent flag "Billing deploys need two approvals now" --fix "..."
distill-agent context                            # what agents get at session start
```

| Command | What it does |
|---|---|
| `login` / `logout` / `status` | Save, forget or check the factory URL and key (`~/.distill/agent.json`) |
| `connect [platform] [--install]` | Setup for 11 platforms, with your URL and key filled in. Installs Claude Code and Claude Desktop |
| `mcp` | Local MCP server (stdio) that forwards to the factory. Tools and their schemas come from the server, so it never needs updating |
| `hook session-end` | Claude Code's SessionEnd hook: sends the finished session to the curator. It always exits 0, so it never breaks a session |
| `ask`, `search`, `flag`, `context` | The knowledge from the command line and scripts |

Settings are resolved in this order: `--url`/`--key`, then the Claude Code plugin options
(`CLAUDE_PLUGIN_OPTION_*`), then `DISTILL_URL`/`DISTILL_KEY`, then the saved login, then
`http://127.0.0.1:8780`.

When it installs something, it copies itself to `~/.distill/bin` and points the plugin hook
and the Claude Desktop config there. Deleting the download folder or cleaning the build
breaks nothing.

## Build

```sh
cargo build --release            # target/release/distill-agent(.exe)
cargo test
```

It embeds the Claude Code plugin from `../src/distill/integrations/claude_code` at build time.
It depends on four crates: clap, serde, serde_json and ureq (rustls).

Formatting follows `rustfmt.toml` (`cargo fmt`); CI also runs `cargo clippy -- -D warnings`.

Release binaries come from `.github/workflows/release.yml` when a `v*` tag is pushed. Linux
builds are static musl binaries made with `cargo zigbuild`.
