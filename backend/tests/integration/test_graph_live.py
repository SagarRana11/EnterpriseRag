"""Spec 019 on real Neo4j and Postgres. The LLM is scripted; documents and chunks come from a
fake reader. Every world has its own random tenant and removes its nodes at the end."""

import asyncio
import json
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from arq import Retry
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings, load_settings
from app.core.db import create_engine
from app.modules.access.schemas import Classification, DepartmentKind, DepartmentOut
from app.modules.access.schemas import DepartmentStatus as Status
from app.modules.chunking.schemas import DocumentPassages, PassageText
from app.modules.graphrag.indexer import GraphDeps, index_graph
from app.modules.graphrag.jobs import graph_backfill_job, graph_department_job, graph_job
from app.modules.graphrag.repository import SqlGraphRepository
from app.modules.graphrag.service import GraphAdmin, GraphQueryService
from app.modules.graphrag.store import GraphUnavailable, Neo4jGraphStore
from app.modules.graphrag.sweep import plan_graph_sweep
from tests.integration.tables_live import FakeReader, scope
from tests.integration.test_auth_schema_live import migrated  # noqa: F401
from tests.unit.ai_fakes import FakeLLM

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("migrated")]

LOANS, HR = uuid.uuid4(), uuid.uuid4()
FIRST = datetime(2026, 1, 1, tzinfo=UTC)
CONF = Classification.CONFIDENTIAL
NOTHING = '{"entities": [], "relations": []}'
APPROVES = json.dumps(
    {
        "entities": [
            {"name": "Credit Committee", "type": "role"},
            {"name": "gold loans", "type": "product"},
        ],
        "relations": [{"source": "Credit Committee", "type": "approves", "target": "gold loans"}],
    }
)


class FakeChunks:
    def __init__(self, reader: FakeReader) -> None:
        self.reader = reader
        self.texts: dict[uuid.UUID, list[str]] = {}
        self.lagging: set[uuid.UUID] = set()
        self.at: dict[uuid.UUID, datetime] = {}

    async def indexed_at(self, tenant: uuid.UUID) -> dict[uuid.UUID, datetime]:
        return {d: self.at.get(d, FIRST) for t, d in self.reader.active if t == tenant}

    async def passages(self, tenant: uuid.UUID, doc: uuid.UUID) -> DocumentPassages | None:
        ap = self.reader.active.get((tenant, doc))
        if ap is None:
            return None
        return DocumentPassages(
            version_id=uuid.uuid4() if doc in self.lagging else ap.version_id,
            version=ap.version,
            title=ap.title,
            filename=ap.filename,
            indexed_at=self.at.get(doc, FIRST),
            passages=[
                PassageText(index=i, text=t, section=["S"], page_start=i + 1, page_end=i + 1)
                for i, t in enumerate(self.texts[doc])
            ],
        )


