"""Sparse BM25-style encoder (FR-CHK-05, ADR-0005, D-0068): FastEmbed `Qdrant/bm25`. Term
frequencies only; Qdrant applies IDF (collection modifier). The model is baked into the image
and loaded once per process; encoding is CPU-bound, so it runs in a thread."""

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass
from functools import cache
from typing import Protocol

from fastembed import SparseTextEmbedding

MODEL = "Qdrant/bm25"


@dataclass(frozen=True)
class SparseVector:
    indices: list[int]
    values: list[float]


class SparseEncoder(Protocol):
    async def encode_documents(self, texts: Sequence[str]) -> list[SparseVector]: ...
    async def encode_query(self, text: str) -> SparseVector: ...


@cache
def _model() -> SparseTextEmbedding:
    return SparseTextEmbedding(MODEL)


class FastEmbedBm25:
    async def encode_documents(self, texts: Sequence[str]) -> list[SparseVector]:
        if not texts:
            return []
        return await asyncio.to_thread(self._docs, list(texts))

    async def encode_query(self, text: str) -> SparseVector:
        return await asyncio.to_thread(self._query, text)

    @staticmethod
    def _docs(texts: list[str]) -> list[SparseVector]:
        return [SparseVector(e.indices.tolist(), e.values.tolist()) for e in _model().embed(texts)]

    @staticmethod
    def _query(text: str) -> SparseVector:
        e = next(iter(_model().query_embed(text)))
        return SparseVector(e.indices.tolist(), e.values.tolist())
