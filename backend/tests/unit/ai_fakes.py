"""Fakes for shared AI ports in `app.core.ai` (C-TST-4)."""

from collections.abc import Sequence

from app.core.ai.rerank import Ranked, RerankUnavailable
from app.core.ai.vision import VisionUnavailable


class FakeReranker:
    """Scores by word overlap with the query, so tests can predict the order."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, list[str]]] = []
        self.fail = False

    async def rerank(self, query: str, texts: Sequence[str], top_n: int) -> list[Ranked]:
        self.calls.append((query, list(texts)))
        if self.fail:
            raise RerankUnavailable
        words = set(query.lower().split())
        scored = [
            Ranked(i, len(words & set(t.lower().split())) / (len(words) or 1))
            for i, t in enumerate(texts)
        ]
        return sorted(scored, key=lambda r: (-r.score, r.index))[:top_n]


class FakeDescriber:
    """Returns a fixed description per call; `fail_at` makes those call numbers (0-based) fail."""

    def __init__(self, text: str = "Flow: A --> B", fail_at: set[int] | None = None) -> None:
        self.text = text
        self.fail_at = fail_at or set()
        self.calls = 0
        self.contexts: list[str | None] = []

    async def describe(self, image_png: bytes, context: str | None = None) -> str:
        self.contexts.append(context)
        n = self.calls
        self.calls += 1
        if n in self.fail_at:
            raise VisionUnavailable
        return f"{self.text} #{n}"

    async def read_formula(self, image_png: bytes) -> str:
        return await self.describe(image_png)


class FakeLLM:
    """Scripted chat LLM (C-TST-4). `replies` are consumed in order by `complete`/`stream`;
    `json_replies` by `complete_json` (raw text, validated like the real adapter). Every call's
    messages are kept in `calls` so tests can assert on prompts."""

    model = "fake-llm"

    def __init__(
        self,
        replies: "list[str] | None" = None,
        json_replies: "list[str] | None" = None,
        fail: bool = False,
    ) -> None:
        self.replies = list(replies or [])
        self.json_replies = list(json_replies or [])
        self.fail = fail
        self.calls: list[tuple[str, list[object]]] = []

    def _next(self, queue: list[str], default: str) -> str:
        return queue.pop(0) if queue else default

    async def complete(self, messages, max_tokens=None):  # type: ignore[no-untyped-def]
        from app.core.ai.llm import LLMUnavailable

        self.calls.append(("complete", list(messages)))
        if self.fail:
            raise LLMUnavailable
        return self._next(self.replies, "ok")

    async def complete_json(self, messages, schema, max_tokens=None):  # type: ignore[no-untyped-def]
        from app.core.ai.llm import LLMUnavailable, parse_json

        self.calls.append(("json", list(messages)))
        if self.fail:
            raise LLMUnavailable
        return parse_json(self._next(self.json_replies, "{}"), schema)

    async def stream(self, messages, max_tokens=None):  # type: ignore[no-untyped-def]
        from app.core.ai.llm import LLMUnavailable

        self.calls.append(("stream", list(messages)))
        if self.fail:
            raise LLMUnavailable
        text = self._next(self.replies, "ok")
        for i in range(0, len(text), 4):
            yield text[i : i + 4]
