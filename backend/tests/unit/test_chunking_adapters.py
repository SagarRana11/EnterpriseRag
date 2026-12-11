"""FR-CHK-05 / NFR-CHK-02 / NFR-CHK-03 / NFR-CHK-04: adapter behaviour without network."""

import uuid
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from openai import APIConnectionError
from pydantic import SecretStr

from app.core.config import Settings
from app.modules.chunking.embedding import (
    SAFE_EMBEDDING_ERROR,
    EmbeddingUnavailable,
    OpenAIEmbedder,
)
from app.modules.chunking.vectorstore import _doc_filter, point_id
from tests.unit.auth_fakes import sync

T, D, V = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()


def _settings(**kw: Any) -> Settings:
    base: dict[str, Any] = {
        "database_url": "x",
        "redis_url": "x",
        "qdrant_url": "http://q",
        "neo4j_url": "x",
        "neo4j_user": "x",
        "neo4j_password": "x",
        "jwt_secret": "x" * 32,
        "s3_endpoint_url": "x",
        "s3_access_key": "x",
        "s3_secret_key": "x",
        "clamav_host": "x",
        "embed_dim": 3,
        "embed_batch": 2,
    }
    return Settings(**{**base, **kw})


class _Embeddings:
    def __init__(self, dim: int = 3, error: Exception | None = None) -> None:
        self.inputs: list[list[str]] = []
        self.dim, self.error = dim, error

    async def create(self, model: str, input: list[str]) -> SimpleNamespace:  # noqa: A002
        self.inputs.append(input)
        if self.error:
            raise self.error
        data = [
            SimpleNamespace(index=i, embedding=[float(i)] * self.dim) for i in range(len(input))
        ]
        return SimpleNamespace(data=list(reversed(data)))


def _embedder(emb: _Embeddings) -> OpenAIEmbedder:
    e = OpenAIEmbedder(_settings(openai_api_key=SecretStr("sk-test")))
    e._client = SimpleNamespace(embeddings=emb)  # type: ignore[assignment]
    return e


@sync
async def test_nfr_chk_03_batches_and_keeps_order() -> None:
    emb = _Embeddings()
    out = await _embedder(emb).embed(["a", "b", "c", "d", "e"])
    assert emb.inputs == [["a", "b"], ["c", "d"], ["e"]]
    assert [v[0] for v in out] == [0.0, 1.0, 0.0, 1.0, 0.0]


@sync
async def test_fr_chk_05_no_key_is_unavailable() -> None:
    with pytest.raises(EmbeddingUnavailable):
        await OpenAIEmbedder(_settings(embed_provider="openai")).embed(["a"])
    assert await OpenAIEmbedder(_settings(embed_provider="openai")).embed([]) == []


def test_d_0075_local_provider_uses_base_url_without_key() -> None:
    e = OpenAIEmbedder(_settings(embed_base_url="http://ollama:11434/v1"))
    assert e._client is not None
    assert str(e._client.base_url).rstrip("/") == "http://ollama:11434/v1"
    assert e._client.max_retries == 0  # FR-CHK-08: retries belong to the job


def test_d_0075_openai_provider_ignores_base_url() -> None:
    e = OpenAIEmbedder(
        _settings(
            embed_provider="openai",
            openai_api_key=SecretStr("sk-test"),
            embed_base_url="http://x/v1",
        )
    )
    assert e._client is not None and "api.openai.com" in str(e._client.base_url)
    assert e._client.max_retries == 0  # FR-CHK-08: retries belong to the job


@sync
async def test_nfr_chk_04_provider_error_becomes_safe_message() -> None:
    err = APIConnectionError(request=httpx.Request("POST", "https://api.openai.com/v1/embeddings"))  # type: ignore[arg-type]
    with pytest.raises(EmbeddingUnavailable) as exc:
        await _embedder(_Embeddings(error=err)).embed(["secret chunk text"])
    assert str(exc.value) == SAFE_EMBEDDING_ERROR
    assert exc.value.__cause__ is None


@sync
async def test_fr_chk_05_wrong_dimension_rejected() -> None:
    with pytest.raises(EmbeddingUnavailable):
        await _embedder(_Embeddings(dim=4)).embed(["a"])


def test_nfr_chk_02_point_id_deterministic() -> None:
    assert point_id(V, 3) == point_id(V, 3)
    assert point_id(V, 3) != point_id(V, 4)
    assert point_id(V, 3) != point_id(uuid.uuid4(), 3)


def test_nfr_chk_01_filters_always_carry_tenant_and_document() -> None:
    for f in (
        _doc_filter(T, D),
        _doc_filter(T, D, version_id=V),
        _doc_filter(T, D, not_version_id=V),
    ):
        keys = {c.key for c in f.must}  # type: ignore[union-attr]
        assert {"tenant_id", "document_id"} <= keys
    assert _doc_filter(T, D, not_version_id=V).must_not[0].key == "version_id"  # type: ignore[index,union-attr]
