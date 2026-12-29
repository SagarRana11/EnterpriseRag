"""Spec 018 on real Postgres: storage per version, exact results, scope, read-only execution.
Only the LLM (external port) and the document reader are replaced."""

import asyncio
import json
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import load_settings
from app.core.db import create_engine
from app.core.jobs import RetryLater
from app.modules.access.schemas import Classification
from app.modules.ingestion.schemas import ActiveParsed, ParsedDocument, ParsedElement
from app.modules.tables.indexer import TableIndexDeps, index_tables
from app.modules.tables.repository import SqlTablesRepository
from app.modules.tables.service import TableQueryService
from app.modules.tables.sweep import plan_tables_sweep
from tests.integration.tables_live import FakeReader, scope
from tests.integration.test_auth_schema_live import migrated  # noqa: F401
from tests.unit.ai_fakes import FakeLLM

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("migrated")]

T, LOANS, HR = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
REGISTER = """| Branch | Region | Home loan | Opened | Manager |
|---|---|---|---|---|
| Andheri | West | 284.7 | 2020-01-05 | A |
| Thane | West | 575.5 | 2021-03-01 | - |
| Salem | South | 100.05 | 2019-07-09 | B |
| Raipur | Central | 296.5 | 2024-12-31 | C |
| Total |  | 1256.75 |  |  |"""


@dataclass
class World:
    sessions: async_sessionmaker[AsyncSession]
    reader: FakeReader

    def put(
        self, body: str = REGISTER, doc: uuid.UUID | None = None, version: int = 1, **kw: Any
    ) -> ActiveParsed:
        doc = doc or uuid.uuid4()
        base = self.reader.put(T, doc, "x", version)
        parsed = ParsedDocument(
            page_count=1,
            elements=[
                ParsedElement(
                    kind="table", text="| Loan book, INR crore |\n|---|", page=2, section=["S"]
                ),
                ParsedElement(kind="table", text=body, page=2, section=["S"]),
            ],
        )
        ap = base.model_copy(
            update={"parsed": parsed, "title": "Loan register", "department_ids": [LOANS], **kw}
        )
        self.reader.active[(T, doc)] = ap
        return ap

    async def index(self, doc: uuid.UUID) -> str:
        async with self.sessions() as s:
            return await index_tables(
                TableIndexDeps(SqlTablesRepository(s), self.reader, 1000), T, doc
            )

    async def count(self, table: str) -> int:
        async with self.sessions() as s:
            return int(await s.scalar(text(f"SELECT count(*) FROM {table}")) or 0)  # noqa: S608

    def service(self, *plans: dict[str, Any]) -> tuple[TableQueryService, FakeLLM]:
        llm = FakeLLM(json_replies=[json.dumps({"table": 1, **p}) for p in plans])
        return TableQueryService(self.sessions, self.reader, llm, 5, 50, 3000), llm


@asynccontextmanager
async def world() -> AsyncIterator[World]:
    engine = create_engine(load_settings())
    try:
        yield World(async_sessionmaker(engine, expire_on_commit=False), FakeReader())
    finally:
        await engine.dispose()


def live(fn: Callable[[World], Awaitable[None]]) -> Callable[[], None]:
    def test() -> None:
        async def go() -> None:
            async with world() as w:
                await fn(w)

        asyncio.run(go())

    test.__name__, test.__doc__ = fn.__name__, fn.__doc__
    return test


@live
async def test_ac_tsq_01_store_replace_and_remove(w: World) -> None:
    ap = w.put()
    assert await w.index(ap.document_id) == "indexed"
    assert (await w.count("data_tables"), await w.count("data_table_rows")) == (1, 5)
    assert await w.index(ap.document_id) == "current"

    v2 = w.put("| A | B |\n|---|---|\n| 1 | 2 |\n| 3 | 4 |", ap.document_id, 2)
    assert await w.index(ap.document_id) == "indexed"
    assert (await w.count("data_tables"), await w.count("data_table_rows")) == (1, 2)

    w.reader.delete(T, v2.document_id)
    assert await w.index(ap.document_id) == "removed"
    assert (await w.count("data_tables"), await w.count("table_index_state")) == (0, 0)


@live
async def test_fr_tsq_01_sweep_finds_missing_outdated_and_left_over(w: World) -> None:
    async def due() -> set[uuid.UUID]:
        async with w.sessions() as s:
            return {d for _, d in await plan_tables_sweep(SqlTablesRepository(s), w.reader, T)}

    kept, moved, gone = w.put(), w.put(), w.put()
    assert await due() == {kept.document_id, moved.document_id, gone.document_id}
    for ap in (kept, moved, gone):
        await w.index(ap.document_id)
    assert await due() == set()
    w.put(doc=moved.document_id, version_id=moved.version_id, department_ids=[HR])
    w.reader.delete(T, gone.document_id)
    assert await due() == {moved.document_id, gone.document_id}