@dataclass
class World:
    settings: Settings
    sessions: async_sessionmaker[AsyncSession]
    store: Neo4jGraphStore
    tenant: uuid.UUID = field(default_factory=uuid.uuid4)
    reader: FakeReader = field(default_factory=FakeReader)
    llm: FakeLLM = field(default_factory=lambda: FakeLLM(json_replies=[]))

    def __post_init__(self) -> None:
        self.chunks = FakeChunks(self.reader)

    def put(self, filename: str, *texts: str, doc: uuid.UUID | None = None, **kw: Any) -> uuid.UUID:
        doc = doc or uuid.uuid4()
        ap = self.reader.put(self.tenant, doc, "x", kw.pop("version", 1))
        self.reader.active[(self.tenant, doc)] = ap.model_copy(
            update={"title": filename, "filename": filename, "department_ids": [LOANS], **kw}
        )
        if texts:
            self.chunks.texts[doc] = list(texts)
        return doc

    async def switch(self, dept: uuid.UUID, on: bool) -> None:
        async with self.sessions() as s:
            repo = SqlGraphRepository(s)
            await repo.switch(self.tenant, dept, on)
            await repo.commit()

    async def index(self, doc: uuid.UUID, *replies: str, batch: int = 20, cap: int = 400) -> str:
        self.llm = FakeLLM(json_replies=list(replies))
        async with self.sessions() as s:
            deps = GraphDeps(
                SqlGraphRepository(s), self.reader, self.chunks, self.store, self.llm, batch, cap
            )
            return await index_graph(deps, self.tenant, doc)

    def ctx(self, *replies: str) -> dict[str, Any]:
        self.llm = FakeLLM(json_replies=list(replies))
        self.queue: list[tuple[Any, ...]] = []
        queue = self.queue

        class Redis:
            async def enqueue_job(self, *a: Any, _job_id: str | None = None) -> None:
                queue.append(a)

        return {
            "graph_settings": self.settings.model_copy(update={"graph_batch_chunks": 1}),
            "graph_store": self.store,
            "graph_llm": self.llm,
            "chunk_reader": self.chunks,
            "db_engine": self.sessions.kw["bind"],
            "ingestion_reader": self.reader,
            "redis": Redis(),
        }

    async def due(self, now: datetime | None = None) -> set[uuid.UUID]:
        async with self.sessions() as s:
            plan = await plan_graph_sweep(SqlGraphRepository(s), self.reader, self.chunks, now)
        return {d for t, d in plan.documents if t == self.tenant}

    async def state(self, doc: uuid.UUID) -> Any:
        async with self.sessions() as s:
            return await SqlGraphRepository(s).state(self.tenant, doc)

    async def graph(self, dept: uuid.UUID | None = None) -> set[tuple[str, str, str]]:
        rows = await self.store._read(
            "MATCH (a:Entity {tenant_id: $t})-[r:REL]->(b) "
            "WHERE $d IS NULL OR r.department_id = $d RETURN a.name AS a, r.type AS r, b.name AS b",
            {"t": str(self.tenant), "d": str(dept) if dept else None},
        )
        return {(x["a"], x["r"], x["b"]) for x in rows}

    async def nodes(self) -> int:
        rows = await self.store._read(
            "MATCH (a:Entity {tenant_id: $t}) RETURN count(a) AS n", {"t": str(self.tenant)}
        )
        return int(rows[0]["n"])

    def query(self, store: Any = None, **kw: Any) -> GraphQueryService:
        limits = {"max_hops": 2, "max_evidence": 4, "max_relations": 60, "timeout_s": 5.0, **kw}
        return GraphQueryService(
            self.sessions, store or self.store, self.reader, self.chunks, **limits
        )


@asynccontextmanager
async def world() -> AsyncIterator[World]:
    settings = load_settings()
    engine, store = create_engine(settings), Neo4jGraphStore(settings)
    w = World(settings, async_sessionmaker(engine, expire_on_commit=False), store)
    try:
        await store.ensure_schema()
        await store._read("CALL db.awaitIndexes(20)", {})
        yield w
    finally:
        for dept in (LOANS, HR):
            await store.delete_department(w.tenant, dept)
        await store.close()
        await engine.dispose()


def live(fn: Callable[[World], Awaitable[None]]) -> Callable[[], None]:
    def test() -> None:
        async def go() -> None:
            async with world() as w:
                await fn(w)

        asyncio.run(go())

    test.__name__, test.__doc__ = fn.__name__, fn.__doc__
    return test


async def ask(w: World, question: str, *depts: uuid.UUID, **kw: Any) -> list[str]:
    hits = await w.query().answer(w.tenant, question, scope(*(depts or (LOANS,)), **kw))
    return [f"{h.citation.filename}\n{h.text}" for h in hits]


