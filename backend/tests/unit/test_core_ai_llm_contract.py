"""LLM port contract (C-TST-4, FR-AGT-01, AC-AGT-01) against `FakeLLM` and the real adapter on
local Ollama (`qwen2.5:7b-instruct`, integration only). Adapter request shape and error mapping
are checked over an httpx mock transport (external port only)."""

import json
from collections.abc import Callable

import httpx
import pytest
from pydantic import BaseModel

from app.core.ai.llm import (
    LLM,
    SAFE_LLM_ERROR,
    ChatMessage,
    LLMBadOutput,
    LLMUnavailable,
    OllamaLLM,
    OpenAICompatLLM,
)
from app.core.config import load_settings
from tests.unit.ai_fakes import FakeLLM
from tests.unit.auth_fakes import sync
from tests.unit.settings_fakes import make_settings


class Capital(BaseModel):
    country: str
    capital: str


PROMPT = [ChatMessage("user", "What is the capital of France? Answer in one word.")]
JSON_PROMPT = [ChatMessage("user", "Give the country France and its capital city.")]


def _fake() -> LLM:
    return FakeLLM(
        replies=["Paris", "Paris"], json_replies=['{"country":"France","capital":"Paris"}']
    )


def _real() -> LLM:
    settings = load_settings()
    if settings.llm_provider != "local":
        pytest.skip("contract runs on the local provider")
    return OllamaLLM(settings.model_copy(update={"llm_timeout_s": 120.0}))


@pytest.fixture(
    params=[
        pytest.param(_fake, id="fake"),
        pytest.param(_real, id="real", marks=pytest.mark.integration),
    ]
)
def llm(request: pytest.FixtureRequest) -> LLM:
    result: LLM = request.param()
    return result


@sync
async def test_ac_agt_01_complete(llm: LLM) -> None:
    assert "paris" in (await llm.complete(PROMPT, max_tokens=16)).lower()


@sync
async def test_ac_agt_01_stream_yields_pieces(llm: LLM) -> None:
    pieces = [p async for p in llm.stream(PROMPT, max_tokens=16)]
    assert pieces and "paris" in "".join(pieces).lower()


@sync
async def test_ac_agt_01_complete_json_validates(llm: LLM) -> None:
    out = await llm.complete_json(JSON_PROMPT, Capital, max_tokens=64)
    assert isinstance(out, Capital) and out.capital.lower() == "paris"


# --- adapter mapping over a mock transport -------------------------------------------------


def _adapter(handler: Callable[[httpx.Request], httpx.Response], **kw: object) -> OpenAICompatLLM:
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return OpenAICompatLLM(make_settings(**kw), http_client=client)


def _ollama(handler: Callable[[httpx.Request], httpx.Response], **kw: object) -> OllamaLLM:
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return OllamaLLM(make_settings(**kw), http_client=client)


def _native(content: str, **extra: object) -> httpx.Response:
    return httpx.Response(
        200, json={"message": {"role": "assistant", "content": content}, "done": True, **extra}
    )


def _reply(content: object) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "id": "x",
            "object": "chat.completion",
            "created": 0,
            "model": "m",
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "stop",
                    "message": {"role": "assistant", "content": content},
                }
            ],
        },
    )


@sync
async def test_fr_agt_01_local_request_shape() -> None:
    seen: dict[str, object] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["url"] = str(req.url)
        seen.update(json.loads(req.content))
        return _native('{"country":"France","capital":"Paris"}')

    out = await _ollama(handler).complete_json(JSON_PROMPT, Capital, max_tokens=64)
    assert out.capital == "Paris"
    assert seen["url"] == "http://localhost:11434/api/chat"
    assert seen["model"] == "qwen2.5:7b-instruct" and seen["stream"] is False
    assert seen["format"] == Capital.model_json_schema()
    assert seen["options"] == {"temperature": 0, "num_predict": 64}
    msgs = seen["messages"]
    assert isinstance(msgs, list) and msgs[0]["role"] == "system" and "JSON" in msgs[0]["content"]


@sync
async def test_d_0108_legacy_v1_base_url_maps_to_native() -> None:
    seen: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(str(req.url))
        return _native("Paris")

    await _ollama(handler, llm_base_url="http://ollama:11434/v1/").complete(PROMPT)
    assert seen == ["http://ollama:11434/api/chat"]


@sync
async def test_d_0108_native_stream_ndjson() -> None:
    lines = [
        {"message": {"content": "Par"}, "done": False},
        {"message": {"content": "is"}, "done": False},
        {"message": {"content": ""}, "done": True, "eval_count": 2},
    ]
    body = "\n".join(json.dumps(x) for x in lines) + "\n"
    llm = _ollama(lambda _r: httpx.Response(200, content=body.encode()))
    assert [p async for p in llm.stream(PROMPT)] == ["Par", "is"]


@sync
async def test_fr_agt_01_openai_provider_uses_openai_model() -> None:
    seen: dict[str, object] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["url"] = str(req.url)
        seen.update(json.loads(req.content))
        return _reply("hi")

    llm = _adapter(handler, llm_provider="openai", openai_api_key="sk-test")
    await llm.complete(PROMPT)
    assert seen["model"] == "gpt-4o-mini" and "api.openai.com" in str(seen["url"])


@sync
async def test_fr_agt_01_errors_are_safe() -> None:
    def boom(_r: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"error": {"message": "secret prompt"}})

    for llm in (_ollama(boom), _adapter(boom, llm_provider="openai", openai_api_key="sk-test")):
        with pytest.raises(LLMUnavailable, match=SAFE_LLM_ERROR):
            await llm.complete(PROMPT)
        with pytest.raises(LLMUnavailable, match=SAFE_LLM_ERROR):
            [p async for p in llm.stream(PROMPT)]
    stream_err = _ollama(lambda _r: httpx.Response(200, content=b'{"error":"secret prompt"}\n'))
    with pytest.raises(LLMUnavailable, match=SAFE_LLM_ERROR):
        [p async for p in stream_err.stream(PROMPT)]


@sync
async def test_fr_agt_01_schema_mismatch_is_bad_output() -> None:
    with pytest.raises(LLMBadOutput):
        await _ollama(lambda _r: _native('{"country":"France"}')).complete_json(
            JSON_PROMPT, Capital
        )


def test_fr_agt_01_openai_needs_key() -> None:
    with pytest.raises(ValueError, match="OPENAI_API_KEY"):
        make_settings(llm_provider="openai")


@sync
async def test_d0147_ollama_sends_num_ctx_only_when_set() -> None:
    bodies: list[dict[str, object]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(req.content))
        return _native("ok")

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    await OllamaLLM(make_settings(), http_client=client, num_ctx=32768).complete(
        [ChatMessage("user", "hi")]
    )
    await _ollama(handler).complete([ChatMessage("user", "hi")])
    assert bodies[0]["options"]["num_ctx"] == 32768  # type: ignore[index]
    assert "num_ctx" not in bodies[1]["options"]  # type: ignore[operator]
