"""AC-CHK-01/02/03/06 end to end through the public API: upload each format over HTTP
(Postgres, MinIO), jobs travel through real Redis under their real job ids and run as the
worker runs them (ClamAV, Docling, Presidio, `ArqIndexNotifier`), index into real Qdrant with
real FastEmbed bm25. Only the OpenAI embedder is replaced (external port, no paid API in CI)."""

import asyncio
import uuid
from collections.abc import Awaitable, Callable, Iterator
from typing import Any, cast

import pytest
import tiktoken
from arq import ArqRedis, create_pool
from arq.connections import RedisSettings
from arq.jobs import deserialize_job
from fastapi.testclient import TestClient
from qdrant_client import models as qm

from alembic import command
from app import main
from app.core import queue as queue_mod
from app.core.config import load_settings
from app.modules.chunking import jobs as chunking_jobs
from app.modules.chunking.service import (
    INDEX_JOB,
    RETAG_JOB,
    UNINDEX_JOB,
    ArqIndexNotifier,
    index_job_id,
    unindex_job_id,
)
from app.modules.chunking.vectorstore import DENSE, SPARSE, QdrantStore
from app.modules.ingestion import jobs
from app.modules.ingestion.service import INGEST_JOB
from tests.integration.access_live import departments, tag_uploads
from tests.integration.test_auth_schema_live import CFG, _run
from tests.integration.test_ingestion_e2e_live import FORMATS
from tests.integration.test_ingestion_pipeline_live import FIXTURES
from tests.unit.chunking_fakes import FakeEmbedder

pytestmark = pytest.mark.integration

EMAIL, PASSWORD = "admin@example.com", "initial-admin-pass"  # test-only
ENC = tiktoken.get_encoding("cl100k_base")
PAGED = {"sample.pdf", "scanned.pdf"}
JOBS: dict[str, Callable[..., Awaitable[Any]]] = {
    INGEST_JOB: jobs.ingest_version,
    INDEX_JOB: chunking_jobs.index_job,
    UNINDEX_JOB: chunking_jobs.unindex_job,
    RETAG_JOB: chunking_jobs.retag_job,
}


class _ContextLLM:
    model = "fake-context"

    async def complete(self, messages: Any, max_tokens: int | None = None) -> str:
        return "Context for a sample document chunk."

    async def aclose(self) -> None:
        return None


class Worker:
    """Worker resources wired as `app.worker.startup` wires them, on one event loop, with a
    test Qdrant collection and the fake embedder."""

    def __init__(self) -> None:
        self.loop = asyncio.new_event_loop()
        self.settings = load_settings().model_copy(
            update={"qdrant_collection": f"test_e2e_{uuid.uuid4().hex[:8]}", "embed_dim": 8}
        )
        self.ctx: dict[str, Any] = {}
        # Isolated queue so a running dev worker cannot take the test's jobs.
        self.queue = f"test:{uuid.uuid4()}"
        self.queues = (self.queue, f"{self.queue}:index", f"{self.queue}:graph")
        self.dept = uuid.uuid4()  # the department uploads go to; set by the fixture
        self.run(self._start())

    def run[T](self, coro: Awaitable[T]) -> T:
        return self.loop.run_until_complete(coro)

    async def _start(self) -> None:
        ctx = self.ctx
        ctx["redis"] = await create_pool(RedisSettings.from_dsn(self.settings.redis_url))
        ctx["redis"].default_queue_name = self.queue
        await jobs.ingest_startup(ctx, self.settings)
        await chunking_jobs.chunking_startup(ctx, self.settings)
        ctx["index_notifier"] = ArqIndexNotifier(lambda: chunking_jobs._redis(ctx))
        ctx["embedder"] = FakeEmbedder(dim=8)
        ctx["context_llm"] = _ContextLLM()  # FR-CK2-06: LLM is an external port, faked here

    @property
    def store(self) -> QdrantStore:
        store: QdrantStore = self.ctx["chunk_store"]
        return store

    def job(self, job_id: str) -> Any:
        """Take the queued job `job_id` off Redis and run it; fails if it was not queued."""
        return self.run(self._job(job_id))

    def queued(self, prefix: str) -> str:
        """Id of the one queued job whose id starts with `prefix`."""
        redis = self.ctx["redis"]
        ids = [i.decode() for q in self.queues for i in self.run(redis.zrange(q, 0, -1))]
        (found,) = [i for i in ids if i.startswith(prefix)]
        return str(found)

    async def _job(self, job_id: str) -> Any:
        redis: ArqRedis = self.ctx["redis"]
        raw = await redis.get(f"arq:job:{job_id}")
        assert isinstance(raw, bytes), f"{job_id} not queued"
        job = deserialize_job(raw)
        await redis.delete(f"arq:job:{job_id}")
        for queue in self.queues:
            await redis.zrem(queue, job_id)
        return await JOBS[job.function](self.ctx, *job.args)

    def close(self) -> None:
        async def stop() -> None:
            for name in await self.store._collections():
                await self.store._c.delete_collection(name)
            await self.store._c.delete_collection(self.settings.qdrant_collection)  # legacy
            await chunking_jobs.chunking_shutdown(self.ctx)
            await jobs.ingest_shutdown(self.ctx)
            redis: ArqRedis = self.ctx["redis"]
            for queue in self.queues:
                for job_id in cast(list[bytes], await redis.zrange(queue, 0, -1)):
                    await redis.delete(b"arq:job:" + job_id)
                await redis.delete(queue)
            await redis.aclose()

        self.run(stop())
        self.loop.close()


