"""Public request/response contracts of the retrieval module (spec 005)."""

import uuid
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.modules.access.schemas import Scope

Source = Literal["upload", "gdrive"]
# "department": one or more scoped departments could not be searched (spec 013 edge cases).
Stage = Literal["dense", "rerank", "mmr", "department"]


class SearchFilters(BaseModel):
    """Optional narrowing (FR-RET-06). The tenant is never a filter field: it comes from the
    caller's identity and is always applied."""

    model_config = ConfigDict(frozen=True)

    # Empty list rejected: it would otherwise read as "no filter".
    document_ids: list[uuid.UUID] | None = Field(default=None, min_length=1)
    source: Source | None = None
    # FR-ACC-11: built server-side by `access.service.resolve_scope`, never from a request
    # body. The default is empty, so a search without a scope finds nothing (NFR-ACC-02).
    scope: Scope = Scope()


class IndexedChunk(BaseModel):
    """One chunk as stored in the index (FR-CHK-04 payload, without tenant)."""

    model_config = ConfigDict(frozen=True)

    document_id: uuid.UUID
    version_id: uuid.UUID
    version: int
    chunk_index: int
    text: str
    # FR-TSQ-14: the larger chunk to answer from; None when the chunk stands alone.
    parent_index: int | None = None
    parent_text: str | None = None
    section: list[str]
    page_start: int | None
    page_end: int | None
    kind: Literal["text", "table"]
    source: Source
    title: str
    filename: str


class IndexHit(BaseModel):
    """A hybrid-search candidate (FR-RET-03): fused score and the dense vector for MMR
    (None when the search ran without a dense query)."""

    model_config = ConfigDict(frozen=True)

    chunk: IndexedChunk
    # FR-ACC-11: the department collection the candidate came from.
    department_id: uuid.UUID | None = None
    score: float
    dense: list[float] | None = None


class Citation(BaseModel):
    """FR-RET-07. Timestamps stay null until media ingestion (milestone 12)."""

    document_id: uuid.UUID
    # FR-ACC-11: the scoped department the hit was found in.
    department_id: uuid.UUID | None = None
    title: str
    filename: str
    version: int
    section: list[str]
    page_start: int | None
    page_end: int | None
    timestamp_start: float | None = None
    timestamp_end: float | None = None


class StageScores(BaseModel):
    # Fused RRF score; when only one search leg ran (dense or BM25 down/empty) it is that
    # leg's raw score.
    rrf: float
    rerank: float | None = None
    mmr_rank: int | None = None


class Hit(BaseModel):
    text: str
    # FR-PII-28: the part of `text` from the cited document; None is all of it.
    own_text: str | None = Field(default=None, exclude=True)
    citation: Citation
    scores: StageScores


class SearchResult(BaseModel):
    hits: list[Hit]
    degraded: list[Stage] = Field(default_factory=list)


class SearchRequest(BaseModel):
    """Body of `POST /retrieval/search` (FR-RET-09); length bound is checked against settings."""

    query: str = Field(min_length=1)
    # Empty list rejected: it would otherwise read as "no filter".
    document_ids: list[uuid.UUID] | None = Field(default=None, min_length=1)
    source: Source | None = None
    # FR-ACC-05: narrows the caller's own scope; checked server-side, never trusted.
    departments: list[uuid.UUID] | Literal["all"] | None = None
