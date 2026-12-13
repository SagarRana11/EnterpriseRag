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