@live
async def test_ac_grf_02_off_does_nothing_and_turning_off_leaves_no_node(w: World) -> None:
    doc = w.put("LC-POL-001_Credit.docx", "The Credit Committee approves gold loans.")
    assert await w.index(doc, APPROVES) == "off"
    assert w.llm.calls == [] and await w.graph() == set()

    await w.switch(LOANS, True)
    assert await w.index(doc, APPROVES) == "indexed"
    assert await w.graph() == {
        ("LC-POL-001", "titled", "Credit"),
        ("Credit Committee", "approves", "gold loans"),
        ("LC-POL-001", "mentions", "Credit Committee"),
        ("LC-POL-001", "mentions", "gold loans"),
    }

    await w.switch(LOANS, False)
    assert await graph_department_job(w.ctx(), str(w.tenant), str(LOANS)) == "cleared"
    assert await w.nodes() == 0
    assert await w.state(doc) is None
    async with w.sessions() as s:
        assert (await plan_graph_sweep(SqlGraphRepository(s), w.reader, w.chunks)).departments == []

    await w.switch(LOANS, True)
    assert await w.index(doc) == "indexed"  # from the cache
    assert w.llm.calls == [] and len(await w.graph()) == 4


@live
async def test_ac_grf_03_batches_continue_from_the_cache(w: World) -> None:
    await w.switch(LOANS, True)
    doc = w.put("a.md", *[f"Text number {i}." for i in range(5)])
    assert await w.index(doc, NOTHING, NOTHING, batch=2) == "more"
    state = await w.state(doc)
    assert (state.status, state.chunks_done, state.chunks_total) == ("pending", 2, 5)

    # The model goes away in the middle of the second batch: finished chunks are kept.
    calls = 0
    real: Callable[..., Awaitable[Any]] = FakeLLM.complete_json

    async def one_then_down(self: Any, *a: Any, **k: Any) -> Any:
        nonlocal calls
        calls += 1
        self.fail = calls == 2
        return await real(self, *a, **k)

    FakeLLM.complete_json = one_then_down  # type: ignore[method-assign]
    try:
        assert await w.index(doc, NOTHING, batch=2) == "retry"
    finally:
        FakeLLM.complete_json = real  # type: ignore[assignment,method-assign]
    assert (await w.state(doc)).error == "extraction model unavailable"
    assert await w.index(doc, NOTHING, NOTHING, batch=2) == "indexed"
    assert len(w.llm.calls) == 2
    assert await w.index(doc) == "current"


@live
async def test_fr_grf_03_bad_answers_are_counted_and_a_broken_model_fails(w: World) -> None:
    await w.switch(LOANS, True)
    one = w.put("a.md", "One.", "Two LC-POL-009.")
    assert await w.index(one, "not json", "not json") == "indexed"
    assert (await w.state(one)).chunks_failed == 2
    assert ("a", "references", "LC-POL-009") in await w.graph()  # codes need no LLM
    many = w.put("b.md", *[f"Text {i}." for i in range(4)])
    outcomes = [await w.index(many, *["not json"] * 4) for _ in range(3)]
    assert outcomes == ["retry", "retry", "failed"]
    capped = w.put("c.md", *[f"Text {i}." for i in range(4)])
    assert await w.index(capped, NOTHING, NOTHING, cap=2) == "indexed"
    assert (await w.state(capped)).chunks_skipped == 2