@pytest.fixture
def stack(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[TestClient, Worker]]:
    command.downgrade(CFG, "base")
    command.upgrade(CFG, "head")
    monkeypatch.setenv("ADMIN_EMAIL", EMAIL)
    monkeypatch.setenv("ADMIN_PASSWORD", PASSWORD)
    worker = Worker()
    real_create = queue_mod.create_queue

    async def create_isolated(settings: Any) -> Any:
        q = await real_create(settings)
        q.default_queue_name = worker.queue
        return q

    monkeypatch.setattr(queue_mod, "create_queue", create_isolated)
    try:
        with TestClient(main.app) as c:
            token = c.post("/auth/login", json={"email": EMAIL, "password": PASSWORD})
            c.headers["Authorization"] = f"Bearer {token.json()['access_token']}"
            # FR-ACC-10: the worker's throwaway store needs HR's collection too.
            worker.dept = tag_uploads(c)
            worker.run(worker.store.ensure_collection(worker.dept))
            yield c, worker
    finally:
        worker.close()
        command.downgrade(CFG, "base")


async def _points(
    store: QdrantStore, tenant: uuid.UUID, doc: uuid.UUID, dept: uuid.UUID
) -> list[dict[str, Any]]:
    res, _ = await store._c.scroll(
        store.collection(dept),
        scroll_filter=qm.Filter(
            must=[
                qm.FieldCondition(key="tenant_id", match=qm.MatchValue(value=str(tenant))),
                qm.FieldCondition(key="document_id", match=qm.MatchValue(value=str(doc))),
            ]
        ),
        limit=1000,
        with_payload=True,
    )
    return [p.payload or {} for p in res]


def test_ac_chk_01_02_03_06_ingest_to_index_end_to_end(
    stack: tuple[TestClient, Worker],
) -> None:
    client, worker = stack
    store = worker.store

    docs: dict[str, uuid.UUID] = {}
    for name in FORMATS:
        up = client.post("/documents", files={"file": (name, (FIXTURES / name).read_bytes())})
        assert up.status_code == 202, (name, up.text)
        docs[name] = uuid.UUID(up.json()["document_id"])
        vid = uuid.UUID(up.json()["version_id"])
        assert worker.job(jobs.job_id(vid)) == "ready", name
    tenant = uuid.UUID(
        str(_run("SELECT tenant_id FROM documents WHERE id = :d", {"d": docs["sample.txt"]})[0][0])
    )

    for name, doc in docs.items():
        # FR-CHK-01: activation queued the per-document index job on Redis.
        assert worker.job(index_job_id(doc)) == "indexed", name
        pts = worker.run(_points(store, tenant, doc, worker.dept))
        detail = client.get(f"/documents/{doc}").json()
        assert detail["index_status"] == "indexed", name
        assert detail["indexed_version"] == 1, name
        assert detail["chunk_count"] == len(pts) > 0, name
        assert all(len(ENC.encode(p["text"])) <= 512 for p in pts), name
        assert all(isinstance(p["section"], list) for p in pts), name
        # AC-CK2-05; a spreadsheet gets its heading path without an LLM call (FR-CK2-11).
        context = name if name.endswith(".xlsx") else "Context for"
        assert all(p["context"].startswith(context) for p in pts), name
        assert {p["filename"] for p in pts} == {name}
        if name in PAGED:
            assert all(p["page_start"] and p["page_end"] for p in pts), name

    # AC-CHK-06: chunks carry the owner tenant; another tenant's filter sees none.
    other = uuid.uuid4()
    for doc in docs.values():
        assert worker.run(store.count(other, doc)) == 0
        assert {p["tenant_id"] for p in worker.run(_points(store, tenant, doc, worker.dept))} == {
            str(tenant)
        }

    # AC-CHK-02: a new version replaces the old one, never zero chunks in between.
    doc = docs["sample.txt"]
    old = {p["version_id"] for p in worker.run(_points(store, tenant, doc, worker.dept))}
    seen: list[int] = []
    orig = store.delete_other_versions

    async def spy(*a: Any, **k: Any) -> None:
        seen.append(await store.count(tenant, doc))
        await orig(*a, **k)
        seen.append(await store.count(tenant, doc))

    store.delete_other_versions = spy  # type: ignore[method-assign]
    v2 = client.post(
        f"/documents/{doc}/versions",
        files={"file": ("sample.txt", b"Version two of the sample text about invoices.\n")},
    )
    assert v2.status_code == 202, v2.text
    assert worker.job(jobs.job_id(uuid.UUID(v2.json()["version_id"]))) == "ready"
    assert worker.job(index_job_id(doc)) == "indexed"
    assert seen and all(n > 0 for n in seen)
    new = {p["version_id"] for p in worker.run(_points(store, tenant, doc, worker.dept))}
    assert len(new) == 1 and new != old
    assert client.get(f"/documents/{doc}").json()["indexed_version"] == 2

    # AC-CHK-03: deleting through the API queues unindex, which removes every chunk.
    assert client.delete(f"/documents/{doc}").status_code == 204
    assert worker.job(unindex_job_id(doc)) == "removed"
    assert worker.run(store.count(tenant, doc)) == 0
    assert _run("SELECT 1 FROM chunk_index_state WHERE document_id = :d", {"d": doc}) == []


