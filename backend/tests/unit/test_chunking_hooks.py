"""FR-CHK-01/02/11, BR-CHK-01..03, AC-CHK-08: ingestion index events and the sweep plan."""

import dataclasses
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from app.modules.access.schemas import Classification
from app.modules.chunking.indexer import CHUNKER_VERSION
from app.modules.chunking.models import ChunkIndexState
from app.modules.chunking.schemas import IndexStatus
from app.modules.chunking.service import (
    INDEX_JOB,
    UNINDEX_JOB,
    ArqIndexNotifier,
    index_job_id,
    request_legacy_migration,
    unindex_job_id,
)
from app.modules.chunking.sweep import plan_sweep
from app.modules.ingestion import service
from app.modules.ingestion.models import VersionStatus
from app.modules.ingestion.pipeline import process_version
from app.modules.ingestion.schemas import DocumentAccess, ReadyVersionRef
from tests.unit.auth_fakes import TENANT, sync
from tests.unit.chunking_fakes import FakeChunkRepo, FakeNotifier
from tests.unit.test_ingestion_pipeline import ADMIN, INJECTION, Env


def _env(fail: bool = False) -> tuple[Env, FakeNotifier]:
    env, n = Env(), FakeNotifier(fail=fail)
    env.deps = dataclasses.replace(env.deps, notifier=n)
    return env, n


@sync
async def test_fr_chk_01_activation_sends_index_event() -> None:
    env, n = _env()
    doc, v1 = await env.upload(b"one")
    assert await process_version(env.deps, v1) == VersionStatus.READY
    assert n.events == [("activated", TENANT, doc)]


@sync
async def test_br_chk_03_quarantined_sends_nothing_then_approve_sends() -> None:
    env, n = _env()
    doc, v1 = await env.upload(b"one")
    await process_version(env.deps, v1)
    v2 = await env.new_version(doc, b"two")
    env.parser.result = INJECTION
    assert await process_version(env.deps, v2) == VersionStatus.QUARANTINED
    assert len(n.events) == 1
    await service.decide_quarantine(env.repo, env.store, ADMIN, doc, v2, True, n)
    assert n.events[-1] == ("activated", TENANT, doc) and len(n.events) == 2


@sync
async def test_br_chk_03_reject_sends_nothing() -> None:
    env, n = _env()
    doc, v1 = await env.upload(b"one")
    await process_version(env.deps, v1)
    v2 = await env.new_version(doc, b"two")
    env.parser.result = INJECTION
    await process_version(env.deps, v2)
    await service.decide_quarantine(env.repo, env.store, ADMIN, doc, v2, False, n)
    assert len(n.events) == 1


@sync
async def test_fr_chk_02_delete_sends_unindex_event() -> None:
    env, n = _env()
    doc, _ = await env.upload(b"one")
    await service.delete_document(env.repo, ADMIN, doc, n)
    assert n.events == [("deleted", TENANT, doc)]


@sync
async def test_fr_chk_01_notifier_failure_does_not_fail_ingestion() -> None:
    env, n = _env(fail=True)
    doc, v1 = await env.upload(b"one")
    assert await process_version(env.deps, v1) == VersionStatus.READY
    assert env.active(doc) == v1
    await service.delete_document(env.repo, ADMIN, doc, n)  # no raise


class _Queue:
    def __init__(self) -> None:
        self.jobs: list[tuple[str, tuple[Any, ...], str | None]] = []
        self.queues: set[str | None] = set()

    async def enqueue_job(
        self,
        function: str,
        *args: Any,
        _job_id: str | None = None,
        _queue_name: str | None = None,
    ) -> Any:
        self.jobs.append((function, args, _job_id))
        self.queues.add(_queue_name)


@sync
async def test_fr_chk_01_arq_notifier_job_ids() -> None:
    q = _Queue()

    async def get() -> _Queue:
        return q

    n = ArqIndexNotifier(get)
    doc = uuid.uuid4()
    await n.document_activated(TENANT, doc)
    await n.document_deleted(TENANT, doc)
    assert q.jobs == [
        (INDEX_JOB, (str(TENANT), str(doc)), index_job_id(doc)),
        (UNINDEX_JOB, (str(TENANT), str(doc)), unindex_job_id(doc)),
    ]
    await n.document_retagged(TENANT, doc)
    await request_legacy_migration(q)
    assert q.queues == {"arq:queue:index"}  # FR-CHK-19: never behind parse jobs


# --- sweep (FR-CHK-11, AC-CHK-08) ---

NOW = datetime(2026, 12, 9, 12, tzinfo=UTC)


