"""Embedder port contract (C-TST-4), run against `FakeEmbedder` and the real adapter for the
configured EMBED_PROVIDER (D-0075). The real one runs under `verify-integration`: `local` needs
the Ollama service; `openai` runs only when OPENAI_API_KEY is set (paid API)."""

import math

import pytest

from app.core.config import load_settings
from app.modules.chunking.embedding import Embedder, OpenAIEmbedder
from tests.unit.auth_fakes import sync
from tests.unit.chunking_fakes import FakeEmbedder


def _fake() -> tuple[Embedder, int]:
    return FakeEmbedder(dim=8), 8


def _real() -> tuple[Embedder, int]:
    settings = load_settings()
    if settings.embed_provider == "openai" and settings.openai_api_key is None:
        pytest.skip("OPENAI_API_KEY not set")
    # Small batch so the contract also crosses a batch boundary.
    return OpenAIEmbedder(settings.model_copy(update={"embed_batch": 2})), settings.embed_dim


ADAPTERS = [
    pytest.param(_fake, id="fake"),
    pytest.param(_real, id="real", marks=pytest.mark.integration),
]


@pytest.fixture(params=ADAPTERS)
def embedder(request: pytest.FixtureRequest) -> tuple[Embedder, int]:
    result: tuple[Embedder, int] = request.param()
    return result


@sync
async def test_one_vector_per_text_in_order(embedder: tuple[Embedder, int]) -> None:
    emb, dim = embedder
    texts = ["invoice total", "quarterly revenue", "employee handbook", "invoice total", "x"]
    out = await emb.embed(texts)
    assert len(out) == len(texts)
    assert all(len(v) == dim and all(math.isfinite(x) for x in v) for v in out)
    assert out[0] != out[1]  # distinct texts, distinct vectors: order kept


@sync
async def test_empty_input_returns_empty(embedder: tuple[Embedder, int]) -> None:
    emb, _ = embedder
    assert await emb.embed([]) == []