@live
async def test_ac_grf_04_ac_grf_05_two_hops_through_codes_and_titles(w: World) -> None:
    await w.switch(LOANS, True)
    policy = w.put("LC-POL-009_Collateral_Valuation_Policy.pdf", "Valuers are empanelled.")
    credit = w.put("LC-POL-001_Retail_Credit_Policy.docx", "Property is valued under LC-POL-009.")
    sop = w.put("LC-SOP-011_Restructuring.docx", "Limits follow LC-POL-001.", "Unrelated text.")
    for doc in (policy, credit, sop):
        await w.index(doc)
    found = await ask(w, "Which documents refer to the Collateral Valuation Policy?")
    assert found[0].startswith("LC-POL-001")
    assert "LC-POL-001 (Retail Credit Policy) references LC-POL-009 (Collateral" in found[0]
    assert "Property is valued under LC-POL-009." in found[0]
    assert found[1].startswith("LC-SOP-011")  # the second hop
    assert not any("Unrelated text" in f for f in found)
    one = await w.query(max_hops=1).answer(w.tenant, "What refers to LC-POL-009?", scope(LOANS))
    assert [h.citation.filename[:10] for h in one] == ["LC-POL-001"]
    assert one[0].citation.page_start == 1 and one[0].citation.department_id == LOANS
    assert await ask(w, "How many days of annual leave?") == []
    assert await ask(w, 'name:* OR "(unbalanced ~ LC-POL-009') != []


@live
async def test_ac_grf_06_tenant_department_and_classification(w: World) -> None:
    await w.switch(LOANS, True)
    await w.switch(HR, True)
    secret = w.put("LC-MEM-001_Merger.docx", "Merger under LC-POL-009.", classification=CONF)
    staff = w.put("HR-POL-001_Staff.docx", "Staff see LC-POL-009.", department_ids=[HR])
    for doc in (secret, staff):
        await w.index(doc)
    q = "What refers to LC-POL-009?"
    assert await ask(w, q) == []
    assert await ask(w, "Tell me about the Merger") == []  # a title is not shown either
    assert [f[:10] for f in await ask(w, q, up_to=CONF)] == ["LC-MEM-001"]
    assert [f[:10] for f in await ask(w, q, HR, up_to=CONF)] == ["HR-POL-001"]
    assert await w.query().answer(uuid.uuid4(), q, scope(LOANS, HR, up_to=CONF)) == []
    assert await w.query().answer(w.tenant, q, scope()) == []
    crossing = await w.store._read(
        "MATCH (a:Entity {tenant_id: $t})-[r:REL]-(b) WHERE a.department_id <> b.department_id "
        "OR r.department_id <> a.department_id RETURN count(r) AS n",
        {"t": str(w.tenant)},
    )
    assert crossing[0]["n"] == 0  # BR-GRF-01

    # The document changed and the graph job has not run yet.
    w.put("LC-MEM-001_Merger.docx", doc=secret, department_ids=[HR], classification=CONF)
    assert await ask(w, q, up_to=CONF) == []
    w.reader.delete(w.tenant, staff)
    assert await ask(w, q, HR, up_to=CONF) == []


@live
async def test_ac_grf_07_retag_and_new_version_leave_only_current_relations(w: World) -> None:
    await w.switch(LOANS, True)
    await w.switch(HR, True)
    doc = w.put("LC-POL-001.docx", "The Credit Committee approves gold loans.")
    await w.index(doc, APPROVES)
    version = w.reader.active[(w.tenant, doc)].version_id
    w.put("LC-POL-001.docx", doc=doc, version_id=version, department_ids=[HR], classification=CONF)
    assert await w.index(doc) == "indexed"
    assert w.llm.calls == []
    assert await w.graph(LOANS) == set() and len(await w.graph(HR)) == 3
    assert await ask(w, "What does the Credit Committee approve?", HR) == []
    assert len(await ask(w, "What does the Credit Committee approve?", HR, up_to=CONF)) == 1

    w.put("LC-POL-001.docx", "Now see LC-POL-002.", doc=doc, version=2, department_ids=[HR])
    assert await w.index(doc, NOTHING) == "indexed"
    assert await w.graph() == {("LC-POL-001", "references", "LC-POL-002")}
    assert await w.nodes() == 2  # nothing left over

    w.reader.delete(w.tenant, doc)
    assert await w.index(doc) == "removed"
    assert await w.nodes() == 0
    async with w.sessions() as s:
        n = await s.scalar(
            text("SELECT count(*) FROM graph_extracts WHERE document_id = :d"), {"d": doc}
        )
        assert n == 0