class _Lister:
    def __init__(self, active: dict[uuid.UUID, dict[uuid.UUID, uuid.UUID]]) -> None:
        self.active = active

    async def list_ready_versions(
        self, tenant_id: uuid.UUID, after: tuple[datetime, uuid.UUID] | None, limit: int = 500
    ) -> list[ReadyVersionRef]:
        rows = sorted(self.active.get(tenant_id, {}).items())
        refs = [
            ReadyVersionRef(document_id=d, version_id=v, version=1, changed_at=NOW) for d, v in rows
        ]
        start = (
            0
            if after is None
            else next(i for i, r in enumerate(refs) if r.document_id == after[1]) + 1
        )
        return refs[start : start + limit]


def _st(
    tenant: uuid.UUID,
    doc: uuid.UUID,
    status: IndexStatus,
    indexed: uuid.UUID | None = None,
    target: uuid.UUID | None = None,
    age: timedelta = timedelta(minutes=1),
    chunker_version: int = CHUNKER_VERSION,
) -> ChunkIndexState:
    return ChunkIndexState(
        document_id=doc,
        tenant_id=tenant,
        status=status,
        indexed_version_id=indexed,
        target_version_id=target,
        chunk_count=0,
        attempts=0,
        updated_at=NOW - age,
        chunker_version=chunker_version,
    )


@sync
async def test_ac_chk_08_sweep_plan() -> None:
    other = uuid.uuid4()
    d = {
        k: uuid.uuid4()
        for k in (
            "missed",
            "current",
            "old_chunker",
            "failed_old_chunker",
            "outdated",
            "stuck",
            "busy",
            "failed_same",
            "failed_new",
            "gone",
            "other_t",
        )
    }
    v = {k: uuid.uuid4() for k in d}
    old = uuid.uuid4()
    repo = FakeChunkRepo()
    for st in (
        _st(TENANT, d["current"], IndexStatus.INDEXED, v["current"]),
        _st(TENANT, d["old_chunker"], IndexStatus.INDEXED, v["old_chunker"], chunker_version=1),
        _st(
            TENANT,
            d["failed_old_chunker"],
            IndexStatus.FAILED,
            v["failed_old_chunker"],
            v["failed_old_chunker"],
            chunker_version=1,
        ),
        _st(TENANT, d["outdated"], IndexStatus.INDEXED, old),
        _st(TENANT, d["stuck"], IndexStatus.INDEXING, old, v["stuck"], timedelta(hours=2)),
        _st(TENANT, d["busy"], IndexStatus.PENDING, old, v["busy"]),
        _st(TENANT, d["failed_same"], IndexStatus.FAILED, old, v["failed_same"]),
        _st(TENANT, d["failed_new"], IndexStatus.FAILED, old, old),
        _st(TENANT, d["gone"], IndexStatus.INDEXED, old),
        _st(other, d["other_t"], IndexStatus.INDEXED, old),  # tenant only known from states
    ):
        await repo.add(st)
    live = {k: v[k] for k in d if k not in ("gone", "other_t")}
    lister = _Lister({TENANT: {d[k]: live[k] for k in live}, other: {}})
    plan = await plan_sweep(repo, lister, TENANT, now=NOW)
    assert set(plan.index) == {
        (TENANT, d[k]) for k in ("missed", "old_chunker", "outdated", "stuck", "failed_new")
    }
    assert set(plan.unindex) == {(TENANT, d["gone"]), (other, d["other_t"])}


@sync
async def test_fr_chk_11_sweep_pages_through_ready_versions() -> None:
    docs = {uuid.uuid4(): uuid.uuid4() for _ in range(1203)}
    plan = await plan_sweep(FakeChunkRepo(), _Lister({TENANT: docs}), TENANT, now=NOW)
    assert len(plan.index) == 1203


@sync
async def test_fr_acc_15_access_change_sends_retag_and_a_failed_send_is_reported() -> None:
    env, n = _env()
    doc, _ = await env.upload(b"one")
    other = uuid.uuid4()
    new = DocumentAccess(department_ids=[other, other], classification=Classification.CONFIDENTIAL)
    out = await service.update_access(env.repo, ADMIN, doc, new, n)
    assert out == new and n.events[-1] == ("retagged", TENANT, doc)
    stored = env.repo.documents[doc]
    assert (stored.department_ids, stored.classification) == ([other], "confidential")
    # The chunks have not moved: the caller must hear about it, the saved tags stay.
    with pytest.raises(service.RetagNotQueued):
        await service.update_access(env.repo, ADMIN, doc, new, FakeNotifier(fail=True))
    with pytest.raises(service.NotFoundError):
        await service.update_access(env.repo, ADMIN, uuid.uuid4(), new, n)
