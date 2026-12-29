"""Picture description adapter (FR-FIG-03, C-ARCH-3): sends a figure image to a vision model
over the OpenAI-compatible chat API (Ollama, Qwen2.5-VL, D-0087). Failures surface as
`VisionUnavailable` with a safe message; the pipeline degrades (FR-FIG-05)."""

import asyncio
import base64
import io
import math
import re
from typing import Any, Protocol

from openai import APIConnectionError, APIStatusError, APITimeoutError, AsyncOpenAI, OpenAIError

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

# FR-FIG-25: the figure prompt made the model invent meanings ("VP = Variable Price").
FORMULA_PROMPT = (
    "Copy the formula in this image as one line of plain text. Use the exact symbols, letters "
    "and numbers in the image. Write a fraction as (a)/(b), a subscript with an underscore like "
    "x_max and a power with ^. Copy every number digit by digit and keep its commas where they "
    "are. Reply with the formula only: no explanation, no LaTeX, no code block."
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


_FENCE = re.compile(r"```\w*")


def clean_formula(text: str) -> str:
    """FR-FIG-25: one line, without the code fence the model sometimes adds."""
    return " ".join(_FENCE.sub(" ", text).split())


class VisionUnavailable(RuntimeError):
    """`reason` is a fixed word for the log (FR-FIG-24), never text from the service."""

    def __init__(self, reason: str = "unavailable") -> None:
        super().__init__(SAFE_VISION_ERROR)
        self.reason = reason


def _reason(exc: OpenAIError) -> str:
    if isinstance(exc, APITimeoutError):  # a subclass of APIConnectionError
        return "timeout"
    if isinstance(exc, APIConnectionError):
        return "connection"
    if isinstance(exc, APIStatusError):
        if exc.status_code == 400 and "context size" in str(exc):
            return "too_large"
        return f"http_{exc.status_code}"
    return "unavailable"


def fit_image(png: bytes, max_pixels: int) -> bytes:
    """FR-FIG-23: shrink a picture to at most `max_pixels`, keeping its shape. The model spends
    about one token per 784 pixels, so a large picture alone can fill its context. A picture
    that is small enough, or that Pillow cannot read, is returned as it is."""
    from PIL import Image  # comes with Docling; only the worker needs it

    try:
        with Image.open(io.BytesIO(png)) as image:
            width, height = image.size
            if width * height <= max_pixels:
                return png
            scale = math.sqrt(max_pixels / (width * height))
            size = (max(1, int(width * scale)), max(1, int(height * scale)))
            # Palette pictures cannot be resampled smoothly.
            source = image if image.mode in ("RGB", "RGBA", "L") else image.convert("RGBA")
            out = io.BytesIO()
            source.resize(size, Image.Resampling.LANCZOS).save(out, format="PNG")
            return out.getvalue()
    except OSError:
        return png


class PictureDescriber(Protocol):
    async def describe(self, image_png: bytes, context: str | None = None) -> str: ...

    async def read_formula(self, image_png: bytes) -> str: ...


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
        self._max_pixels = settings.vision_max_pixels

    @property
    def model(self) -> str:
        return self._model

    async def describe(self, image_png: bytes, context: str | None = None) -> str:
        prompt = PROMPT + (CONTEXT_PROMPT + context if context else "")
        return self._not_empty(clean_description(await self._ask(prompt, image_png)))

    async def read_formula(self, image_png: bytes) -> str:
        return self._not_empty(clean_formula(await self._ask(FORMULA_PROMPT, image_png)))

    @staticmethod
    def _not_empty(text: str) -> str:
        if not text:
            raise VisionUnavailable("empty_answer")
        return text

    async def _ask(self, prompt: str, image_png: bytes) -> str:
        # Off the event loop: resizing takes a noticeable moment for a large picture.
        image = await asyncio.to_thread(fit_image, image_png, self._max_pixels)
        url = "data:image/png;base64," + base64.b64encode(image).decode()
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
        except OpenAIError as exc:
            raise VisionUnavailable(_reason(exc)) from None
        return (resp.choices[0].message.content or "") if resp.choices else ""

    async def aclose(self) -> None:
        await self._client.close()
