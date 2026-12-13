"""Picture description adapter (FR-FIG-03, C-ARCH-3): sends a figure image to a vision model
over the OpenAI-compatible chat API (Ollama, Qwen2.5-VL, D-0087). Failures surface as
`VisionUnavailable` with a safe message; the pipeline degrades (FR-FIG-05)."""

import base64
import re
from typing import Any, Protocol

from openai import AsyncOpenAI, OpenAIError

from app.core.config import Settings

SAFE_VISION_ERROR = "vision service unavailable"

PROMPT = (
    "Describe this figure from a document so it can be found by search. "
    "First write one paragraph summarising what it shows, using the exact labels in it. "
    # FR-FIG-17: Mermaid only for real flows; illustrations and cards got stray flowcharts.
    # FR-FIG-22: plain lines (tables, card borders) are not flows.
    "Only if it is a diagram whose boxes are joined by arrows (a flowchart or "
    "process diagram with visible arrowheads), add a Mermaid flowchart in a ```mermaid block "
    "with every box, its label and every arrow with its direction and label. "
    "In the Mermaid code, start with `flowchart TD` or `flowchart LR`, give every box a short "
    'ID made of letters and digits and put every label in double quotes, like A["Fuel tank"] '
    '--> B["Engine"]; reuse the same ID when a box appears again, write edge labels as '
    '-->|"label"|, and never use double quotes inside a label. '
    "For a photo, illustration, icon or chart, do not add Mermaid; for a chart, give the "
    "axes, every series and the values you can read. "
    "Do not invent content that is not in the image."
)

# FR-FIG-10: neighbouring text helps the model read labels, but must not leak into the output.
CONTEXT_PROMPT = (
    "\n\nText around the figure in the document, for context only "
    "(describe only the figure, do not repeat this text):\n"
)


_MERMAID_BLOCK = re.compile(r"```mermaid\b.*?(?:```|\Z)", re.DOTALL)
# Mermaid flowchart edges with a direction: -->, ==>, -.->, and labelled forms.
_ARROW = re.compile(r"-->|==>|-\.->")


def clean_description(text: str) -> str:
    """FR-FIG-22: keep a Mermaid block only when it has directed edges; drop a block cut off
    by the token cap (FR-FIG-20)."""

    def keep(m: re.Match[str]) -> str:
        block = m.group(0)
        closed = block.rstrip().endswith("```") and block.count("```") >= 2
        return block if closed and _ARROW.search(block) else ""

    return re.sub(r"\n{3,}", "\n\n", _MERMAID_BLOCK.sub(keep, text)).strip()


class VisionUnavailable(RuntimeError):
    def __init__(self) -> None:
        super().__init__(SAFE_VISION_ERROR)


class PictureDescriber(Protocol):
    async def describe(self, image_png: bytes, context: str | None = None) -> str: ...


class OllamaVisionDescriber:
    def __init__(self, settings: Settings, http_client: Any = None) -> None:
        # Ollama ignores the key, but the SDK requires one.
        self._client = AsyncOpenAI(
            api_key="ollama",
            base_url=settings.vision_base_url,
            max_retries=0,
            timeout=settings.vision_timeout_s,
            http_client=http_client,
        )
        self._model = settings.vision_model
        self._max_tokens = settings.vision_max_tokens

    @property
    def model(self) -> str:
        return self._model

    async def describe(self, image_png: bytes, context: str | None = None) -> str:
        prompt = PROMPT + (CONTEXT_PROMPT + context if context else "")
        url = "data:image/png;base64," + base64.b64encode(image_png).decode()
        try:
            resp = await self._client.chat.completions.create(
                model=self._model,
                temperature=0,
                max_tokens=self._max_tokens,  # FR-FIG-20
                messages=[
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": prompt},
                            {"type": "image_url", "image_url": {"url": url}},
                        ],
                    }
                ],
            )
        except OpenAIError:
            raise VisionUnavailable from None
        raw = (resp.choices[0].message.content or "") if resp.choices else ""
        text = clean_description(raw)
        if not text:
            raise VisionUnavailable
        return text

    async def aclose(self) -> None:
        await self._client.close()