@live
async def test_fr_grf_08_sweep(w: World) -> None:
    due = w.due
    a, b, c = (w.put(f"{n}.md", f"Text {n}.") for n in "abc")
    assert await due() == set()  # nothing is on
    await w.switch(LOANS, True)
    assert await due() == {a, b, c}
    for doc in (a, b, c):
        await w.index(doc, NOTHING)
    assert await due() == set()
    w.put("a.md", doc=a, version=2)
    w.reader.delete(w.tenant, b)
    w.put("c.md", doc=c, version_id=w.reader.active[(w.tenant, c)].version_id, department_ids=[HR])
    assert await due() == {a, b, c}
    w.chunks.texts[a] = ["x.", "y."]
    assert await w.index(a, NOTHING, batch=1) == "more"
    assert a in await due()  # a started document goes on
    w.chunks.lagging.add(a)
    assert await w.index(a) == "waiting"
    assert a not in await due()
    assert a in await due(datetime.now(UTC) + timedelta(minutes=11))


@live
async def test_fr_grf_03_waits_for_the_chunks_of_the_active_version(w: World) -> None:
    await w.switch(LOANS, True)
    doc = w.put("a.md", "Text.")
    w.chunks.lagging.add(doc)
    assert await w.index(doc, NOTHING) == "waiting"
    assert w.llm.calls == []


@live
async def test_br_grf_05_a_passage_that_changed_is_not_shown(w: World) -> None:
    await w.switch(LOANS, True)
    doc = w.put("LC-POL-001.docx", "Now see LC-POL-002.")
    await w.index(doc, NOTHING)
    assert len(await ask(w, "What refers to LC-POL-002?")) == 1
    w.chunks.texts[doc] = ["Chunked again: now see LC-POL-002."]
    assert await ask(w, "What refers to LC-POL-002?") == []


@live
async def test_nfr_grf_03_neo4j_down_raises_for_the_agent_and_retries_in_the_job(
    w: World,
) -> None:
    await w.switch(LOANS, True)
    doc = w.put("a.md", "See LC-POL-002.")
    down = Neo4jGraphStore(w.settings.model_copy(update={"neo4j_url": "bolt://127.0.0.1:1"}))
    try:
        with pytest.raises((GraphUnavailable, TimeoutError)):
            await w.query(down).answer(w.tenant, "What refers to LC-POL-002?", scope(LOANS))
        real, w.store = w.store, down
        assert await w.index(doc, NOTHING) == "retry"
        w.store = real
        assert await w.index(doc) == "indexed"
        assert w.llm.calls == []  # the extraction was kept
    finally:
        await down.close()


@live
async def test_fr_grf_01_admin_list_and_switch(w: World) -> None:
    class Queue:
        jobs: list[tuple[Any, ...]] = []  # noqa: RUF012

        async def enqueue_job(self, *a: Any, _job_id: str | None = None) -> None:
            self.jobs.append(a)

    async def get() -> Queue:
        return Queue()

    def dept(i: uuid.UUID, name: str) -> DepartmentOut:
        kind = DepartmentKind.NORMAL
        return DepartmentOut(id=i, slug=name, name=name, kind=kind, status=Status.ACTIVE)

    depts = [dept(LOANS, "loans"), dept(HR, "hr")]
    doc = w.put("a.md", "Text.")
    admin = GraphAdmin(w.sessions, w.reader, get)
    assert [d.enabled for d in await admin.list(w.tenant, depts)] == [False, False]
    out = await admin.switch(w.tenant, LOANS, True, depts)
    assert (out.enabled, out.documents, out.indexed) == (True, 1, 0)
    assert Queue.jobs == [("graph_department", str(w.tenant), str(LOANS))]
    await w.index(doc, NOTHING)
    assert (await admin.list(w.tenant, depts))[0].indexed == 1

    await admin.drop(HR)  # purge of a department that never had a graph
    assert len(Queue.jobs) == 1
    await admin.drop(LOANS)
    assert len(Queue.jobs) == 2 and not (await admin.list(w.tenant, depts))[0].enabled


