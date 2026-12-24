"""FR-ING-03, FR-ING-05, BR-ING-02, BR-ING-04, AC-ING-06, AC-ING-11: ingestion service with
in-memory fakes."""

import io
import logging
import uuid

import pytest

from app.modules.auth.schemas import CurrentUser
from app.modules.ingestion import service
from app.modules.ingestion.models import VersionStatus
from app.modules.ingestion.schemas import IndexSummary, UploadAccepted
from app.modules.ingestion.storage import original_key
from app.modules.ingestion.validation import validate_upload
from tests.unit.auth_fakes import TENANT, sync
from tests.unit.ingestion_fakes import (
    ACCESS,
    SCOPE,
    FakeEnqueuer,
    FakeIngestionRepo,
    FakeObjectStore,
)

ADMIN = CurrentUser(
    id=uuid.uuid4(),
    email="admin@example.com",
    role="admin",
    tenant_id=TENANT,
    must_change_password=False,
)
OTHER = ADMIN.model_copy(update={"id": uuid.uuid4(), "tenant_id": uuid.uuid4()})


class Env:
    def __init__(self, fail_enqueue: bool = False) -> None:
        self.repo = FakeIngestionRepo()
        self.store = FakeObjectStore()
        self.queue = FakeEnqueuer(fail=fail_enqueue)

    async def upload(self, data: bytes = b"v1", title: str | None = "T") -> UploadAccepted:
        f = io.BytesIO(data)
        up = validate_upload("doc.txt", f, 10_000)
        return await service.upload_document(
            self.repo, self.store, self.queue, ADMIN, title, up, f, ACCESS
        )

    async def new_version(
        self, doc: uuid.UUID, data: bytes, user: CurrentUser = ADMIN
    ) -> UploadAccepted:
        f = io.BytesIO(data)
        up = validate_upload("doc.txt", f, 10_000)
        return await service.upload_version(self.repo, self.store, self.queue, user, doc, up, f)


@sync
async def test_fr_ing_03_upload_creates_pending_v1_object_and_job() -> None:
    env = Env()
    r = await env.upload(b"hello")
    assert (r.version, r.status, r.created) == (1, "pending", True)
    key = original_key(TENANT, r.document_id, 1)
    assert env.store.objects[key] == (b"hello", "text/plain")
    assert env.queue.jobs == [r.version_id]
    doc = env.repo.documents[r.document_id]
    assert (doc.tenant_id, doc.created_by, doc.active_version_id) == (TENANT, ADMIN.id, None)


@sync
async def test_fr_ing_03_title_defaults_to_filename() -> None:
    env = Env()
    r = await env.upload(title="  ")
    assert env.repo.documents[r.document_id].title == "doc.txt"


@sync
async def test_br_ing_02_new_content_creates_next_version() -> None:
    env = Env()
    first = await env.upload(b"v1")
    second = await env.new_version(first.document_id, b"v2")
    assert (second.version, second.created) == (2, True)
    assert original_key(TENANT, first.document_id, 1) in env.store.objects  # kept
    assert len(env.queue.jobs) == 2


@sync
async def test_br_ing_02_identical_sha256_returns_existing_version() -> None:
    env = Env()
    first = await env.upload(b"same")
    again = await env.new_version(first.document_id, b"same")
    assert (again.version_id, again.created) == (first.version_id, False)
    assert len(env.store.objects) == 1 and env.queue.jobs == [first.version_id]


@sync
async def test_br_ing_02_dedupe_compares_latest_version_only() -> None:
    env = Env()
    first = await env.upload(b"a")
    await env.new_version(first.document_id, b"b")
    third = await env.new_version(first.document_id, b"a")  # back to old content
    assert (third.version, third.created) == (3, True)


@sync
async def test_ac_ing_11_other_tenant_gets_not_found_everywhere() -> None:
    env = Env()
    r = await env.upload()
    with pytest.raises(service.NotFoundError):
        await service.get_document(env.repo, OTHER, r.document_id)
    with pytest.raises(service.NotFoundError):
        await env.new_version(r.document_id, b"x", user=OTHER)
    with pytest.raises(service.NotFoundError):
        await service.open_original(env.repo, env.store, OTHER, r.document_id, r.version_id)
    with pytest.raises(service.NotFoundError):
        await service.delete_document(env.repo, OTHER, r.document_id)
    with pytest.raises(service.NotFoundError):
        await service.retry_version(env.repo, env.queue, OTHER, r.document_id, r.version_id)
    assert await service.list_documents(env.repo, OTHER, SCOPE) == []


@sync
async def test_fr_ing_05_list_and_get_show_versions() -> None:
    env = Env()
    r = await env.upload(b"v1")
    await env.new_version(r.document_id, b"v2")
    [listed] = await service.list_documents(env.repo, ADMIN, SCOPE)
    assert listed.latest_version is not None and listed.latest_version.version == 2
    detail = await service.get_document(env.repo, ADMIN, r.document_id)
    assert [v.version for v in detail.versions] == [1, 2]


