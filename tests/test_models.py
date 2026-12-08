"""Model agnosticism: providers, roles and routes; structured-output fallback; API embeddings."""

from __future__ import annotations

import json
from typing import Any

import httpx
import numpy as np
import pytest

from distill.config import EmbeddingConfig, LLMConfig
from distill.errors import ConfigError
from distill.llm import LLMRouter
from distill.prompts import ProbeOut
from distill.wake.embed import ApiEmbedder

_OK = '{"question": "q", "answer": "a"}'


def _cfg() -> LLMConfig:
    return LLMConfig.model_validate({
        "base_url": "http://localhost:11434/v1",
        "providers": {
            "hosted": {"base_url": "https://llm.example/v1", "api_key_env": "HOSTED_KEY"},
            "gpu": {"base_url": "http://gpu:8000/v1", "structured": "json_object"},
        },
        "models": {"fast": "qwen3:4b", "strong": "big-model@hosted",
                   "chat": {"provider": "gpu", "model": "chat-model"}},
        "routes": {"judge": "strong", "answer": "chat"},
    })


def test_roles_routes_and_short_form() -> None:
    cfg = _cfg()
    assert cfg.models["strong"].provider == "hosted" and cfg.models["strong"].model == "big-model"
    assert cfg.models["fast"].provider == "default"
    r = LLMRouter(cfg)
    assert r.model_id("fast", "extract") == "qwen3:4b"
    assert r.model_id("fast", "judge") == "big-model@hosted"  # routed past the caller's role
    assert r.model_id("strong", "answer") == "chat-model@gpu"
    with pytest.raises(ConfigError, match="no provider"):
        LLMRouter(LLMConfig.model_validate({"models": {"fast": "m@nowhere"}})).endpoint("nowhere")
    with pytest.raises(ConfigError, match="not defined"):
        LLMConfig.model_validate({"models": {"strong": "m"},
                                  "routes": {"answer": "ghost"}}).role_for("strong", "answer")


