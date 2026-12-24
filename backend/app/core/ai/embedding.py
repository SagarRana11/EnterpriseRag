"""Dense embedding adapter (FR-CHK-05, C-ARCH-3) over the OpenAI embeddings API, in batches
(NFR-CHK-03). Shared by indexing and retrieval so both use one model (NFR-RET-06). D-0075: `local`
points it at Ollama's OpenAI-compatible endpoint (Qwen3-Embedding), `openai` at OpenAI. Retries
belong to the index job (FR-CHK-08, FR-CHK-17), so the SDK retries are off."""

from collections.abc import Sequence
from typing import Protocol

from openai import AsyncOpenAI, OpenAIError

from app.core.config import Settings

SAFE_EMBEDDING_ERROR = "embedding service unavailable"


class EmbeddingUnavailable(RuntimeError):
    """Safe message only: provider errors may echo input text (NFR-CHK-04)."""

    def __init__(self) -> None:
        super().__init__(SAFE_EMBEDDING_ERROR)


class Embedder(Protocol):
    async def embed(self, texts: Sequence[str]) -> list[list[float]]: ...
    async def embed_query(self, text: str) -> list[float]: ...


class OpenAIEmbedder:
    def __init__(self, settings: Settings) -> None:
        key = settings.openai_api_key
        self._client: AsyncOpenAI | None = None
        if settings.embed_provider == "local":
            # Ollama ignores the key, but the SDK requires one.
            self._client = AsyncOpenAI(
                api_key="ollama", base_url=settings.embed_base_url, max_retries=0, timeout=60
            )
        elif key is not None:
            self._client = AsyncOpenAI(api_key=key.get_secret_value(), max_retries=0, timeout=60)
        self._model = settings.embed_model
        self._dim = settings.embed_dim
        self._batch = settings.embed_batch

    @property
    def model(self) -> str:
        return self._model

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        if self._client is None:
            raise EmbeddingUnavailable
        out: list[list[float]] = []
        for i in range(0, len(texts), self._batch):
            batch = list(texts[i : i + self._batch])
            try:
                resp = await self._client.embeddings.create(model=self._model, input=batch)
            except OpenAIError:
                raise EmbeddingUnavailable from None
            vectors = [d.embedding for d in sorted(resp.data, key=lambda d: d.index)]
            if len(vectors) != len(batch) or any(len(v) != self._dim for v in vectors):
                raise EmbeddingUnavailable
            out += vectors
        return out

    async def embed_query(self, text: str) -> list[float]:
        (vector,) = await self.embed([text])
        return vector
