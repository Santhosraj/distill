"""How to connect an agent platform to a knowledge factory: one source for ``distill
connect`` and the web app's Connect page.

Every guide is filled in with the factory's URL and the person's key, ready to paste. Two
platforms can also be set up automatically by ``distill connect <platform> --install``:
Claude Code (installs the plugin) and Claude Desktop (adds the local bridge to its config).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from dataclasses import asdict, dataclass, field
from importlib import resources
from pathlib import Path
from typing import Any

from .errors import DistillError

KEY_PLACEHOLDER = "<your key>"


@dataclass
class Guide:
    platform: str
    title: str
    kind: str                     # "plugin", "mcp", "library", "http"
    summary: str
    steps: list[str] = field(default_factory=list)
    file: str | None = None       # where the snippet goes, if it is a config file
    snippet: str = ""
    lang: str = "json"
    installable: bool = False

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _j(obj: Any) -> str:
    return json.dumps(obj, indent=2)


def claude_desktop_config_path(platform: str = sys.platform) -> Path:
    home = Path.home()
    if platform == "win32":
        base = Path(os.environ.get("APPDATA", str(home / "AppData/Roaming")))
        return base / "Claude/claude_desktop_config.json"
    if platform == "darwin":
        return home / "Library/Application Support/Claude/claude_desktop_config.json"
    return home / ".config/Claude/claude_desktop_config.json"


def guides(url: str, key: str | None = None, *, distill_cmd: str = "distill",
           sign_in: bool = False) -> dict[str, Guide]:
    """Setup for every platform. With ``sign_in`` (the factory uses sign-in), the MCP
    platforms connect with no key at all: the platform runs the sign-in and keeps the token."""
    out = _key_guides(url, key, distill_cmd)
    if sign_in:
        out.update(_sign_in_guides(url))
    return out


def _sign_in_guides(url: str) -> dict[str, Guide]:
    url = url.rstrip("/")
    mcp_url = f"{url}/mcp"
    note = ("You sign in with your account when it first connects; the platform keeps and "
            "refreshes the token. No key.")
    g = [
        Guide("claude-code", "Claude Code", "plugin",
              "The distill plugin: the knowledge as tools, the organization's summary at the "
              "start of every session, a skill, and for reviewers the tools to run the "
              "factory. " + note,
              steps=[f"distill-agent connect claude-code --url {url} --install",
                     "In Claude Code: /mcp, choose distill, sign in.",
                     "Optional, to hand finished sessions to the curator: distill-agent login"],
              snippet=f"distill-agent connect claude-code --url {url} --install",
              lang="shell", installable=True),
        Guide("claude-ai", "Claude (claude.ai)", "mcp",
              "A custom connector; claude.ai connects from Anthropic's cloud, so the factory "
              "must be on public HTTPS. " + note,
              steps=["Settings > Connectors > Add custom connector", f"URL: {mcp_url}",
                     "Then Connect, and sign in when asked."],
              snippet=f"URL:  {mcp_url}", lang="text"),
        Guide("codex", "Codex (CLI and IDE)", "mcp",
              "Remote MCP server with sign-in. " + note,
              steps=["Add the snippet to the file below and restart Codex.",
                     "If Codex does not offer to sign in on its own, see its MCP "
                     "authentication docs (OAuth for remote servers)."],
              file="~/.codex/config.toml",
              snippet=f'[mcp_servers.distill]\nurl = "{mcp_url}"', lang="toml"),
        Guide("cursor", "Cursor", "mcp", "Streamable HTTP MCP server. " + note,
              file="~/.cursor/mcp.json (or .cursor/mcp.json in a project)",
              snippet=_j({"mcpServers": {"distill": {"url": mcp_url}}})),
        Guide("vscode", "VS Code (Copilot agent mode)", "mcp",
              "Streamable HTTP MCP server. " + note,
              file=".vscode/mcp.json in the workspace, or your user mcp.json",
              snippet=_j({"servers": {"distill": {"type": "http", "url": mcp_url}}})),
        Guide("mcp", "Any MCP client", "mcp",
              "Streamable HTTP with OAuth sign-in (discovery, dynamic registration, PKCE). "
              + note,
              snippet=(f"URL:  {mcp_url}\n\nstdio:  distill-agent login   (once)\n"
                       f"        distill-agent mcp     (DISTILL_URL={url})"), lang="text"),
        Guide("claude-desktop", "Claude Desktop", "mcp",
              "Claude Desktop runs the distill-agent bridge locally; it uses your "
              "distill-agent sign-in.",
              steps=[f"distill-agent login --url {url}",
                     f"distill-agent connect claude-desktop --url {url} --install"],
              file=str(claude_desktop_config_path()),
              snippet=_j({"mcpServers": {"distill": {
                  "command": "distill-agent", "args": ["mcp"], "env": {"DISTILL_URL": url}}}}),
              installable=True),
    ]
    return {x.platform: x for x in g}


def _key_guides(url: str, key: str | None, distill_cmd: str) -> dict[str, Guide]:
    url = url.rstrip("/")
    mcp_url = f"{url}/mcp"
    k = key or KEY_PLACEHOLDER
    auth = {"Authorization": f"Bearer {k}"}
    out = [
        Guide(
            "claude-code", "Claude Code", "plugin",
            "The distill plugin: the knowledge as tools, the organization's summary loaded at "
            "the start of every session, a skill that tells Claude when to use it, and "
            "finished sessions handed to the curator (opt-out).",
            steps=[f"distill-agent connect claude-code --url {url} --key {k} --install",
                   "Restart Claude Code. `/mcp` shows distill connected; `/plugin` shows the "
                   "plugin. To stop sending sessions: `claude plugin configure distill`."],
            snippet=f"distill-agent connect claude-code --url {url} --key {k} --install"
                    f"\n\n# or, with Python:  distill connect claude-code --url {url} "
                    f"--key {k} --install",
            lang="shell", installable=True),
        Guide(
            "claude-desktop", "Claude Desktop", "mcp",
            "Claude Desktop launches local commands, so it reaches the factory through the "
            "distill-agent bridge: one small program, nothing else to install, no data kept "
            "locally.",
            steps=[f"distill-agent connect claude-desktop --url {url} --key {k} --install",
                   "or add the snippet to the file below by hand (use the full path to "
                   "distill-agent), then restart Claude Desktop.",
                   f"With Python instead: {distill_cmd} mcp --url {url} (pip install "
                   "\"distill[mcp]\")."],
            file=str(claude_desktop_config_path()),
            snippet=_j({"mcpServers": {"distill": {
                "command": "distill-agent", "args": ["mcp"],
                "env": {"DISTILL_URL": url, "DISTILL_KEY": k}}}}),
            installable=True),
        Guide(
            "codex", "Codex (CLI and IDE)", "mcp",
            "The knowledge, and for reviewer keys the tools to run the factory, in Codex. Codex "
            "loads the factory's summary as server guidance at the start of a session, and "
            "asks before running tools that change something.",
            steps=[f"distill-agent connect codex --url {url} --key {k} --install",
                   "or add the snippet to the file below, and set the DISTILL_KEY environment "
                   "variable to your key; then restart Codex. `/mcp` in Codex lists distill."],
            file="~/.codex/config.toml",
            snippet=(f'[mcp_servers.distill]\nurl = "{mcp_url}"\n'
                     f'bearer_token_env_var = "DISTILL_KEY"   # DISTILL_KEY={k}'),
            lang="toml", installable=True),
        Guide(
            "claude-ai", "Claude (claude.ai)", "mcp",
            "Add the factory as a custom connector. claude.ai connects from Anthropic's cloud, "
            "so the factory must be reachable over public HTTPS.",
            steps=["Settings > Connectors > Add custom connector",
                   f"URL: {mcp_url}",
                   f"Request header: Authorization = Bearer {k}",
                   "Sign-in: No sign in (the header is the credential)"],
            snippet=f"URL:     {mcp_url}\nHeader:  Authorization: Bearer {k}", lang="text"),
        Guide(
            "cursor", "Cursor", "mcp", "Streamable HTTP MCP server.",
            file="~/.cursor/mcp.json (or .cursor/mcp.json in a project)",
            snippet=_j({"mcpServers": {"distill": {"url": mcp_url, "headers": auth}}})),
        Guide(
            "vscode", "VS Code (Copilot agent mode)", "mcp", "Streamable HTTP MCP server.",
            file=".vscode/mcp.json in the workspace, or your user mcp.json",
            snippet=_j({"servers": {"distill": {"type": "http", "url": mcp_url,
                                                "headers": auth}}})),
        Guide(
            "mcp", "Any MCP client", "mcp",
            "Streamable HTTP at the URL below with the key as a bearer token. Clients that "
            "only run local commands use the bridge command instead.",
            snippet=f"URL:     {mcp_url}\nHeader:  Authorization: Bearer {k}\n\n"
                    f"stdio:   distill-agent mcp   (DISTILL_URL={url}, DISTILL_KEY=...)",
            lang="text"),
        Guide(
            "claude-agent-sdk", "Claude Agent SDK", "mcp",
            "Give the agent the factory as an MCP server, and the summary as its system "
            "prompt.",
            snippet=f'''from claude_agent_sdk import ClaudeAgentOptions
from distill.client import Distill

kb = Distill("{url}", "{k}")
options = ClaudeAgentOptions(
    system_prompt=kb.context(),
    mcp_servers={{"distill": {{"type": "http", "url": "{mcp_url}",
                              "headers": {{"Authorization": "Bearer {k}"}}}}}},
)''', lang="python"),
        Guide(
            "openai-agents", "OpenAI Agents SDK", "mcp",
            "Streamable HTTP MCP server, plus the summary in the agent's instructions.",
            snippet=f'''from agents import Agent
from agents.mcp import MCPServerStreamableHttp
from distill.client import Distill

kb = Distill("{url}", "{k}")
distill_mcp = MCPServerStreamableHttp(params={{
    "url": "{mcp_url}", "headers": {{"Authorization": "Bearer {k}"}}}})
agent = Agent(name="assistant", instructions=kb.context(), mcp_servers=[distill_mcp])''',
            lang="python"),
        Guide(
            "langchain", "LangChain / LangGraph", "mcp",
            "Through langchain-mcp-adapters; the tools work in any LangGraph agent.",
            snippet=f'''from langchain_mcp_adapters.client import MultiServerMCPClient
from distill.client import Distill

kb = Distill("{url}", "{k}")
client = MultiServerMCPClient({{"distill": {{
    "transport": "streamable_http", "url": "{mcp_url}",
    "headers": {{"Authorization": "Bearer {k}"}}}}}})
tools = await client.get_tools()        # pass to create_react_agent(model, tools, ...)
system_prompt = kb.context()''', lang="python"),
        Guide(
            "function-calling", "Any model with function calling", "library",
            "No MCP needed: the client gives tool definitions in OpenAI or Anthropic format "
            "and runs the call the model picks. Works with Ollama, vLLM, LiteLLM, OpenAI, "
            "Claude.",
            snippet=f'''from distill.client import Distill

kb = Distill("{url}", "{k}")
system = kb.context()                       # start of every session
tools = kb.tools("openai")                  # or kb.tools("anthropic")
# ... the model returns a tool call (name, arguments):
result = kb.call(name, arguments)           # feed back as the tool result
# at the end of the session, let the curator learn from it:
kb.send_trace(session_id, messages)         # [{{"role": ..., "content": ...}}, ...]''',
            lang="python"),
        Guide(
            "rest", "HTTP / any language", "http",
            f"The same operations as plain HTTP. OpenAPI: {url}/openapi.json, docs: {url}/docs",
            snippet=f'''curl -H "Authorization: Bearer {k}" {url}/api/context
curl -H "Authorization: Bearer {k}" -H "Content-Type: application/json" \\
     -d '{{"question": "How do I deploy billing?"}}' {url}/api/ask
curl -H "Authorization: Bearer {k}" -H "Content-Type: application/json" \\
     -d '{{"what_is_wrong": "...", "suggested_update": "..."}}' {url}/api/flags''',
            lang="shell"),
    ]
    return {g.platform: g for g in out}


# -- automatic installs ----------------------------------------------------------------------

def plugin_marketplace_dir() -> Path:
    """The Claude Code marketplace shipped inside the package."""
    return Path(str(resources.files("distill") / "integrations" / "claude_code"))


def stage_marketplace() -> Path:
    """Copy the plugin marketplace to ~/.distill/claude-code-marketplace -- the one place
    both installers (this one and distill-agent) register, so updates find it."""
    dest = Path.home() / ".distill" / "claude-code-marketplace"
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(plugin_marketplace_dir(), dest,
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    return dest


def _run(cmd: list[str], stdin: str | None = None) -> str:
    proc = subprocess.run(cmd, input=stdin, capture_output=True, text=True, check=False,  # noqa: S603
                          encoding="utf-8")
    if proc.returncode != 0:
        raise DistillError(f"{' '.join(cmd[:4])} failed: {(proc.stderr or proc.stdout).strip()}")
    return proc.stdout


def install_claude_code(url: str, key: str | None, *, send_sessions: bool = True,
                        trace_dirs: str = "") -> list[str]:
    """Add the marketplace and install the plugin: ``distill`` (sign in, no key) when no key
    is given, ``distill-key`` otherwise. The other variant is removed, so they never double."""
    claude = shutil.which("claude")
    if claude is None:
        raise DistillError("the `claude` command was not found; install Claude Code first")
    done: list[str] = []
    market = str(stage_marketplace())
    listed = _run([claude, "plugin", "marketplace", "list"])
    if "distill" in listed:
        _run([claude, "plugin", "marketplace", "update", "distill"])
        done.append("updated the distill marketplace")
    else:
        _run([claude, "plugin", "marketplace", "add", market])
        done.append(f"added the distill marketplace ({market})")
    plugin = "distill-key" if key else "distill"
    installed = _run([claude, "plugin", "list"])
    # Claude Code caches a plugin per version, so a reinstall is what picks up new files;
    # the settings are saved again right after.
    for variant in ("distill", "distill-key"):
        if f"{variant}@distill" in installed:
            _run([claude, "plugin", "uninstall", f"{variant}@distill"])
    _run([claude, "plugin", "install", f"{plugin}@distill"])
    done.append(f"installed the {plugin} plugin")
    values = {"url": url.rstrip("/"), "send_sessions": "true" if send_sessions else "false",
              "trace_dirs": trace_dirs}
    if key:
        values["key"] = key
    _run([claude, "plugin", "configure", f"{plugin}@distill", "--values-stdin"],
         stdin=json.dumps(values))
    done.append("saved the factory URL" + (" and key" if key else "") + " in its settings")
    if not key:
        done.append("in Claude Code, run /mcp and sign in to distill when it asks")
    return done


def install_claude_desktop(url: str, key: str, distill_cmd: str) -> list[str]:
    """Add (or replace) the distill bridge in Claude Desktop's config, keeping a backup."""
    path = claude_desktop_config_path()
    cfg: dict[str, Any] = {}
    if path.exists():
        cfg = json.loads(path.read_text(encoding="utf-8") or "{}")
        shutil.copy2(path, path.with_suffix(".json.bak"))
    cfg.setdefault("mcpServers", {})["distill"] = {
        "command": distill_cmd, "args": ["mcp", "--url", url.rstrip("/")],
        "env": {"DISTILL_KEY": key}}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    return [f"added distill to {path} (backup: {path.name}.bak)",
            "restart Claude Desktop to load it"]