class _IndexReader:
    def __init__(self, fail: bool = False) -> None:
        self.rows: dict[uuid.UUID, IndexSummary] = {}
        self.fail, self.calls = fail, 0

    async def index_summaries(
        self, tenant_id: uuid.UUID, document_ids: list[uuid.UUID]
    ) -> dict[uuid.UUID, IndexSummary]:
        self.calls += 1
        if self.fail:
            raise RuntimeError("db down")
        return {d: self.rows[d] for d in document_ids if d in self.rows}


@sync
async def test_ac_chk_14_list_and_detail_show_the_index_state() -> None:
    env, reader = Env(), _IndexReader()
    a, b = await env.upload(b"a"), await env.upload(b"b")
    reader.rows[a.document_id] = IndexSummary(
        index_status="indexed", indexed_version=1, chunk_count=7
    )
    listed = {
        d.id: (d.index_status, d.indexed_version, d.chunk_count)
        for d in await service.list_documents(env.repo, ADMIN, SCOPE, reader)
    }
    assert listed == {a.document_id: ("indexed", 1, 7), b.document_id: (None, None, None)}
    assert reader.calls == 1  # one read for the whole list
    detail = await service.get_document(env.repo, ADMIN, a.document_id, reader)
    assert (detail.index_status, detail.indexed_version, detail.chunk_count) == ("indexed", 1, 7)
    # The list still loads when the index state cannot be read.
    broken = await service.list_documents(env.repo, ADMIN, SCOPE, _IndexReader(fail=True))
    assert [d.index_status for d in broken] == [None, None]


@sync
async def test_ac_ing_06_old_version_downloadable() -> None:
    env = Env()
    r = await env.upload(b"old")
    await env.new_version(r.document_id, b"new")
    version, stream = await service.open_original(
        env.repo, env.store, ADMIN, r.document_id, r.version_id
    )
    assert version.version == 1 and b"".join([c async for c in stream]) == b"old"


@sync
async def test_fr_ing_05_missing_object_is_not_found() -> None:
    env = Env()
    r = await env.upload()
    await env.store.delete(original_key(TENANT, r.document_id, 1))  # e.g. rejected (FR-ING-08)
    with pytest.raises(service.NotFoundError):
        await service.open_original(env.repo, env.store, ADMIN, r.document_id, r.version_id)


@sync
async def test_br_ing_04_delete_is_soft_and_hides_document(
    caplog: pytest.LogCaptureFixture,
) -> None:
    env = Env()
    r = await env.upload()
    with caplog.at_level(logging.INFO, logger="security"):
        await service.delete_document(env.repo, ADMIN, r.document_id)
    assert env.repo.documents[r.document_id].deleted_at is not None
    assert env.store.objects  # originals kept
    assert await service.list_documents(env.repo, ADMIN, SCOPE) == []
    with pytest.raises(service.NotFoundError):
        await service.get_document(env.repo, ADMIN, r.document_id)
    assert any(rec.getMessage() == "document_deleted" for rec in caplog.records)


@sync
async def test_fr_ing_05_retry_only_failed_versions() -> None:
    env = Env()
    r = await env.upload()
    with pytest.raises(service.ConflictError):
        await service.retry_version(env.repo, env.queue, ADMIN, r.document_id, r.version_id)
    v = env.repo.versions_by_id[r.version_id]
    v.status, v.attempts, v.error = VersionStatus.FAILED, 3, "parse failed"
    out = await service.retry_version(env.repo, env.queue, ADMIN, r.document_id, r.version_id)
    assert out.status == "pending"
    assert v.attempts == 0
    assert v.error is None
    assert env.queue.jobs == [r.version_id, r.version_id]


@sync
async def test_d_0045_enqueue_failure_still_accepted(caplog: pytest.LogCaptureFixture) -> None:
    env = Env(fail_enqueue=True)
    with caplog.at_level(logging.WARNING):
        r = await env.upload()
    assert r.status == "pending" and env.repo.commits == 1
    assert any(rec.getMessage() == "ingest_enqueue_failed" for rec in caplog.records)


@sync
async def test_nfr_ing_04_upload_event_has_no_filename(caplog: pytest.LogCaptureFixture) -> None:
    env = Env()
    with caplog.at_level(logging.INFO, logger="security"):
        r = await env.upload(b"secret content")
    [rec] = [x for x in caplog.records if x.getMessage() == "document_uploaded"]
    assert rec.__dict__["document_id"] == str(r.document_id)
    text = str(rec.__dict__)
    assert "doc.txt" not in text and "secret content" not in text


@sync
async def test_d_0046_identical_bytes_after_rejected_return_rejected_version() -> None:
    env = Env()
    r = await env.upload(b"bad")
    env.repo.versions_by_id[r.version_id].status = VersionStatus.REJECTED
    again = await env.new_version(r.document_id, b"bad")
    assert (again.version_id, again.status, again.created) == (r.version_id, "rejected", False)


@sync
async def test_fr_ing_02_failed_store_leaves_no_object_or_row() -> None:
    env = Env()

    async def broken_put(key: str, stream: object, content_type: str) -> None:
        env.store.objects[key] = (b"partial", content_type)
        raise ConnectionError("minio down")

    env.store.put_stream = broken_put  # type: ignore[method-assign]
    with pytest.raises(ConnectionError):
        await env.upload()
    assert env.store.objects == {} and env.repo.commits == 0 and env.queue.jobs == []
