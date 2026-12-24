"""Persistence for the tables module. Internal: other modules use tables.service. Every query
filters by tenant_id."""

import uuid
from collections.abc import Sequence
from typing import Any, Literal

from sqlalchemy import (
    ColumnElement,
    Date,
    Numeric,
    and_,
    case,
    cast,
    delete,
    func,
    insert,
    literal,
    literal_column,
    or_,
    select,
    text,
    update,
)
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.access.schemas import Scope
from app.modules.tables.extract import ExtractedTable
from app.modules.tables.models import DataTable, DataTableRow, TableIndexState
from app.modules.tables.planning import CheckedFilter, CheckedPlan, Fn, Op
from app.modules.tables.schemas import ColumnType, QueryResult, TableColumn, TableInfo

_INSERT_BATCH = 1000
# A bound string is not accepted as a text search configuration.
_ENGLISH: ColumnElement[Any] = literal_column("'english'::regconfig")
_SEARCH_CHARS = 200_000  # far below the 1 MB tsvector limit


class SqlTablesRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    # --- index side ---------------------------------------------------------------------------
    async def state(self, tenant_id: uuid.UUID, document_id: uuid.UUID) -> TableIndexState | None:
        return await self._s.scalar(
            select(TableIndexState).where(
                TableIndexState.tenant_id == tenant_id, TableIndexState.document_id == document_id
            )
        )

    async def save_state(self, state: TableIndexState) -> None:
        await self._s.merge(state)

    async def tenant_states(self, tenant_id: uuid.UUID) -> list[TableIndexState]:
        q = select(TableIndexState).where(TableIndexState.tenant_id == tenant_id)
        return list(await self._s.scalars(q))

    async def tenants(self) -> list[uuid.UUID]:
        return list(await self._s.scalars(select(TableIndexState.tenant_id).distinct()))

    async def remove(self, tenant_id: uuid.UUID, document_id: uuid.UUID) -> None:
        await self._drop_tables(tenant_id, document_id)
        await self._s.execute(
            delete(TableIndexState).where(
                TableIndexState.tenant_id == tenant_id, TableIndexState.document_id == document_id
            )
        )

    async def _drop_tables(self, tenant_id: uuid.UUID, document_id: uuid.UUID) -> None:
        await self._s.execute(
            delete(DataTable).where(
                DataTable.tenant_id == tenant_id, DataTable.document_id == document_id
            )
        )

    async def replace(
        self,
        tenant_id: uuid.UUID,
        document_id: uuid.UUID,
        version_id: uuid.UUID,
        version: int,
        title: str,
        filename: str,
        department_ids: list[uuid.UUID],
        classification: str,
        tables: Sequence[ExtractedTable],
    ) -> None:
        """FR-TSQ-01: the caller commits, so readers see the old set or the new one."""
        await self._drop_tables(tenant_id, document_id)
        for t in tables:
            table_id = uuid.uuid4()
            await self._s.execute(
                insert(DataTable).values(
                    id=table_id,
                    tenant_id=tenant_id,
                    document_id=document_id,
                    version_id=version_id,
                    version=version,
                    department_ids=department_ids,
                    classification=classification,
                    title=title,
                    filename=filename,
                    caption=t.caption,
                    section=t.section,
                    page=t.page,
                    columns=[c.model_dump(mode="json") for c in t.columns],
                    row_count=sum(not x for x in t.totals),
                    search=_search_vector(title, t),
                )
            )
            rows = [
                {
                    "table_id": table_id,
                    "row_no": n,
                    "is_total": total,
                    "cells": {c.key: v for c, v in zip(t.columns, row, strict=True)},
                }
                for n, (row, total) in enumerate(zip(t.rows, t.totals, strict=True), start=1)
            ]
            for i in range(0, len(rows), _INSERT_BATCH):
                await self._s.execute(insert(DataTableRow), rows[i : i + _INSERT_BATCH])

    async def set_access(
        self,
        tenant_id: uuid.UUID,
        document_id: uuid.UUID,
        department_ids: list[uuid.UUID],
        classification: str,
    ) -> None:
        await self._s.execute(
            update(DataTable)
            .where(DataTable.tenant_id == tenant_id, DataTable.document_id == document_id)
            .values(department_ids=department_ids, classification=classification)
        )

    async def commit(self) -> None:
        await self._s.commit()

    async def rollback(self) -> None:
        await self._s.rollback()

    # --- query side ---------------------------------------------------------------------------
    async def candidates(
        self, tenant_id: uuid.UUID, words: Sequence[str], scope: Scope, limit: int
    ) -> list[TableInfo]:
        """FR-TSQ-09: best text match inside the scope. `words` are plain word tokens."""
        if not words or not scope.entries:
            return []
        query = func.to_tsquery(_ENGLISH, " | ".join(words))
        allowed = or_(
            *(
                and_(
                    DataTable.department_ids.contains([e.department_id]),
                    DataTable.classification.in_([c.value for c in e.classifications]),
                )
                for e in scope.entries
            )
        )
        q = (
            select(DataTable)
            .where(DataTable.tenant_id == tenant_id, allowed, DataTable.search.op("@@")(query))
            .order_by(func.ts_rank(DataTable.search, query, 1).desc(), DataTable.id)
            .limit(limit)
        )
        return [TableInfo.model_validate(t) for t in await self._s.scalars(q)]

    async def run(self, plan: CheckedPlan, timeout_ms: int) -> QueryResult | None:
        """NFR-TSQ-01: read-only transaction with a statement timeout. Must be the first use
        of the session's transaction; the caller rolls back. None when the table is gone: its
        rows were replaced after the plan was made, and 0 matches would be a false answer."""
        await self._s.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        await self._s.execute(
            text("SELECT set_config('statement_timeout', :ms, true)"), {"ms": str(timeout_ms)}
        )
        # One snapshot for the check, the count and the rows.
        if await self._s.get(DataTable, plan.table.id) is None:
            return None
        # MATERIALIZED: the casts below must never run on another table's rows, where a text
        # cell under the same key would make them fail.
        rows = (
            select(DataTableRow.row_no, DataTableRow.cells)
            .where(DataTableRow.table_id == plan.table.id, DataTableRow.is_total.is_(False))
            .cte("r")
            .prefix_with("MATERIALIZED")
        )
        where = [_condition(rows.c.cells, f) for f in plan.filters]
        shown = [_value(rows.c.cells, c) for c in plan.columns]
        calc = [
            func.count() if a.column is None else _call(a.fn, _value(rows.c.cells, a.column))
            for a in plan.aggregates
        ]
        fields = [f.label(f"f{i}") for i, f in enumerate([*shown, *calc])]
        q = select(*fields).select_from(rows).where(*where)
        if plan.aggregates and plan.columns:
            q = q.group_by(*shown)
        matched = await self._s.scalar(select(func.count()).select_from(rows).where(*where))
        total = matched or 0
        if plan.aggregates:
            total = await self._s.scalar(select(func.count()).select_from(q.subquery())) or 0
        if plan.order is not None:
            by = (
                [*shown, *calc][plan.order]
                if isinstance(plan.order, int)
                else _value(rows.c.cells, plan.order)
            )
            q = q.order_by((by.desc() if plan.descending else by.asc()).nulls_last())
        if not plan.aggregates:
            q = q.order_by(rows.c.row_no)
        result = await self._s.execute(q.limit(plan.limit))
        headers = [c.name for c in plan.columns] + [
            "rows" if a.column is None else f"{a.fn.value} of {a.column.name}"
            for a in plan.aggregates
        ]
        return QueryResult(
            headers=headers, rows=[list(r) for r in result], matched=matched or 0, total=total
        )


