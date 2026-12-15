"""Configuration: one ``distill.yaml`` per knowledge factory.

Relative paths in the file resolve against the directory the file lives in, so a factory
folder can be moved or checked out elsewhere and still work.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field, ValidationError, field_validator

from .errors import ConfigError
from .model import EVERYONE, Kind, Op

CONFIG_FILENAME = "distill.yaml"


class ProviderConfig(BaseModel):
    """One model server. distill speaks two protocols, which between them reach nearly every
    way of serving a model: the OpenAI chat-completions protocol (OpenAI, Azure, Gemini's and
    Mistral's compatible endpoints, Groq, Together, OpenRouter, vLLM, SGLang, LM Studio,
    llama.cpp, LiteLLM...) and Ollama's native API."""

    base_url: str = "http://localhost:11434/v1"
    api: Literal["auto", "openai", "ollama"] = "auto"
    """``openai``: chat completions, for any server. ``ollama``: Ollama's native ``/api/chat``,
    which -- unlike its OpenAI-compatible endpoint -- honours ``num_ctx`` per request and can
    switch reasoning off. ``auto`` picks ``ollama`` for a base_url on port 11434."""
    api_key_env: str | None = None
    """Name of an environment variable holding a bearer key, for hosted servers. Local
    servers need none. The key itself never goes in this file."""
    structured: Literal["json_schema", "json_object", "prompt"] = "json_schema"
    """How to ask for structured output: a JSON schema the server enforces (best), JSON mode,
    or the schema in the prompt only. distill steps down automatically when a server rejects
    the stronger form, and always validates (with one repair round) whatever comes back."""
    num_ctx: int = 8192
    """Context window requested from Ollama (native API only). Ollama's default of 4096
    truncates extraction batches; 8192 fits a 4B model on a 4 GB GPU."""
    think: bool = False
    """Let reasoning models think before answering (Ollama native API only). Off by default:
    the curator's calls are schema-constrained and thinking multiplies their latency."""
    timeout_s: float = 600.0
    deadline_s: float = 240.0
    """Longest one generation may run (Ollama, streamed). Past it the request is cut off --
    which also stops the server generating -- and treated like a too-long answer (an
    extraction batch is split and retried). Keeps one runaway reply from stalling the queue.
    It also caps silence: a server that sends nothing for this long is treated as stuck and
    the call fails, rather than waiting out ``timeout_s``."""
    extra_body: dict[str, Any] = Field(default_factory=dict)
    """Merged into every request body, for server-specific switches."""

    def api_key(self) -> str | None:
        return os.environ.get(self.api_key_env) if self.api_key_env else None

    def resolved_api(self) -> Literal["openai", "ollama"]:
        if self.api != "auto":
            return self.api
        return "ollama" if ":11434" in self.base_url else "openai"


DEFAULT_PROVIDER = "default"


class ModelRef(BaseModel):
    """A model on a provider. In YAML either ``{provider: hosted, model: gpt-4.1-mini}`` or the
    short form ``gpt-4.1-mini@hosted``; a bare name means the default provider."""

    provider: str = DEFAULT_PROVIDER
    model: str

    @property
    def id(self) -> str:
        return self.model if self.provider == DEFAULT_PROVIDER else f"{self.model}@{self.provider}"


def _ref(v: Any) -> Any:
    if isinstance(v, str):
        if "@" in v:
            model, _, provider = v.rpartition("@")
            return {"model": model, "provider": provider or DEFAULT_PROVIDER}
        return {"model": v}
    return v


PURPOSE_ROLES: dict[str, str] = {
    "extract": "fast", "probe": "fast", "judge": "fast",
    "consolidate": "strong", "brief": "strong", "answer": "strong", "assistant": "strong",
}
"""Which role each step of the pipeline uses unless ``llm.routes`` says otherwise."""


