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
    return OpenAICompatLLM(settings.model_copy(update={"llm_timeout_s": 120.0}))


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
        return _reply('{"country":"France","capital":"Paris"}')

    out = await _adapter(handler).complete_json(JSON_PROMPT, Capital)
    assert out.capital == "Paris"
    assert str(seen["url"]).startswith("http://localhost:11434/v1")
    assert seen["model"] == "qwen2.5:7b-instruct"
    assert seen["response_format"] == {"type": "json_object"}
    msgs = seen["messages"]
    assert isinstance(msgs, list) and msgs[0]["role"] == "system" and "JSON" in msgs[0]["content"]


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
    llm = _adapter(lambda _r: httpx.Response(500, json={"error": {"message": "secret prompt"}}))
    with pytest.raises(LLMUnavailable, match=SAFE_LLM_ERROR):
        await llm.complete(PROMPT)
    with pytest.raises(LLMUnavailable, match=SAFE_LLM_ERROR):
        [p async for p in llm.stream(PROMPT)]


@sync
async def test_fr_agt_01_schema_mismatch_is_bad_output() -> None:
    with pytest.raises(LLMBadOutput):
        await _adapter(lambda _r: _reply('{"country":"France"}')).complete_json(
            JSON_PROMPT, Capital
        )


def test_fr_agt_01_openai_needs_key() -> None:
    with pytest.raises(ValueError, match="OPENAI_API_KEY"):
        make_settings(llm_provider="openai")
