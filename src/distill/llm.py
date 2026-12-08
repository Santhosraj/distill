"""The model layer: any model, on any server, per step of the pipeline.

distill does not depend on a model family or a vendor. Every call names a *role* and a
*purpose* (the pipeline step: extract, consolidate, brief, probe, judge, answer). Config maps
purposes to roles (``llm.routes``) and roles to a model on a named provider (``llm.models``,
``llm.providers``), so a local 4B model can extract while a hosted model judges and a third
answers people -- or one model does everything.

Two wire protocols cover nearly every way of serving a model: OpenAI chat completions and
Ollama's native API. Structured output degrades gracefully: a server-enforced JSON schema where
supported, else JSON mode, else the schema in the prompt -- stepping down automatically when a
server rejects the stronger form -- and the result is always validated, with one repair round.

Every call reports the model that served it (``model_id``), so each unit can record what
produced it. Sleep-time calls are cached by (model, prompts, schema): re-running a sleep after
a crash does not pay for extraction twice. Answers are not cached.
"""

from __future__ import annotations

import json
import re
import time
from typing import Any, Protocol, TypeVar

import httpx
import structlog
from pydantic import BaseModel, ValidationError

from .config import LLMConfig, ModelRef, ProviderConfig
from .errors import LLMError, LLMTruncated
from .model import sha256
from .store.index import Index

log = structlog.get_logger(__name__)

Role = str
"""A role named in ``llm.models``: ``fast``, ``strong``, or any the config defines."""
T = TypeVar("T", bound=BaseModel)

_THINK = re.compile(r"<think>.*?</think>", re.S)
_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.M)
_STRUCTURED_LEVELS = ["json_schema", "json_object", "prompt"]


class TextResult(BaseModel):
    text: str
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    latency_ms: int = 0


class LLM(Protocol):
    def json(
        self, role: Role, system: str, user: str, schema: type[T], *, purpose: str,
        cache: bool = True, max_tokens: int | None = None,
    ) -> T: ...

    def text(
        self, role: Role, system: str, user: str, *, purpose: str, cache: bool = False
    ) -> TextResult: ...

    def model_id(self, role: Role, purpose: str) -> str:
        """The model that serves ``role`` for ``purpose`` (``name`` or ``name@provider``)."""
        ...


def is_outage(e: LLMError) -> bool:
    """The model server is unreachable -- worth failing the run for (it is retried later), as
    opposed to one request the model answered badly, which only that item should pay for."""
    return isinstance(e.__cause__, httpx.TransportError) or "cannot reach" in str(e)


def clean_output(content: str) -> str:
    """Strip reasoning and code fences that models emit around their answer.

    Reasoning models do not agree on how they show their work: some wrap it in
    ``<think>...</think>``; thinking-only models asked not to think often emit the reasoning
    anyway, with only the closing tag. Everything up to the last ``</think>`` is reasoning."""
    content = _THINK.sub("", content)
    if "</think>" in content:
        content = content.rsplit("</think>", 1)[1]
    content = _FENCE.sub("", content.strip()).strip()
    return content


def extract_json(content: str) -> str:
    content = clean_output(content)
    if content.startswith(("{", "[")):
        return content
    start = content.find("{")
    end = content.rfind("}")
    if start != -1 and end > start:
        return content[start : end + 1]
    return content