class LLMConfig(ProviderConfig):
    """The model layer. The top-level server fields describe the ``default`` provider;
    ``providers`` adds more. ``models`` names roles; ``routes`` sends a step of the pipeline
    to a role. Knowledge never depends on which model made it: every unit records its
    producer, the store is plain Markdown, and switching models changes only who does the
    next sleep."""

    providers: dict[str, ProviderConfig] = Field(default_factory=dict)
    models: dict[str, ModelRef] = Field(default_factory=dict)
    """Roles: which model does which work. distill has no default model -- set at least one
    (``strong``; then every step uses it), any model your server has. ``fast`` (many calls,
    short outputs) can be a lighter one; define any others and route steps to them."""
    routes: dict[str, str] = Field(default_factory=dict)
    """Step -> role, overriding PURPOSE_ROLES, e.g. ``{judge: strong, answer: chat}``."""
    temperature: float = 0.1
    max_tokens: int = 4096
    concurrency: int = 1

    @field_validator("models", mode="before")
    @classmethod
    def _models(cls, v: Any) -> Any:
        if not isinstance(v, dict):
            return v
        out = {k: _ref(x) for k, x in v.items()}
        # The fill-in line a new config is written with counts as "not set".
        out = {k: x for k, x in out.items()
               if (x.get("model") if isinstance(x, dict) else getattr(x, "model", x))
               != MODEL_PLACEHOLDER}
        # One model is enough: the other standard role uses it too.
        if "strong" in out:
            out.setdefault("fast", out["strong"])
        elif "fast" in out:
            out["strong"] = out["fast"]
        return out

    def provider(self, name: str) -> ProviderConfig:
        if name == DEFAULT_PROVIDER:
            return ProviderConfig.model_validate(
                {k: getattr(self, k) for k in ProviderConfig.model_fields})
        if name not in self.providers:
            raise ConfigError(f"llm: no provider named {name!r} (have: default"
                              + "".join(f", {p}" for p in self.providers) + ")")
        return self.providers[name]

    def role_for(self, role: str, purpose: str) -> str:
        if not self.models:
            raise ConfigError(NO_MODEL)
        chosen = self.routes.get(purpose, role)
        if chosen not in self.models:
            raise ConfigError(f"llm: role {chosen!r} (for {purpose}) is not defined in "
                              f"llm.models (have: {', '.join(self.models)})")
        return chosen


MODEL_PLACEHOLDER = "SET-YOUR-MODEL"
NO_MODEL = ("no model is set: put the model that should do the work under llm.models in "
            "distill.yaml (`strong: <model>`) -- any model your server has, e.g. one from "
            "`ollama list`. distill has no default model.")


class EmbeddingConfig(BaseModel):
    provider: Literal["auto", "fastembed", "hash", "api"] = "auto"
    """``fastembed``: a local ONNX model. ``api``: any OpenAI-compatible ``/embeddings``
    endpoint (OpenAI, Ollama, vLLM, LM Studio, Text Embeddings Inference, Gemini...).
    ``hash``: dependency-free lexical fallback. ``auto``: fastembed if installed, else hash."""
    model: str = "BAAI/bge-small-en-v1.5"
    base_url: str = "http://localhost:11434/v1"
    api_key_env: str | None = None
    query_prefix: str = ""
    """Some embedding models want an instruction on queries (e5: ``"query: "``, nomic:
    ``"search_query: "``)."""
    document_prefix: str = ""
    batch_size: int = 64

    def api_key(self) -> str | None:
        return os.environ.get(self.api_key_env) if self.api_key_env else None


class SourceConfig(BaseModel):
    name: str
    type: Literal["folder", "slack_export", "github", "notion", "confluence", "gdrive",
                  "agent_traces"] = "folder"
    path: Path | None = None
    acl: list[str] = Field(default_factory=lambda: [EVERYONE])
    include: list[str] = Field(default_factory=list)
    options: dict[str, Any] = Field(default_factory=dict)

    @field_validator("acl")
    @classmethod
    def _acl_not_empty(cls, v: list[str]) -> list[str]:
        if not v:
            raise ValueError("a source's acl must name at least one group (use 'everyone')")
        return v


class ChunkConfig(BaseModel):
    size_chars: int = 1200
    overlap_chars: int = 150
    min_chars: int = 40
    """Chunks shorter than this ("thanks!", "+1") are skipped by triage, not extracted."""


