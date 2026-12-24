"""Public types of the tables module (spec 018)."""

import enum
import uuid
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class ColumnType(enum.StrEnum):
    TEXT = "text"
    NUMBER = "number"
    DATE = "date"


class TableColumn(BaseModel):
    """`key` (`c0`, `c1`) is the only name that reaches SQL (ADR-0010); `name` is the header."""

    model_config = ConfigDict(frozen=True)

    key: str
    name: str
    type: ColumnType
    unit: str = ""
    distinct: int = 0
    # A few values (all of them when there are few), shown to the LLM to fill filters.
    samples: list[str] = Field(default_factory=list)


class TableStatus(enum.StrEnum):
    INDEXED = "indexed"
    PENDING = "pending"  # a try failed; the job runs again
    FAILED = "failed"


class TableInfo(BaseModel):
    """One stored table as the query service sees it."""

    model_config = ConfigDict(from_attributes=True, frozen=True)

    id: uuid.UUID
    tenant_id: uuid.UUID
    document_id: uuid.UUID
    version_id: uuid.UUID
    version: int
    department_ids: list[uuid.UUID]
    title: str
    filename: str
    caption: str
    section: list[str]
    page: int | None
    columns: list[TableColumn]
    row_count: int


class QueryResult(BaseModel):
    """Rows of one executed plan. `matched` counts table rows that passed the filters."""

    headers: list[str]
    rows: list[list[Any]]
    matched: int
    total: int  # result rows before the row limit