@live
async def test_br_grf_02_a_title_of_a_document_the_caller_lost_is_not_shown(w: World) -> None:
    """The passage is readable; the name beside the code comes from another document."""
    await w.switch(LOANS, True)
    secret = w.put("LC-POL-009_Project_Falcon.docx", "Text.")
    citing = w.put("LC-POL-001_Credit.docx", "See LC-POL-009.")
    for doc in (secret, citing):
        await w.index(doc, NOTHING)
    q = "What refers to LC-POL-009?"
    assert "Project Falcon" in str(await ask(w, q))
    version = w.reader.active[(w.tenant, secret)].version_id
    w.put("LC-POL-009_Project_Falcon.docx", doc=secret, version_id=version, classification=CONF)
    found = await ask(w, q)
    assert len(found) == 1 and "Falcon" not in str(found)
    w.reader.delete(w.tenant, secret)
    assert "Falcon" not in str(await ask(w, q, up_to=CONF))


@live
async def test_fr_grf_08_chunks_made_again_for_the_same_version(w: World) -> None:
    await w.switch(LOANS, True)
    doc = w.put("LC-POL-001.docx", "One. See LC-POL-009.")
    await w.index(doc, NOTHING)
    w.chunks.texts[doc] = ["See LC-POL-009."]
    ctx = w.ctx(NOTHING)
    assert await graph_job(ctx, str(w.tenant), str(doc)) == "more"  # no LLM in an event job
    assert w.llm.calls == [] and w.queue == [("graph_backfill",)]
    assert await graph_backfill_job(ctx) == "indexed"
    assert len(await ask(w, "What refers to LC-POL-009?")) == 1


@live
async def test_fr_grf_08_a_failed_retag_is_repaired_later(w: World) -> None:
    await w.switch(LOANS, True)
    await w.switch(HR, True)
    doc = w.put("LC-POL-001.docx", "See LC-POL-009.")
    await w.index(doc, NOTHING)
    version = w.reader.active[(w.tenant, doc)].version_id
    w.put("LC-POL-001.docx", doc=doc, version_id=version, department_ids=[HR])
    real, w.store = (
        w.store,
        Neo4jGraphStore(w.settings.model_copy(update={"neo4j_url": "bolt://127.0.0.1:1"})),
    )
    try:
        assert [await w.index(doc) for _ in range(3)] == ["retry", "retry", "failed"]
    finally:
        await w.store.close()
        w.store = real
    assert LOANS in (await w.state(doc)).department_ids
    assert await w.due() == set()
    assert await w.due(datetime.now(UTC) + timedelta(minutes=61)) == {doc}
    assert await w.index(doc) == "indexed"
    assert await w.graph(LOANS) == set() and await w.graph(HR) != set()


@live
async def test_fr_grf_08_a_worker_lost_after_the_graph_write_leaves_nothing(w: World) -> None:
    await w.switch(LOANS, True)
    doc = w.put("LC-POL-001.docx", "See LC-POL-009.")
    real = w.store.write_document

    async def write_then_die(*args: Any) -> None:
        await real(*args)
        raise KeyboardInterrupt

    w.store.write_document = write_then_die  # type: ignore[method-assign, assignment]
    with pytest.raises(KeyboardInterrupt):
        await w.index(doc, NOTHING)
    w.store.write_document = real  # type: ignore[method-assign]
    assert await w.nodes() == 2
    w.reader.delete(w.tenant, doc)
    assert await w.index(doc) == "removed"
    assert await w.nodes() == 0