class ReviewConfig(BaseModel):
    auto_apply_ops: list[Op] = Field(default_factory=lambda: [Op.ADD, Op.MERGE])
    """Operations applied without a human. SUPERSEDE, CONTRADICT and ARCHIVE never are."""
    min_confidence: float = 0.6
    review_kinds: list[Kind] = Field(default_factory=list)
    """Kinds that always need a reviewer, whatever the operation (e.g. ``decision``)."""
    reviewer_group: str = "reviewers"
    traces_need_review: bool = True
    """Changes learned from agent transcripts wait for a person: a session is not an
    authoritative source until someone says so."""


class SleepConfig(BaseModel):
    batch_chars: int = 3500
    """Material per extraction call. Small local models extract more from smaller batches."""
    max_chunks_per_run: int = 400
    similar_k: int = 5
    similarity_floor: float = 0.45
    """Cosine similarity below which an existing unit is not shown to the consolidator. A
    candidate with nothing above the floor is added without an LLM call."""
    merge_similarity: float = 0.8
    """MERGE and UPDATE fold a candidate into an existing unit only above this similarity;
    below it the model's choice is overridden and the candidate is kept as its own unit."""
    brief_min_units: int = 2
    brief_min_questions: int = 2
    """A topic gets its brief rebuilt -- even when none of its units changed -- once this
    many questions answered from it arrived since its brief was written. Precompute where
    the questions actually are (sleep-time compute pays off when queries are predictable)."""
    max_briefs_per_run: int = 8
    brief_max_chars: int | None = None
    """Most unit text put into one brief prompt. A topic with more is briefed from its most
    used and newest units, and the brief says how many of the topic's units it covers.
    Unset: derived from the brief model's ``num_ctx``, leaving room for the instructions and
    the answer (about 7,700 characters at 4096, 20,000 at 8192)."""
    probe_sample: int = 10
    retention_drop_threshold: float = 0.15
    """If more than this share of previously passing probes fail after a sleep, the run is
    marked as a retention regression and auto-apply pauses until a reviewer clears it."""
    max_minutes: float | None = 120
    """Time for reading (extraction and consolidation) in one sleep. After it, no new batch is
    started: what is left stays in the buffer for the next sleep, and the sleep goes on to
    briefs, promotion and rehearsal -- so every sleep finishes, however slow the model. Unset:
    read until the buffer (or ``max_chunks_per_run``) is done."""
    max_probes_per_run: int = 30
    """Most rehearsal probes written in one sleep (one model call each): the units this sleep
    changed first, then active units that have none yet, so the backlog fills over time."""


class LifecycleConfig(BaseModel):
    """Knowledge has owners and goes stale. A unit is *due* for re-confirmation when nothing
    has corroborated it -- no new source restating it, no person verifying it -- for its kind's
    review interval."""

    review_every_days: dict[str, int | None] = Field(default_factory=lambda: {
        "default": 180, "procedure": 90, "data_access": 90, "decision": None, "brief": None,
    })
    """Per kind (or ``default``); ``null`` means never due -- a decision records what was
    decided, which does not go stale."""
    topic_owners: dict[str, str] = Field(default_factory=dict)
    """Topic -> the person or team answerable for it. Units without an explicit owner take
    their first topic's; failing that, the person who wrote most of their sources."""
    human_edits_need_review: bool = True
    """Knowledge written or edited by someone outside the reviewer group waits for a
    reviewer. Reviewers' own writes apply at once (and are committed under their name)."""


class ApiKeyConfig(BaseModel):
    name: str
    key_env: str
    groups: list[str] = Field(default_factory=lambda: [EVERYONE])


class ServeConfig(BaseModel):
    host: str = "127.0.0.1"
    port: int = 8780
    default_groups: list[str] = Field(default_factory=lambda: [EVERYONE])
    """Groups for an unauthenticated local caller (``--no-auth``) and for the MCP server."""
    api_keys: list[ApiKeyConfig] = Field(default_factory=list)
    allowed_hosts: list[str] = Field(default_factory=list)
    """Extra Host names agents may use to reach /mcp when the server listens on loopback
    behind a proxy (e.g. "distill.acme.internal"). The host of auto.public_url is added
    automatically. Protects local servers from DNS-rebinding."""