def _search_vector(title: str, t: ExtractedTable) -> ColumnElement[Any]:
    def part(body: str, weight: Literal["A", "B", "C"]) -> ColumnElement[Any]:
        return func.setweight(
            func.to_tsvector(_ENGLISH, body[:_SEARCH_CHARS]), literal_column(f"'{weight}'")
        )

    # Underscores and hyphens in file-like titles would hide the words from the search.
    head = " ".join([title.replace("_", " "), t.caption, *t.section])
    values = {
        str(v)
        for row in t.rows
        for v, c in zip(row, t.columns, strict=True)
        if v is not None and c.type == ColumnType.TEXT
    }
    names = " ".join(c.name.replace("_", " ") for c in t.columns)
    return part(head, "A").op("||")(part(names, "B")).op("||")(part(" ".join(sorted(values)), "C"))


def _value(cells: Any, column: TableColumn) -> ColumnElement[Any]:
    raw = cells[column.key].astext
    if column.type == ColumnType.NUMBER:
        return cast(raw, Numeric)
    if column.type == ColumnType.DATE:
        return cast(raw, Date)
    return raw  # type: ignore[no-any-return]


def _call(fn: Fn, value: ColumnElement[Any]) -> ColumnElement[Any]:
    result: ColumnElement[Any] = getattr(func, fn.value)(value)  # `Fn` is a closed enum
    return result


def _condition(cells: Any, f: CheckedFilter) -> ColumnElement[bool]:
    value = _value(cells, f.column)
    if f.column.type == ColumnType.TEXT:
        plain = func.lower(func.btrim(value))
        wanted = [str(v).strip().lower() for v in f.values]
        if f.op == Op.CONTAINS:
            return or_(*(value.icontains(w, autoescape=True) for w in wanted))
        hit = plain.in_(wanted)
        # An empty cell is "not X"; plain SQL would drop it.
        return hit if f.op == Op.EQ else case((value.is_(None), literal(True)), else_=~hit)
    kind = Numeric() if f.column.type == ColumnType.NUMBER else Date()
    typed = [cast(literal(str(v)), kind) for v in f.values]
    if f.op == Op.EQ:
        return value.in_(typed)
    if f.op == Op.NE:
        return case((value.is_(None), literal(True)), else_=~value.in_(typed))
    return {
        Op.GT: value > typed[0],
        Op.GTE: value >= typed[0],
        Op.LT: value < typed[0],
        Op.LTE: value <= typed[0],
    }[f.op]
