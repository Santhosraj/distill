# Contributing to distill

Thanks for helping. Bug reports, fixes, new connectors, platform integrations and docs are all
welcome. For anything large, open an issue first so we can agree on the shape before you
build it.

## What distill is trying to be

A few principles decide most design questions. Please keep them in mind:

- **Agents first.** Agents are the main readers, through MCP, the Claude Code plugin,
  `distill-agent`, the Python client and HTTP. Every capability must be reachable by an agent.
  The web app is a place for people to look and decide, so never make something web-only.
- **People decide.** Anything that would change what the organization believes goes through
  the review gate. Agents report and propose; they never edit knowledge directly.
- **Any model, no vendor lock-in.** The model layer speaks the OpenAI-compatible and Ollama
  protocols over plain HTTP. Don't add a vendor SDK, and don't ship a default model: the
  person running the factory chooses.
- **Permissions follow the sources.** A unit is readable only by groups allowed by every
  source it came from. Changes must never widen what someone can read.
- **Every claim cites its source**, and history is kept: superseding a unit retires it, never
  overwrites it.
- **Hands off secrets.** distill never reads `.env` files, keys or credentials, and scrubs
  secrets at ingest.

## Set up

You need Python 3.11+ and git. Rust is needed only for `distill-agent`, and Node 22+ only for
the web app.

```sh
git clone https://github.com/Santhosraj/distill && cd distill
python -m venv .venv
.venv/Scripts/activate            # Windows;  source .venv/bin/activate  on macOS/Linux
pip install -e ".[dev]"
```

The tests use a scripted model and a hashing embedder, so they need no model server, GPU or
network. To try the whole pipeline: `distill demo acme-offline --offline`.

## Checks

CI runs these on Linux, macOS and Windows. Run the ones for the parts you touched before
opening a pull request:

```sh
# Python (src/, tests/)
ruff check src tests
mypy src
pytest

# distill-agent (agent/)
cd agent
cargo fmt --check
cargo clippy --all-targets -- -D warnings
cargo test

# Web app (web/)
cd web
npm ci
npm run lint
npm run typecheck
npm run export        # rebuilds src/distill/serve/web; commit the result with your change
```

The built web app is committed so that installing distill needs no Node. CI fails if
`src/distill/serve/web` does not match the sources in `web/`.

## Pull requests

- Keep each pull request to one change, with tests for new behaviour and bug fixes.
- Update the docs it affects (README, GETTING_STARTED, INTEGRATIONS, agent/README).
- Write commit messages that say what changed and why, in the imperative ("Add Notion
  pagination", not "Added ...").
- Never commit secrets, `distill-data/`, or a real organization's documents. Test fixtures
  must be synthetic, like the Acme corpus in `src/distill/fixtures`.

By contributing, you agree that your contribution is licensed under the project's
[MIT License](LICENSE).

## Releasing (maintainers)

1. Set the same version in `pyproject.toml`, `src/distill/__init__.py` and
   `agent/Cargo.toml`, and run `cargo build` in `agent/` so `Cargo.lock` follows.
2. Commit, then tag and push: `git tag v0.2.0 && git push origin v0.2.0`.
3. `.github/workflows/release.yml` checks the versions, builds `distill-agent` for Linux,
   macOS and Windows and the Python package, and publishes a GitHub release with the
   installers and `SHA256SUMS`. A tag with a hyphen (`v0.2.0-rc.1`) makes a pre-release.

## Code of conduct

Everyone taking part follows the [Code of Conduct](CODE_OF_CONDUCT.md).