class ContextConfig(BaseModel):
    """The injected layer: what every agent session starts with (MCP server instructions,
    ``GET /api/context``, the Claude Code plugin's session-start hook)."""

    max_chars: int = 3000
    """Kept small on purpose: it is paid for in every session, and a wrong line in it is
    carried into every session too."""
    promote: int = 8
    """How many of the most-used units are promoted into it, chosen at each sleep."""
    window_days: int = 30
    """How far back use counts when deciding what is in demand."""
    gaps: int = 5
    """How many open questions nothing answers are listed (so agents do not guess)."""


class TracesConfig(BaseModel):
    """Transcripts agents send to ``POST /api/traces`` (e.g. the Claude Code plugin)."""

    accept: bool = True
    max_chars: int = 60_000


class SignInProvider(BaseModel):
    """An identity provider people sign in with. distill is the OAuth server agents' platforms
    (Claude Code, claude.ai, Codex ...) talk to; it sends the person to this provider to prove
    who they are. Register the redirect URI ``<public_url>/auth/callback`` with the provider."""

    type: Literal["google", "microsoft", "github", "oidc", "local"]
    name: str | None = None
    """Label on the sign-in page (default: the type)."""
    client_id: str = ""
    client_secret_env: str | None = None
    """Name of the environment variable holding the client secret (never the secret)."""
    tenant: str = "organizations"
    """Microsoft only: your tenant id, or organizations / common / consumers."""
    issuer: str | None = None
    """Generic OIDC only: the issuer URL (its /.well-known/openid-configuration is read)."""

    @property
    def label(self) -> str:
        return self.name or {"google": "Google", "microsoft": "Microsoft", "github": "GitHub",
                             "local": "this computer"}.get(self.type, self.type)


class GroupRule(BaseModel):
    """Who gets which groups: matched by email or by verified company domain."""

    emails: list[str] = Field(default_factory=list)
    domains: list[str] = Field(default_factory=list)
    groups: list[str]


class AuthConfig(BaseModel):
    """Sign-in instead of keys. With ``sign_in`` set, people connect Claude Code, claude.ai,
    Codex or any MCP client by signing in; the platform keeps and refreshes the token.

    Organizations allow their company domain and map people to groups with ``groups``;
    an individual lists themselves in ``owners``. Nobody is let in by default."""

    sign_in: list[SignInProvider] = Field(default_factory=list)
    allow_domains: list[str] = Field(default_factory=list)
    """Anyone with a verified account in these domains may sign in (Google Workspace and
    Microsoft accounts must belong to the organization itself, not just use its address)."""
    allow_emails: list[str] = Field(default_factory=list)
    owners: list[str] = Field(default_factory=list)
    """People who run this factory: they may sign in and get reviewer and admin rights."""
    microsoft_tenants: list[str] = Field(default_factory=list)
    """Microsoft: only accept accounts from these tenant ids (recommended with 'common')."""
    groups: list[GroupRule] = Field(default_factory=list)
    default_groups: list[str] = Field(default_factory=lambda: [EVERYONE])
    """Groups every signed-in person gets."""
    access_token_minutes: int = Field(default=60, gt=0)
    refresh_token_days: int = Field(default=30, gt=0)
    web_session_hours: int = Field(default=12, gt=0)
    keys: bool = True
    """Keep accepting API keys alongside sign-in (for scripts and headless agents)."""

    @property
    def enabled(self) -> bool:
        return bool(self.sign_in)