@live
async def test_fr_grf_03_the_backfill_works_batch_by_batch_and_ends(w: World) -> None:
    await w.switch(LOANS, True)
    docs = [w.put(f"{n}.md", f"One {n}.", f"Two {n}.") for n in "ab"]
    ctx = w.ctx(*[NOTHING] * 4)
    outcomes: list[str] = []
    while not outcomes or w.queue:
        w.queue.clear()
        outcomes.append(await graph_backfill_job(ctx))
    assert outcomes == ["more", "indexed", "more", "indexed", "done"]
    assert len(w.llm.calls) == 4
    # Neo4j is down while a document has to be removed: one try, no loop.
    w.reader.delete(w.tenant, docs[0])
    down = Neo4jGraphStore(w.settings.model_copy(update={"neo4j_url": "bolt://127.0.0.1:1"}))
    try:
        assert await graph_backfill_job({**ctx, "graph_store": down}) == "stuck"
    finally:
        await down.close()
    assert w.queue == []


@live
async def test_fr_grf_10_a_document_in_two_departments_counts_once(w: World) -> None:
    await w.switch(LOANS, True)
    await w.switch(HR, True)
    doc = w.put("LC-POL-001.docx", "See LC-POL-009.", department_ids=[LOANS, HR])
    await w.index(doc, NOTHING)
    (found,) = await ask(w, "What refers to LC-POL-009?", LOANS, HR)
    assert found.count("references") == 1


@live
async def test_the_graph_is_offered_only_where_it_is_on(w: World) -> None:
    assert await w.query().available(w.tenant, scope(LOANS)) is False
    await w.switch(LOANS, True)
    assert await w.query().available(w.tenant, scope(LOANS)) is True
    assert await w.query().available(w.tenant, scope(HR)) is False
    assert await ask(w, "What refers to LC-POL-009?") == []  # on, nothing written yet


@live
async def test_fr_grf_08_the_sweep_sees_new_chunks_when_the_event_was_lost(w: World) -> None:
    await w.switch(LOANS, True)
    doc = w.put("LC-POL-001.docx", "One. See LC-POL-009.")
    await w.index(doc, NOTHING)
    assert await w.due() == set()
    w.chunks.at[doc] = FIRST + timedelta(days=1)  # touched, same text
    assert await w.due() == {doc}
    assert await w.index(doc) == "current"
    assert await w.due() == set()
    w.chunks.texts[doc] = ["See LC-POL-009."]
    w.chunks.at[doc] = FIRST + timedelta(days=2)
    assert await w.due() == {doc}
    assert await w.index(doc, NOTHING) == "indexed"
    assert await w.due() == set()


@live
async def test_fr_grf_03_one_document_that_breaks_does_not_stop_the_others(w: World) -> None:
    await w.switch(LOANS, True)
    bad, good = w.put("a.md", "One."), w.put("LC-POL-001.md", "See LC-POL-009.")
    ctx = w.ctx(*[NOTHING] * 5)
    real = w.chunks.passages

    async def passages(tenant: uuid.UUID, doc: uuid.UUID) -> DocumentPassages | None:
        if doc == bad:
            raise ValueError
        return await real(tenant, doc)

    w.chunks.passages = passages  # type: ignore[method-assign]
    outcomes = [await graph_backfill_job(ctx) for _ in range(3)]
    assert sorted(outcomes) == ["done", "indexed", "retry"]
    state = await w.state(bad)
    assert (state.status, state.error) == ("pending", "graph indexing failed")
    assert (await w.state(good)).status == "indexed"


@live
async def test_fr_grf_10_a_large_document_leaves_room_for_the_second_hop(w: World) -> None:
    await w.switch(LOANS, True)
    names = [f"Item {chr(97 + i // 26)}{chr(97 + i % 26)}" for i in range(80)]
    texts = [", ".join(names[i : i + 20]) + "." for i in range(0, 80, 20)]
    many = [
        json.dumps({"entities": [{"name": n, "type": "x"} for n in names[i : i + 20]]})
        for i in range(0, 80, 20)
    ]
    large = w.put("LC-POL-009_Large.docx", *texts)
    await w.index(large, *[m[:-1] + ', "relations": []}' for m in many])
    for name, body in [("LC-POL-001", "See LC-POL-009."), ("LC-SOP-011", "See LC-POL-001.")]:
        await w.index(w.put(f"{name}.docx", body), NOTHING)
    q = w.query(max_evidence=10)
    hits = await q.answer(w.tenant, "What does a change in LC-POL-009 affect?", scope(LOANS))
    assert "LC-SOP-011 references LC-POL-001" in " ".join(h.text for h in hits)


