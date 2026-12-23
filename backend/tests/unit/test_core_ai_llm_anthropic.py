"""Anthropic adapter (FR-AGT-01, D-0168): request shape, JSON, streaming and safe errors over an
httpx mock transport (external port only)."""

import json
from collections.abc import Callable

import httpx
import pytest
from pydantic import BaseModel

from app.core.ai.llm import (
    SAFE_LLM_ERROR,
    AnthropicLLM,
    ChatMessage,
    LLMUnavailable,
    build_fast_llm,
    build_llm,
)
from tests.unit.auth_fakes import sync
from tests.unit.settings_fakes import make_settings


class Capital(BaseModel):
    country: str
    capital: str


PROMPT = [ChatMessage("system", "Be brief."), ChatMessage("user", "Capital of France?")]


def _llm(handler: Callable[[httpx.Request], httpx.Response]) -> AnthropicLLM:
    settings = make_settings(llm_provider="anthropic", anthropic_api_key="sk-ant-test")
    return AnthropicLLM(
        settings, http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )


def _msg(text: str) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "content": [{"type": "text", "text": text}],
            "usage": {"input_tokens": 5, "output_tokens": 1},
        },
    )


@sync
async def test_d_0168_complete_request_shape() -> None:
    seen: dict[str, object] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["url"] = str(req.url)
        seen["key"] = req.headers["x-api-key"]
        seen["version"] = req.headers["anthropic-version"]
        seen.update(json.loads(req.content))
        return _msg("Paris")

    assert await _llm(handler).complete(PROMPT) == "Paris"
    assert seen["url"] == "https://api.anthropic.com/v1/messages"
    assert seen["key"] == "sk-ant-test" and seen["version"] == "2023-06-01"
    assert seen["system"] == "Be brief."
    assert seen["messages"] == [{"role": "user", "content": "Capital of France?"}]
    assert seen["model"] == "claude-opus-5-6" and "temperature" not in seen
    assert seen["output_config"] == {"effort": "low"}
    assert seen["max_tokens"] == 1024 + AnthropicLLM.THINKING_TOKENS


@sync
async def test_d_0168_complete_json_strips_fence() -> None:
    reply = '```json\n{"country":"France","capital":"Paris"}\n```'
    out = await _llm(lambda _r: _msg(reply)).complete_json(PROMPT, Capital)
    assert out == Capital(country="France", capital="Paris")


@sync
async def test_d_0168_stream_yields_text_deltas() -> None:
    events: list[dict[str, object]] = [
        {"type": "message_start", "message": {"usage": {"input_tokens": 3}}},
        {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "Pa"}},
        {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "ris"}},
        {"type": "message_delta", "usage": {"output_tokens": 2}},
        {"type": "message_stop"},
    ]
    body = "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events)
    llm = _llm(lambda _r: httpx.Response(200, content=body.encode()))
    assert [p async for p in llm.stream(PROMPT)] == ["Pa", "ris"]


@sync
async def test_d_0168_errors_are_safe() -> None:
    llm = _llm(lambda _r: httpx.Response(400, json={"error": {"message": "secret prompt"}}))
    with pytest.raises(LLMUnavailable, match=SAFE_LLM_ERROR):
        await llm.complete(PROMPT)
    with pytest.raises(LLMUnavailable, match=SAFE_LLM_ERROR):
        [p async for p in llm.stream(PROMPT)]
    err = 'data: {"type":"error","error":{"message":"secret"}}\n\n'
    stream_err = _llm(lambda _r: httpx.Response(200, content=err.encode()))
    with pytest.raises(LLMUnavailable, match=SAFE_LLM_ERROR):
        [p async for p in stream_err.stream(PROMPT)]


@sync
async def test_d_0168_refusal_is_unavailable() -> None:
    body = {"content": [], "stop_reason": "refusal"}
    with pytest.raises(LLMUnavailable):
        await _llm(lambda _r: httpx.Response(200, json=body)).complete(PROMPT)
    event = 'data: {"type":"message_delta","delta":{"stop_reason":"refusal"}}\n\n'
    with pytest.raises(LLMUnavailable):
        llm = _llm(lambda _r: httpx.Response(200, content=event.encode()))
        [p async for p in llm.stream(PROMPT)]


@sync
async def test_d_0168_first_turn_is_user_and_blank_effort_is_omitted() -> None:
    seen: list[dict[str, object]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(json.loads(req.content))
        return _msg("ok")

    settings = make_settings(
        llm_provider="anthropic", anthropic_api_key="k", llm_anthropic_effort=""
    )
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    llm = AnthropicLLM(settings, http_client=client)
    await llm.complete([ChatMessage("assistant", "old"), *PROMPT])
    await llm.complete([ChatMessage("system", "Only system.")])
    assert seen[0]["messages"] == [{"role": "user", "content": "Capital of France?"}]
    assert seen[1]["messages"] == [{"role": "user", "content": "Only system."}]
    assert "system" not in seen[1] and "output_config" not in seen[0]


def test_d_0168_anthropic_needs_key() -> None:
    with pytest.raises(ValueError, match="ANTHROPIC_API_KEY"):
        make_settings(llm_provider="anthropic")


def test_d_0168_builders_pick_anthropic() -> None:
    settings = make_settings(
        llm_provider="anthropic",
        anthropic_api_key="sk-ant-test",
        llm_anthropic_fast_model="claude-haiku-5-5",
    )
    assert isinstance(build_llm(settings), AnthropicLLM)
    fast = build_fast_llm(settings)
    assert isinstance(fast, AnthropicLLM) and fast.model == "claude-haiku-5-5"
    no_fast = make_settings(llm_provider="anthropic", anthropic_api_key="k")
    assert build_fast_llm(no_fast) is None