class AutoConfig(BaseModel):
    """The factory running itself: ``distill serve`` ingests and sleeps on its own, so nobody
    runs commands. People only decide what the review gate holds for them."""

    enabled: bool = True
    ingest_every_minutes: float = Field(default=10.0, gt=0)
    """How often to pull every source. Cheap: no model calls, unchanged documents skipped."""
    sleep_at: str | None = "02:00"
    """Local time (HH:MM) of the nightly sleep; null for none (then only the triggers below)."""
    sleep_when_buffer: int | None = 150
    """Sleep early once this many chunks wait in the buffer."""
    sleep_when_flags: int | None = 3
    """Sleep early once this many flags with a suggested fix are open, so agents' corrections
    reach the knowledge the same day."""
    min_minutes_between_sleeps: float = 60
    """Floor between sleeps (and between retries after a failed one)."""
    retry_failed_after_minutes: float = 30
    """After a sleep fails (the model server is down or stuck), wait at least this long before
    the next one, even when ``min_minutes_between_sleeps`` is shorter."""
    notify_webhook_env: str | None = None
    """Name of an env var holding a webhook URL (Slack, Mattermost, Discord /slack, ...).
    distill posts there when something waits for a person or the factory has a problem."""
    public_url: str | None = None
    """Where people reach the web app, for links in notifications."""

    @field_validator("sleep_at")
    @classmethod
    def _hhmm(cls, v: str | None) -> str | None:
        if v is None:
            return v
        try:
            h, m = (int(x) for x in v.split(":"))
        except ValueError:
            raise ValueError(f"sleep_at must be HH:MM, got {v!r}") from None
        if not (0 <= h < 24 and 0 <= m < 60):
            raise ValueError(f"sleep_at must be HH:MM, got {v!r}")
        return f"{h:02d}:{m:02d}"


DEFAULT_BROAD_TOPICS = ["data", "system", "process", "technical", "technology", "tech",
                        "platform", "business"]


class TopicsConfig(BaseModel):
    """How the curator names topics. Kind names (fact, procedure, glossary, data-access,
    decision) and placeholders (general, misc, other ...) are never topics; a plural or
    singular variant is mapped onto the spelling already in use; a broad topic gives way to a
    specific one. ``distill topics tidy`` applies these rules to existing units."""

    aliases: dict[str, str] = Field(default_factory=dict)
    """Rename topics, e.g. ``{law: legal, purchasing: procurement}``."""
    ignore: list[str] = Field(default_factory=list)
    """More topics never to use."""
    broad: list[str] = Field(default_factory=lambda: list(DEFAULT_BROAD_TOPICS))
    """Topics too broad to tell subjects apart. A unit keeps one only when it has no more
    specific topic and none can be found in its source's path; then the broad topic is
    better than none. Set ``[]`` where, say, ``data`` is a real team's subject."""


class DistillConfig(BaseModel):
    root: Path = Field(default=Path("."), exclude=True)
    org: str = "My organization"
    data_dir: Path = Path("distill-data")
    golden_path: Path = Path("golden.yaml")
    llm: LLMConfig = Field(default_factory=LLMConfig)
    embedding: EmbeddingConfig = Field(default_factory=EmbeddingConfig)
    sources: list[SourceConfig] = Field(default_factory=list)
    chunk: ChunkConfig = Field(default_factory=ChunkConfig)
    review: ReviewConfig = Field(default_factory=ReviewConfig)
    sleep: SleepConfig = Field(default_factory=SleepConfig)
    topics: TopicsConfig = Field(default_factory=TopicsConfig)
    lifecycle: LifecycleConfig = Field(default_factory=LifecycleConfig)
    serve: ServeConfig = Field(default_factory=ServeConfig)
    auto: AutoConfig = Field(default_factory=AutoConfig)
    context: ContextConfig = Field(default_factory=ContextConfig)
    traces: TracesConfig = Field(default_factory=TracesConfig)
    auth: AuthConfig = Field(default_factory=AuthConfig)

    def resolve(self, p: Path) -> Path:
        return p if p.is_absolute() else (self.root / p).resolve()

    @property
    def data_path(self) -> Path:
        return self.resolve(self.data_dir)

    @property
    def db_path(self) -> Path:
        return self.data_path / "index.db"

    @property
    def knowledge_path(self) -> Path:
        return self.data_path / "knowledge"

    def source(self, name: str) -> SourceConfig:
        for s in self.sources:
            if s.name == name:
                return s
        raise ConfigError(f"no source named {name!r} in {CONFIG_FILENAME}")


def find_config(start: Path | None = None) -> Path:
    here = (start or Path.cwd()).resolve()
    for d in (here, *here.parents):
        candidate = d / CONFIG_FILENAME
        if candidate.is_file():
            return candidate
    raise ConfigError(
        f"no {CONFIG_FILENAME} found in {here} or any parent. Run `distill init` first."
    )