class Endpoint:
    """One provider: an HTTP client, its protocol, and how it takes structured output."""

    def __init__(self, name: str, cfg: ProviderConfig, defaults: LLMConfig,
                 transport: httpx.BaseTransport | None = None) -> None:
        self.name = name
        self.cfg = cfg
        self.defaults = defaults
        self.api = cfg.resolved_api()
        self.structured = cfg.structured
        headers = {"Content-Type": "application/json"}
        key = cfg.api_key()
        if key:
            headers["Authorization"] = f"Bearer {key}"
        base = cfg.base_url.rstrip("/")
        if self.api == "ollama":
            base = base.removesuffix("/v1")
        self.client = httpx.Client(base_url=base, headers=headers, timeout=cfg.timeout_s,
                                   transport=transport)

    def request(self, model: str, messages: list[dict[str, str]],
                schema: dict[str, Any] | None, max_tokens: int | None
                ) -> tuple[str, dict[str, Any]]:
        limit = max_tokens or self.defaults.max_tokens
        mode = self.structured if schema is not None else None
        if self.api == "ollama":
            body: dict[str, Any] = {
                "model": model, "messages": messages, "stream": False, "think": self.cfg.think,
                "options": {"temperature": self.defaults.temperature, "num_predict": limit,
                            "num_ctx": self.cfg.num_ctx},
                **self.cfg.extra_body,
            }
            if mode == "json_schema":
                body["format"] = schema
            elif mode == "json_object":
                body["format"] = "json"
            return "/api/chat", body
        body = {"model": model, "messages": messages, "temperature": self.defaults.temperature,
                "max_tokens": limit, **self.cfg.extra_body}
        if mode == "json_schema":
            body["response_format"] = {"type": "json_schema",
                                       "json_schema": {"name": "output", "schema": schema}}
        elif mode == "json_object":
            body["response_format"] = {"type": "json_object"}
        return "/chat/completions", body

    def parse(self, data: Any) -> tuple[str, str | None, dict[str, Any]]:
        """(content, finish reason, OpenAI-style usage) from either protocol's response."""
        if self.api == "ollama":
            finish = "length" if data.get("done_reason") == "length" else "stop"
            return data["message"]["content"] or "", finish, {
                "prompt_tokens": data.get("prompt_eval_count"),
                "completion_tokens": data.get("eval_count")}
        choice = data["choices"][0]
        return (choice["message"]["content"] or "", choice.get("finish_reason"),
                data.get("usage") or {})

    def step_down(self) -> bool:
        """Fall back to a weaker structured-output form after the server rejected one."""
        i = _STRUCTURED_LEVELS.index(self.structured)
        if i + 1 >= len(_STRUCTURED_LEVELS):
            return False
        self.structured = _STRUCTURED_LEVELS[i + 1]  # type: ignore[assignment]
        log.warning("provider rejected structured output; stepping down",
                    provider=self.name, now=self.structured)
        return True


