"""FR-PII-29: a cloud embedding provider gets a question without personal data nobody approved.
Indexed text carries the same tags, so the question still finds it."""

from collections.abc import Sequence

from app.core.ai.embedding import Embedder, OpenAIEmbedder
from app.core.config import Settings
from app.core.guardrails.kept import mask_others
from app.core.guardrails.pii import TextRedactor


class RedactingEmbedder:
    """A failing redactor raises, so nothing is sent and search goes on without the dense part."""

    def __init__(self, inner: Embedder, redactor: TextRedactor) -> None:
        self._inner = inner
        self._redactor = redactor

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        return await self._inner.embed([await mask_others(self._redactor, t) for t in texts])

    async def embed_query(self, text: str) -> list[float]:
        return await self._inner.embed_query(await mask_others(self._redactor, text))


def query_embedder(settings: Settings, redactor: TextRedactor) -> Embedder:
    inner = OpenAIEmbedder(settings)
    return inner if settings.embed_provider == "local" else RedactingEmbedder(inner, redactor)