def load_config(path: Path | None = None) -> DistillConfig:
    cfg_path = path if path is not None else find_config()
    if cfg_path.is_dir():
        cfg_path = cfg_path / CONFIG_FILENAME
    try:
        raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
    except FileNotFoundError as e:
        raise ConfigError(f"{cfg_path} does not exist") from e
    except yaml.YAMLError as e:
        raise ConfigError(f"{cfg_path} is not valid YAML: {e}") from e
    try:
        cfg = DistillConfig.model_validate(raw)
    except ValidationError as e:
        raise ConfigError(f"{cfg_path} is invalid:\n{e}") from e
    cfg.root = cfg_path.parent.resolve()
    for s in cfg.sources:
        if s.path is not None:
            s.path = cfg.resolve(s.path)
    names = [s.name for s in cfg.sources]
    if len(names) != len(set(names)):
        raise ConfigError(f"{cfg_path}: source names must be unique")
    return cfg


def models_block(model: str | None) -> str:
    """The llm.models lines of a new config: the chosen model, or a line to fill in."""
    if model:
        return f"  models:\n    strong: {model}\n"
    return ("  models:\n    strong: SET-YOUR-MODEL   # required, e.g. a name from "
            "`ollama list`\n")


DEFAULT_CONFIG_YAML = """\
# distill knowledge factory configuration.
org: {org}

# Where the index, the knowledge repository and caches live. Holds everything distill has
# learned about your organization -- back it up and protect it.
data_dir: distill-data

llm:
  # The default model server: any OpenAI-compatible endpoint, or Ollama (shown), where
  # distill uses the native API so the context window below applies per request.
  base_url: http://localhost:11434/v1
  num_ctx: 8192
  # api_key_env: MY_LLM_KEY   # only for hosted servers; names an env var, never the key
  #
  # More servers, by name. Mix freely: a local model for bulk extraction, a hosted one for
  # judgment calls, another for answering people.
  # providers:
  #   hosted: {base_url: "https://api.openai.com/v1", api_key_env: OPENAI_API_KEY}
  #   gpu-box: {base_url: "http://gpu-box:8000/v1"}     # vLLM, LM Studio, llama.cpp ...
  # Which model does the work -- any model your server has; distill has no default.
  # One is enough; add `fast:` for a lighter model on the bulk steps (extraction, probes).
{models}  # routes: {judge: strong}   # send any step (extract, consolidate, brief, probe, judge,
  #                           # answer) to any role defined above

embedding:
  provider: auto   # fastembed if installed, else a hashing embedder

sources:
  - name: docs
    type: folder
    path: docs
    acl: [everyone]
  # - name: leadership
  #   type: folder
  #   path: private/leadership
  #   acl: [leadership]

review:
  auto_apply_ops: [ADD, MERGE]
  min_confidence: 0.6
  reviewer_group: reviewers

serve:
  port: 8780
  default_groups: [everyone]
  # One key per agent (and per person using the API); the key's groups are what it reads.
  # api_keys:
  #   - {name: coding-agent, key_env: KEY_CODING, groups: [everyone]}
  #   - {name: exec-assistant, key_env: KEY_EXEC, groups: [everyone, leadership]}

# Sign-in instead of keys: people connect Claude Code, claude.ai, Codex ... with their account.
# auth:
#   sign_in:
#     - {type: google, client_id: "...", client_secret_env: GOOGLE_SECRET}
#   allow_domains: [example.com]          # an organization: its company accounts
#   owners: [you@example.com]             # you run it: reviewer + admin
#   groups:
#     - {emails: [reviewer@example.com], groups: [reviewers]}

# The factory runs itself while `distill serve` is up: nobody needs to run ingest or sleep.
auto:
  ingest_every_minutes: 10
  sleep_at: "02:00"           # nightly, local time
  sleep_when_buffer: 150      # ...or sooner, once this much new material waits
  sleep_when_flags: 3         # ...or once agents have filed this many corrections
  # notify_webhook_env: DISTILL_WEBHOOK   # tell people when something needs a decision
"""