@live
async def test_fr_grf_02_turned_on_again_while_it_is_being_cleared(w: World) -> None:
    await w.switch(LOANS, True)
    doc = w.put("LC-POL-001.docx", "See LC-POL-009.")
    await w.index(doc, NOTHING)
    await w.switch(LOANS, False)
    ctx, real, calls = w.ctx(), w.store.delete_department, 0

    async def delete(tenant: uuid.UUID, dept: uuid.UUID) -> None:
        nonlocal calls
        calls += 1
        if calls == 2:
            await w.switch(LOANS, True)
            assert await w.index(doc) == "indexed"
        await real(tenant, dept)

    w.store.delete_department = delete  # type: ignore[method-assign, assignment]
    assert await graph_department_job(ctx, str(w.tenant), str(LOANS)) == "queued"
    w.store.delete_department = real  # type: ignore[method-assign]
    assert w.queue == [("graph_backfill",)] and await w.due() == {doc}
    assert await w.index(doc) == "indexed"
    assert await w.nodes() == 2


@live
async def test_fr_grf_08_no_usable_answer_leaves_no_older_relations(w: World) -> None:
    await w.switch(LOANS, True)
    doc = w.put("LC-POL-001.docx", "See LC-POL-009.")
    await w.index(doc, NOTHING)
    w.put("LC-POL-001.docx", "One.", "Two.", "Three.", doc=doc)
    outcomes = [await w.index(doc, *["not json"] * 3) for _ in range(3)]
    assert outcomes == ["retry", "retry", "failed"]
    assert await w.nodes() == 0
    assert await w.due(datetime.now(UTC) + timedelta(days=30)) == set()


@live
async def test_fr_grf_10_a_repeated_relation_does_not_hide_the_second_hop(w: World) -> None:
    await w.switch(LOANS, True)
    many = w.put("LC-POL-001.docx", *[f"Part {i}. See LC-POL-009." for i in range(35)])
    await w.index(many, *[NOTHING] * 35, batch=40)
    for i in range(4):
        await w.index(w.put(f"LC-SOP-01{i}.docx", "See LC-POL-001."), NOTHING)
    q = w.query(max_evidence=10, max_relations=20)
    hits = await q.answer(w.tenant, "What does a change in LC-POL-009 affect?", scope(LOANS))
    text = " ".join(h.text for h in hits)
    assert all(f"LC-SOP-01{i} references LC-POL-001" in text for i in range(4))


@live
async def test_fr_grf_02_a_clear_that_stops_halfway_then_on_again(w: World) -> None:
    await w.switch(LOANS, True)
    doc = w.put("LC-POL-001.docx", "See LC-POL-009.")
    await w.index(doc, NOTHING)
    await w.switch(LOANS, False)
    real = w.store.delete_department

    async def delete_then_fail(tenant: uuid.UUID, dept: uuid.UUID) -> None:
        await real(tenant, dept)
        raise GraphUnavailable

    w.store.delete_department = delete_then_fail  # type: ignore[method-assign, assignment]
    with pytest.raises(Retry):
        await graph_department_job(w.ctx(), str(w.tenant), str(LOANS))
    w.store.delete_department = real  # type: ignore[method-assign]
    await w.switch(LOANS, True)
    assert await w.due() == {doc}
    assert await w.index(doc) == "indexed"
    assert await w.nodes() == 2
