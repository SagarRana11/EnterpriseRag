"""OllamaVisionDescriber (FR-FIG-03, NFR-FIG-02) against a mocked OpenAI-compatible endpoint."""

import base64
import io
import json
from collections.abc import Callable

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


def _png(width: int, height: int, mode: str = "RGB") -> bytes:
    from PIL import Image

    out = io.BytesIO()
    Image.new(mode, (width, height)).save(out, format="PNG")
    return out.getvalue()


@pytest.mark.parametrize("mode", ["RGB", "RGBA", "P", "1"])
@sync
async def test_ac_fig_16_large_picture_is_shrunk(mode: str) -> None:
    from PIL import Image

    sent: list[bytes] = []

    def handler(req: httpx.Request) -> httpx.Response:
        url = json.loads(req.content)["messages"][0]["content"][1]["image_url"]["url"]
        sent.append(base64.b64decode(url.partition(",")[2]))
        return _reply("A chart.")

    small = _png(400, 300, mode)
    d = _describer(handler)
    await d.describe(_png(2402, 1213, mode))
    await d.describe(small)
    width, height = Image.open(io.BytesIO(sent[0])).size
    assert 1_150_000 < width * height <= 1_200_000
    assert width / height == pytest.approx(2402 / 1213, rel=0.01)
    assert sent[1] == small


def _raise(exc: type[httpx.TransportError]) -> httpx.Response:
    raise exc("secret detail")


@pytest.mark.parametrize(
    ("respond", "reason"),
    [
        (lambda: _raise(httpx.ReadTimeout), "timeout"),
        (lambda: _raise(httpx.ConnectError), "connection"),
        (
            lambda: httpx.Response(
                400,
                json={
                    "error": {
                        "message": "request (4198 tokens) exceeds the available context size "
                        "(4096 tokens), try increasing it"
                    }
                },
            ),
            "too_large",
        ),
        (lambda: httpx.Response(400, json={"error": {"message": "bad image"}}), "http_400"),
        (lambda: httpx.Response(500, json={}), "http_500"),
        (lambda: _reply(""), "empty_answer"),
    ],
)
@sync
async def test_ac_fig_16_failure_has_a_reason(
    respond: Callable[[], httpx.Response], reason: str
) -> None:
    with pytest.raises(VisionUnavailable) as caught:
        await _describer(lambda _r: respond()).describe(b"\x89PNG")
    assert caught.value.reason == reason
    assert str(caught.value) == SAFE_VISION_ERROR


@sync
async def test_ac_fig_17_formula_is_copied_not_described() -> None:
    seen: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(json.loads(req.content)["messages"][0]["content"][0]["text"])
        return _reply("```\nVP = Fixed\n  × T_grade\n```")

    assert await _describer(handler).read_formula(_png(400, 60)) == "VP = Fixed × T_grade"
    assert "formula only" in seen[0] and "Describe this figure" not in seen[0]