@live
async def test_fr_tsq_01_unreadable_parsed_output_is_retried_then_fails(w: World) -> None:
    ap = w.put()
    w.reader.broken.add(ap.document_id)
    for _ in range(2):
        with pytest.raises(RetryLater):
            await w.index(ap.document_id)
    assert await w.index(ap.document_id) == "failed"
    w.reader.broken.clear()
    assert await w.index(ap.document_id) == "indexed"


@live
async def test_ac_tsq_03_filtered_sum_is_exact_and_skips_the_total_row(w: World) -> None:
    await w.index(w.put().document_id)
    svc, llm = w.service(
        {
            "filters": [{"column": "Region", "op": "eq", "values": [" west "]}],
            "aggregates": [{"fn": "sum", "column": "Home loan"}],
        },
        {"aggregates": [{"fn": "sum", "column": "Home loan"}]},
    )
    (hit,) = await svc.answer(T, "Total home loan exposure in the West region?", scope(LOANS))
    assert "| 860.2 |" in hit.text  # 284.7 + 575.5
    assert "Rows matched: 2 of 4." in hit.text and "INR crore" in hit.text
    assert (hit.citation.title, hit.citation.page_start) == ("Loan register", 2)
    assert hit.citation.department_id == LOANS
    (hit,) = await svc.answer(T, "Total home loan exposure?", scope(LOANS))
    assert "| 1256.75 |" in hit.text
    assert "Loan book" in str(llm.calls[0])


@live
async def test_fr_tsq_10_group_order_limit_dates_and_empty_cells(w: World) -> None:
    await w.index(w.put().document_id)
    svc, _ = w.service(
        {
            "group_by": ["Region"],
            "aggregates": [{"fn": "avg", "column": "Home loan"}, {"fn": "count"}],
            "order_by": "avg Home loan",
            "descending": True,
            "limit": 1,
        },
        {
            "columns": ["Branch"],
            "filters": [{"column": "Opened", "op": "gte", "values": ["1 Jan 2021"]}],
            "order_by": "Opened",
        },
        {"columns": ["Branch"], "filters": [{"column": "Manager", "op": "ne", "values": ["A"]}]},
        {"filters": [{"column": "Region", "op": "eq", "values": ["North"]}],
         "aggregates": [{"fn": "sum", "column": "Home loan"}]},
    )  # fmt: skip
    ask = "home loan by region and branch"
    grouped = (await svc.answer(T, ask, scope(LOANS)))[0].text
    assert "| West | 430.1 | 2 |" in grouped and "Showing 1 of 3" in grouped
    dated = (await svc.answer(T, ask, scope(LOANS)))[0].text
    assert dated.index("Thane") < dated.index("Raipur") and "Andheri" not in dated
    others = (await svc.answer(T, ask, scope(LOANS)))[0].text
    assert "Thane" in others and "Andheri" not in others  # an empty manager is not A
    none = (await svc.answer(T, ask, scope(LOANS)))[0].text
    assert "Rows matched: 0 of 4." in none and "|" not in none


@live
async def test_ac_tsq_03_casts_never_touch_another_table(w: World) -> None:
    """Both tables use key c1; in the second it holds text that is not a number."""
    await w.index(w.put("| Item | Cost |\n|---|---|\n| pen | 5 |\n| ink | 7 |").document_id)
    await w.index(w.put("| Item | Note |\n|---|---|\n| pen | blue |\n| ink | red |").document_id)
    svc, _ = w.service(
        {
            "filters": [{"column": "Cost", "op": "gt", "values": ["1"]}],
            "aggregates": [{"fn": "sum", "column": "Cost"}],
        }
    )
    (hit,) = await svc.answer(T, "total cost of the items", scope(LOANS))
    assert "| 12 |" in hit.text


@live
async def test_ac_tsq_04_sql_in_a_value_is_only_a_value(w: World) -> None:
    await w.index(w.put().document_id)
    attack = "West' OR '1'='1"
    svc, _ = w.service(
        {"filters": [{"column": "Region", "op": "eq", "values": [attack]}]},
        {"filters": [{"column": "Region", "op": "contains", "values": ["%"]}]},
    )
    for _ in range(2):
        (hit,) = await svc.answer(T, "west'); DROP TABLE data_tables; --", scope(LOANS))
        assert "Rows matched: 0 of 4." in hit.text
    assert await w.count("data_tables") == 1


