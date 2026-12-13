"""OllamaVisionDescriber (FR-FIG-03, NFR-FIG-02) against a mocked OpenAI-compatible endpoint."""

import json

import httpx
import pytest

from app.core.ai.vision import SAFE_VISION_ERROR, OllamaVisionDescriber, VisionUnavailable
from tests.unit.auth_fakes import sync
from tests.unit.settings_fakes import make_settings


def _describer(handler: object) -> OllamaVisionDescriber:
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))  # type: ignore[arg-type]
    return OllamaVisionDescriber(make_settings(), http_client=client)


def _reply(content: str | None) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "id": "x",
            "object": "chat.completion",
            "created": 0,
            "model": "qwen2.5vl:7b",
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
async def test_fr_fig_03_sends_image_and_model() -> None:
    seen: dict[str, object] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen.update(json.loads(req.content))
        return _reply("  A diagram.\n```mermaid\nflowchart LR\nA-->B\n```  ")

    text = await _describer(handler).describe(b"\x89PNG")
    assert text.startswith("A diagram.") and text.endswith("```")
    assert seen["model"] == make_settings().vision_model
    parts = seen["messages"][0]["content"]  # type: ignore[index]
    assert parts[1]["image_url"]["url"].startswith("data:image/png;base64,")


@pytest.mark.parametrize("response", [httpx.Response(500, json={}), _reply(""), _reply(None)])
@sync
async def test_nfr_fig_02_errors_are_safe(response: httpx.Response) -> None:
    with pytest.raises(VisionUnavailable, match=SAFE_VISION_ERROR):
        await _describer(lambda _r: response).describe(b"\x89PNG")


@sync
async def test_ac_fig_08_context_goes_in_prompt() -> None:
    seen: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(json.loads(req.content)["messages"][0]["content"][0]["text"])
        return _reply("A diagram.")

    d = _describer(handler)
    await d.describe(b"\x89PNG", context="Steps 1 to 3 happen in Epic.")
    await d.describe(b"\x89PNG")
    assert "Steps 1 to 3 happen in Epic." in seen[0] and "only the figure" in seen[0]
    assert "Steps 1 to 3" not in seen[1]


def test_fr_fig_22_mermaid_kept_only_with_arrows() -> None:
    from app.core.ai.vision import clean_description

    flow = 'A flow.\n```mermaid\nflowchart LR\nA["x"] --> B["y"]\n```'
    lines = 'Cards.\n```mermaid\nflowchart TD\nA["x"] --- B["y"]\n```\nEnd.'
    cut = "A flow.\n```mermaid\nflowchart LR\nA --> B\nB --"
    assert clean_description(flow) == flow
    assert clean_description(lines) == "Cards.\n\nEnd."
    assert clean_description(cut) == "A flow."


@sync
async def test_fr_fig_20_sends_token_cap() -> None:
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(json.loads(request.content))
        return _reply("A photo.")

    assert await _describer(handler).describe(b"png") == "A photo."
    assert seen["max_tokens"] == 512