def test_calls_go_to_each_roles_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOSTED_KEY", "sk-test")
    seen: list[tuple[str, str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen.append((request.url.host, body["model"], request.headers.get("authorization")))
        if request.url.path == "/api/chat":
            return httpx.Response(200, json={"message": {"content": _OK}, "done": True, "done_reason": "stop"})
        return httpx.Response(200, json={"choices": [{"message": {"content": _OK}}]})

    r = LLMRouter(_cfg(), None, transport=httpx.MockTransport(handler))
    r.json("fast", "s", "u", ProbeOut, purpose="extract", cache=False)
    r.json("fast", "s", "u", ProbeOut, purpose="judge", cache=False)
    r.text("strong", "s", "u", purpose="answer")
    assert seen == [("localhost", "qwen3:4b", None),
                    ("llm.example", "big-model", "Bearer sk-test"),
                    ("gpu", "chat-model", None)]


def test_structured_output_steps_down_when_rejected() -> None:
    formats: list[Any] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        fmt = body.get("response_format")
        formats.append(fmt["type"] if fmt else None)
        if fmt and fmt["type"] in ("json_schema", "json_object"):
            return httpx.Response(400, json={"error": f"response_format {fmt['type']} "
                                                      "is not supported"})
        return httpx.Response(200, json={"choices": [{"message": {
            "content": "Sure:\n```json\n" + _OK + "\n```"}}]})

    cfg = LLMConfig.model_validate({"base_url": "https://plain.example/v1",
                                    "models": {"fast": "m"}})
    r = LLMRouter(cfg, None, transport=httpx.MockTransport(handler))
    assert r.json("fast", "s", "u", ProbeOut, purpose="probe", cache=False).answer == "a"
    assert formats == ["json_schema", "json_object", None]
    r.json("fast", "s", "u2", ProbeOut, purpose="probe", cache=False)
    assert formats[-1] is None  # the provider's limit is remembered


def test_api_embedder(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EMB_KEY", "k")
    calls: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        calls.append(body)
        assert request.headers["authorization"] == "Bearer k"
        data = [{"index": i, "embedding": [float(len(t)), 1.0, 0.0]}
                for i, t in enumerate(body["input"])]
        return httpx.Response(200, json={"data": list(reversed(data))})

    cfg = EmbeddingConfig(provider="api", model="nomic-embed-text", api_key_env="EMB_KEY",
                          query_prefix="search_query: ", document_prefix="search_document: ",
                          batch_size=2)
    e = ApiEmbedder(cfg, transport=httpx.MockTransport(handler))
    m = e.embed(["a", "bb", "ccc"])
    assert m.shape == (3, 3) and np.allclose(np.linalg.norm(m, axis=1), 1.0)
    assert m[0, 0] < m[2, 0]  # order restored from the response's indices
    assert [len(c["input"]) for c in calls] == [2, 1]
    assert calls[0]["input"][0] == "search_document: a"
    e.embed_query("hi")
    assert calls[-1]["input"] == ["search_query: hi"]
    assert e.name == "api:nomic-embed-text|q=search_query: "


def test_there_is_no_default_model() -> None:
    import pytest

    from distill.config import LLMConfig
    from distill.errors import ConfigError

    empty = LLMConfig()
    assert empty.models == {}
    with pytest.raises(ConfigError, match="no model is set"):
        empty.role_for("strong", "answer")
    assert LLMConfig(models={"strong": "SET-YOUR-MODEL"}).models == {}, "fill-in line = unset"
    one = LLMConfig(models={"strong": "mistral-small"})
    assert one.ref if hasattr(one, "ref") else True
    assert one.models["fast"].model == one.models["strong"].model == "mistral-small"
    two = LLMConfig(models={"strong": "big@hosted", "fast": "small"},
                    providers={"hosted": {"base_url": "https://example/v1"}})
    assert (two.models["fast"].model, two.models["strong"].provider) == ("small", "hosted")


def test_a_runaway_generation_is_stopped_at_the_deadline() -> None:
    import httpx
    import pytest

    from distill.config import LLMConfig
    from distill.errors import LLMTruncated
    from distill.llm import LLMRouter

    def handler(req: httpx.Request) -> httpx.Response:
        # Streams forever-ish: chunks, never "done" (a model stuck generating).
        body = "\n".join('{"message": {"content": "x"}, "done": false}' for _ in range(50))
        return httpx.Response(200, content=body.encode())

    cfg = LLMConfig(base_url="http://localhost:11434/v1", api="ollama", deadline_s=0.0,
                    models={"strong": "m"})
    router = LLMRouter(cfg, transport=httpx.MockTransport(handler))
    with pytest.raises(LLMTruncated, match="still generating"):
        router.text("strong", "sys", "hi", purpose="answer")


def test_a_server_that_sends_nothing_is_given_up_on_at_the_deadline() -> None:
    """A stuck Ollama accepts the request and never answers. The deadline must still apply,
    not only the much longer timeout_s, and the error must not look like a too-long answer
    (that would split the batch and wait again)."""
    import socket
    import threading
    import time

    from distill.errors import LLMError, LLMTruncated

    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    port = server.getsockname()[1]
    done = threading.Event()

    def stay_silent() -> None:
        conn, _ = server.accept()
        conn.recv(65536)            # read the request, then say nothing
        done.wait(10)
        conn.close()

    threading.Thread(target=stay_silent, daemon=True).start()
    cfg = LLMConfig(base_url=f"http://127.0.0.1:{port}/v1", api="ollama", timeout_s=30.0,
                    deadline_s=0.5, models={"strong": "m"})
    t0 = time.perf_counter()
    try:
        with pytest.raises(LLMError, match="sent nothing") as err:
            LLMRouter(cfg).text("strong", "sys", "hi", purpose="answer")
    finally:
        done.set()
        server.close()
    assert not isinstance(err.value, LLMTruncated)
    assert time.perf_counter() - t0 < 10, "waited for timeout_s, not the deadline"