def test_ac_acc_07_ac_acc_08_retag_and_legacy_migration_end_to_end(
    stack: tuple[TestClient, Worker],
) -> None:
    """PATCH access -> queued job -> Qdrant, then the legacy migration job over the real
    reader: both move stored vectors and never embed again."""
    client, worker = stack
    store, hr = worker.store, worker.dept
    pay = departments(client)["payments"]
    worker.run(store.ensure_collection(pay))

    up = client.post("/documents", files={"file": ("sample.txt", b"Invoices are due in 30 days.")})
    doc = uuid.UUID(up.json()["document_id"])
    assert worker.job(jobs.job_id(uuid.UUID(up.json()["version_id"]))) == "ready"
    assert worker.job(index_job_id(doc)) == "indexed"
    tenant = uuid.UUID(str(_run("SELECT tenant_id FROM documents WHERE id = :d", {"d": doc})[0][0]))
    n = len(worker.run(_points(store, tenant, doc, hr)))
    embeds = len(worker.ctx["embedder"].calls)
    assert n > 0

    body = {"department_ids": [str(pay)], "classification": "confidential"}
    assert client.patch(f"/documents/{doc}/access", json=body).status_code == 200
    assert worker.job(worker.queued(f"retag:{doc}:")) == "retagged"
    assert worker.run(_points(store, tenant, doc, hr)) == []
    moved = worker.run(_points(store, tenant, doc, pay))
    assert len(moved) == n and {p["classification"] for p in moved} == {"confidential"}

    async def back_to_legacy() -> None:
        # The layout before spec 013: the document's points in the one `chunks` collection.
        records = await store._scroll(store.collection(pay), None, with_vectors=True)
        await store._c.create_collection(
            store._prefix,
            vectors_config={DENSE: qm.VectorParams(size=8, distance=qm.Distance.COSINE)},
            sparse_vectors_config={SPARSE: qm.SparseVectorParams(modifier=qm.Modifier.IDF)},
        )
        await store._copy(records, store._prefix)
        await store._c.delete_collection(store.collection(pay))
        await store.ensure_collection(pay)

    worker.run(back_to_legacy())
    assert worker.run(_points(store, tenant, doc, pay)) == []
    result = worker.run(chunking_jobs.migrate_legacy_job(worker.ctx))
    assert result == {"copied": n, "skipped": 0, "legacy": n}
    # Routed by the document's tags now (Payments), not blindly to Unassigned.
    assert len(worker.run(_points(store, tenant, doc, pay))) == n
    assert len(worker.ctx["embedder"].calls) == embeds

    # A deleted document is removed from the old collection too and is never copied back.
    assert client.delete(f"/documents/{doc}").status_code == 204
    assert worker.job(unindex_job_id(doc)) == "removed"
    assert worker.run(chunking_jobs.migrate_legacy_job(worker.ctx)) == {
        "copied": 0,
        "skipped": 0,
        "legacy": 0,
    }
    assert worker.run(store.count(tenant, doc)) == 0