@live
async def test_fr_tsq_11_one_repair_then_no_evidence(w: World) -> None:
    await w.index(w.put().document_id)
    bad = {"aggregates": [{"fn": "sum", "column": "Personal loan"}]}
    good = {"aggregates": [{"fn": "sum", "column": "Home loan"}]}
    svc, llm = w.service(bad, good)
    assert len(await svc.answer(T, "home loan total", scope(LOANS))) == 1
    assert "does not exist" in str(llm.calls[1])
    svc, llm = w.service(bad, bad, good)
    assert await svc.answer(T, "home loan total", scope(LOANS)) == []
    assert len(llm.calls) == 2


@live
async def test_ac_tsq_05_tenant_department_and_classification(w: World) -> None:
    ap = w.put(classification=Classification.CONFIDENTIAL)
    await w.index(ap.document_id)
    plan = {"aggregates": [{"fn": "count"}]}
    secret = scope(LOANS, up_to=Classification.CONFIDENTIAL)
    svc, llm = w.service(*[plan] * 5)
    q = "home loan by region"
    assert await svc.answer(uuid.uuid4(), q, secret) == []
    assert await svc.answer(T, q, scope(HR, up_to=Classification.CONFIDENTIAL)) == []
    assert await svc.answer(T, q, scope(LOANS)) == []
    assert await svc.answer(T, q, scope()) == []
    assert llm.calls == []  # nothing about the table reached the LLM either
    assert len(await svc.answer(T, q, secret)) == 1

    # Re-tagged, deleted or replaced, and the job has not run: the stored copy is not used.
    w.put(doc=ap.document_id, version_id=ap.version_id, department_ids=[HR])
    assert await svc.answer(T, q, secret) == []
    w.put(doc=ap.document_id, version=2)
    assert await svc.answer(T, q, secret) == []


@live
async def test_br_tsq_01_a_document_moved_during_the_plan_call_gives_nothing(w: World) -> None:
    ap = w.put()
    await w.index(ap.document_id)
    svc, llm = w.service({"aggregates": [{"fn": "count"}]})
    original: Callable[..., Awaitable[Any]] = llm.complete_json

    async def move_then_answer(*args: Any, **kw: Any) -> Any:
        w.reader.delete(T, ap.document_id)
        return await original(*args, **kw)

    llm.complete_json = move_then_answer  # type: ignore[method-assign]
    assert await svc.answer(T, "home loan by region", scope(LOANS)) == []


@live
async def test_br_tsq_01_tables_replaced_or_retagged_during_the_plan_call(w: World) -> None:
    ap = w.put()
    await w.index(ap.document_id)
    svc, llm = w.service(*[{"aggregates": [{"fn": "count"}]}] * 2)
    original: Callable[..., Awaitable[Any]] = llm.complete_json
    calls = 0

    async def change_then_answer(*args: Any, **kw: Any) -> Any:
        nonlocal calls
        calls += 1
        if calls == 1:  # a re-tag that still allows the caller
            w.put(doc=ap.document_id, version_id=ap.version_id, department_ids=[LOANS, HR])
            assert await w.index(ap.document_id) == "retagged"
        else:  # the same version stored again under new table ids
            async with w.sessions() as s:
                await s.execute(text("UPDATE table_index_state SET extractor_version = 0"))
                await s.commit()
            assert await w.index(ap.document_id) == "indexed"
        return await original(*args, **kw)

    llm.complete_json = change_then_answer  # type: ignore[method-assign]
    (hit,) = await svc.answer(T, "home loan by region", scope(LOANS))
    assert "| 4 |" in hit.text
    assert await svc.answer(T, "home loan by region", scope(LOANS)) == []  # not "0 rows match"


@live
async def test_ac_tsq_08_the_query_transaction_is_read_only_and_timed(w: World) -> None:
    await w.index(w.put().document_id)
    from app.modules.tables.planning import TablePlan, check_plan

    async with w.sessions() as s:
        repo = SqlTablesRepository(s)
        (table,) = await repo.candidates(T, ["region"], scope(LOANS), 5)
        await s.rollback()
        plan = check_plan(TablePlan(table=1), [table], 50)
        assert plan is not None
        assert await repo.run(plan, 200) is not None
        with pytest.raises(DBAPIError, match="read-only"):
            await s.execute(text("DELETE FROM data_tables"))
        await s.rollback()
        await repo.run(plan, 200)
        with pytest.raises(DBAPIError, match="statement timeout"):
            await s.execute(text("SELECT pg_sleep(2)"))
        await s.rollback()
        assert await s.scalar(text("SHOW statement_timeout")) == "0"