class LLMRouter:
    def __init__(self, cfg: LLMConfig, index: Index | None = None,
                 transport: httpx.BaseTransport | None = None) -> None:
        self.cfg = cfg
        self.index = index
        self.transport = transport
        self._endpoints: dict[str, Endpoint] = {}

    # -- routing ---------------------------------------------------------------------------

    def ref(self, role: Role, purpose: str) -> ModelRef:
        return self.cfg.models[self.cfg.role_for(role, purpose)]

    def model_id(self, role: Role, purpose: str) -> str:
        return self.ref(role, purpose).id

    def endpoint(self, provider: str) -> Endpoint:
        if provider not in self._endpoints:
            self._endpoints[provider] = Endpoint(provider, self.cfg.provider(provider), self.cfg,
                                                 self.transport)
        return self._endpoints[provider]

    # -- transport ---------------------------------------------------------------------------

    def _chat(
        self, ep: Endpoint, model: str, messages: list[dict[str, str]],
        schema: dict[str, Any] | None, max_tokens: int | None = None,
    ) -> tuple[str, dict[str, Any], int]:
        while True:
            path, body = ep.request(model, messages, schema, max_tokens)
            t0 = time.perf_counter()
            if ep.api == "ollama":
                streamed = self._ollama_stream(ep, model, path, body, schema, t0)
                if streamed is None:      # the server rejected the format: stepped down
                    continue
                return streamed
            try:
                r = ep.client.post(path, json=body)
            except httpx.ConnectError as e:
                raise LLMError(f"cannot reach provider {ep.name!r} at {ep.cfg.base_url}. "
                               "Is it running?") from e
            except httpx.TimeoutException as e:
                raise LLMError(f"provider {ep.name!r} timed out after {ep.cfg.timeout_s}s") from e
            latency = int((time.perf_counter() - t0) * 1000)
            if (r.status_code in (400, 422) and schema is not None
                    and re.search(r"format|schema|json", r.text, re.I) and ep.step_down()):
                continue
            break
        if r.status_code == 404 and "model" in r.text.lower():
            raise LLMError(f"model {model!r} is not available on provider {ep.name!r}.")
        if r.status_code >= 400:
            raise LLMError(f"provider {ep.name!r} error {r.status_code}: {r.text[:500]}")
        data = r.json()
        try:
            content, finish, usage = ep.parse(data)
        except (KeyError, IndexError, TypeError) as e:
            raise LLMError(f"unexpected response shape from {ep.name!r}: {str(data)[:300]}") from e
        if finish == "length":
            self._log(model, "truncated", usage, latency, cached=False)
            hint = "raise the server's context window or llm.max_tokens"
            raise LLMTruncated(
                f"output cut off after {usage.get('completion_tokens', '?')} tokens (prompt "
                f"{usage.get('prompt_tokens', '?')}). The model's context window or "
                f"max_tokens is too small for this request: {hint}."
            )
        return content, usage, latency

    def _ollama_stream(
        self, ep: Endpoint, model: str, path: str, body: dict[str, Any],
        schema: dict[str, Any] | None, t0: float,
    ) -> tuple[str, dict[str, Any], int] | None:
        """Stream a chat from Ollama, giving up (and so making Ollama stop) at the deadline.
        Returns None when the server rejected the structured format and we stepped down."""
        parts: list[str] = []
        final: dict[str, Any] = {}
        deadline = t0 + ep.cfg.deadline_s
        # The deadline is checked as chunks arrive, so a server that sends nothing at all (a
        # stuck runner) would only be stopped by timeout_s. Silence longer than the deadline
        # already puts the call past it, so cap the wait for each read there too.
        silence = min(ep.cfg.timeout_s, ep.cfg.deadline_s) if ep.cfg.deadline_s > 0 \
            else ep.cfg.timeout_s
        timeout = httpx.Timeout(ep.cfg.timeout_s, read=silence)
        try:
            with ep.client.stream("POST", path, json={**body, "stream": True},
                                  timeout=timeout) as r:
                if r.status_code >= 400:
                    text = r.read().decode("utf-8", "replace")
                    if (r.status_code in (400, 422) and schema is not None
                            and re.search(r"format|schema|json", text, re.I) and ep.step_down()):
                        return None
                    if r.status_code == 404 and "model" in text.lower():
                        raise LLMError(f"model {model!r} is not available on provider "
                                       f"{ep.name!r}. For Ollama: `ollama pull {model}`.")
                    raise LLMError(f"provider {ep.name!r} error {r.status_code}: {text[:500]}")
                for line in r.iter_lines():
                    if not line.strip():
                        continue
                    chunk = json.loads(line)
                    if chunk.get("error"):
                        raise LLMError(f"provider {ep.name!r} error: {chunk['error']}")
                    parts.append((chunk.get("message") or {}).get("content") or "")
                    if chunk.get("done"):
                        final = chunk
                        break
                    if time.perf_counter() > deadline:
                        break     # leaving the block closes the stream; Ollama stops too
        except httpx.ConnectError as e:
            raise LLMError(f"cannot reach provider {ep.name!r} at {ep.cfg.base_url}. Is it "
                           f"running? For Ollama: `ollama serve`, then `ollama pull {model}`."
                           ) from e
        except httpx.ReadTimeout as e:
            # Not LLMTruncated: splitting the batch and retrying would only wait again.
            raise LLMError(
                f"provider {ep.name!r} sent nothing for {silence:.0f}s (llm.deadline_s); the "
                f"model server may be stuck. For Ollama: restart it, then check that "
                f"`ollama ps` shows {model!r} loaded.") from e
        except httpx.TimeoutException as e:
            raise LLMError(f"provider {ep.name!r} timed out after {ep.cfg.timeout_s}s") from e
        latency = int((time.perf_counter() - t0) * 1000)
        usage = {"prompt_tokens": final.get("prompt_eval_count"),
                 "completion_tokens": final.get("eval_count")}
        if not final:
            self._log(model, "truncated", usage, latency, cached=False)
            raise LLMTruncated(
                f"the model was still generating after {ep.cfg.deadline_s:.0f}s and was "
                "stopped (llm.deadline_s); a smaller request, a faster model, or a model that "
                "fits in GPU memory helps.")
        if final.get("done_reason") == "length":
            self._log(model, "truncated", usage, latency, cached=False)
            raise LLMTruncated(
                f"output cut off after {usage.get('completion_tokens', '?')} tokens (prompt "
                f"{usage.get('prompt_tokens', '?')}). The model's context window or max_tokens "
                f"is too small for this request: raise num_ctx (now {ep.cfg.num_ctx}).")
        return "".join(parts), usage, latency

    def _log(self, model: str, purpose: str, usage: dict[str, Any], latency: int,
             cached: bool) -> None:
        if self.index is not None:
            self.index.log_usage(model, purpose, usage.get("prompt_tokens"),
                                 usage.get("completion_tokens"), latency, cached)

    # -- calls -------------------------------------------------------------------------------

    def json(
        self, role: Role, system: str, user: str, schema: type[T], *, purpose: str,
        cache: bool = True, max_tokens: int | None = None,
    ) -> T:
        ref = self.ref(role, purpose)
        schema_dict = schema.model_json_schema()
        schema_json = json.dumps(schema_dict, sort_keys=True)
        key = sha256(f"json\0{ref.id}\0{system}\0{user}\0{schema_json}")
        if cache and self.index is not None:
            hit = self.index.cache_get(key)
            if hit is not None:
                try:
                    out = schema.model_validate_json(hit)
                    self._log(ref.id, purpose, {}, 0, cached=True)
                    return out
                except ValidationError:
                    pass
        ep = self.endpoint(ref.provider)
        messages = [
            {"role": "system", "content": system + "\n\nRespond with a single JSON object "
             "that matches this JSON schema, and nothing else:\n" + schema_json},
            {"role": "user", "content": user},
        ]
        last_error = ""
        for attempt in range(2):
            content, usage, latency = self._chat(ep, ref.model, messages, schema_dict, max_tokens)
            self._log(ref.id, purpose, usage, latency, cached=False)
            try:
                out = schema.model_validate_json(extract_json(content))
            except ValidationError as e:
                last_error = str(e)[:1500]
                log.warning("structured output failed validation", purpose=purpose,
                            model=ref.id, attempt=attempt, error=last_error[:200])
                messages = [*messages, {"role": "assistant", "content": content},
                            {"role": "user", "content": "That did not validate:\n"
                             f"{last_error}\nReturn only the corrected JSON object."}]
                continue
            if cache and self.index is not None:
                self.index.cache_put(key, ref.id, out.model_dump_json())
            return out
        raise LLMError(f"{purpose}: {ref.id} did not return valid JSON: {last_error[:300]}")

    def text(
        self, role: Role, system: str, user: str, *, purpose: str, cache: bool = False
    ) -> TextResult:
        ref = self.ref(role, purpose)
        key = sha256(f"text\0{ref.id}\0{system}\0{user}")
        if cache and self.index is not None:
            hit = self.index.cache_get(key)
            if hit is not None:
                self._log(ref.id, purpose, {}, 0, cached=True)
                return TextResult(text=hit)
        content, usage, latency = self._chat(
            self.endpoint(ref.provider), ref.model,
            [{"role": "system", "content": system}, {"role": "user", "content": user}], None,
        )
        self._log(ref.id, purpose, usage, latency, cached=False)
        text = clean_output(content)
        if cache and self.index is not None:
            self.index.cache_put(key, ref.id, text)
        return TextResult(text=text, prompt_tokens=usage.get("prompt_tokens"),
                          completion_tokens=usage.get("completion_tokens"), latency_ms=latency)

    def ping(self, provider: str = "default") -> list[str]:
        """The model names a provider reports, or raise LLMError."""
        ep = self.endpoint(provider)
        try:
            r = ep.client.get("/api/tags" if ep.api == "ollama" else "/models")
        except httpx.HTTPError as e:
            raise LLMError(f"cannot reach provider {provider!r} at {ep.cfg.base_url}: {e}") from e
        if r.status_code >= 400:
            raise LLMError(f"provider {provider!r} error {r.status_code}: {r.text[:200]}")
        if ep.api == "ollama":
            return [m.get("name", "") for m in r.json().get("models", [])]
        return [m.get("id", "") for m in r.json().get("data", [])]


OpenAICompatLLM = LLMRouter
"""Former name, kept for existing callers."""
