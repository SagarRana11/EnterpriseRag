"""Chunking/api/007 seams against real Postgres and Redis through the API: document detail
index fields (FR-CHK-09, AC-CHK-07) and the Admin re-index route (FR-CHK-10, BR-CHK-04)."""

import asyncio
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from arq.jobs import deserialize_job
from fastapi.testclient import TestClient
from redis.asyncio import Redis

from alembic import command
from app import main
from app.core import queue as queue_mod
from app.core.config import load_settings
from app.modules.chunking.indexer import CLEANUP_PENDING
from app.modules.chunking.service import INDEX_JOB, index_job_id
from tests.integration.access_live import tag_uploads
from tests.integration.test_auth_schema_live import CFG, _run

pytestmark = pytest.mark.integration

EMAIL, PASSWORD = "admin@example.com", "initial-admin-pass"  # test-only
# Isolated queue so a running dev worker cannot take the re-index job.
QUEUE = f"test:{uuid.uuid4()}"
INDEX_QUEUE = f"{QUEUE}:index"


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    command.downgrade(CFG, "base")
    command.upgrade(CFG, "head")
    real_create = queue_mod.create_queue

    async def create_isolated(settings: Any) -> Any:
        q = await real_create(settings)
        q.default_queue_name = QUEUE
        return q

    monkeypatch.setattr(queue_mod, "create_queue", create_isolated)
    monkeypatch.setenv("ADMIN_EMAIL", EMAIL)
    monkeypatch.setenv("ADMIN_PASSWORD", PASSWORD)
    try:
        with TestClient(main.app) as c:
            token = c.post("/auth/login", json={"email": EMAIL, "password": PASSWORD})
            c.headers["Authorization"] = f"Bearer {token.json()['access_token']}"
            tag_uploads(c)
            yield c
    finally:
        _drop_queue()
        command.downgrade(CFG, "base")


def _redis(op: str, *args: Any) -> Any:
    async def run() -> Any:
        r = Redis.from_url(load_settings().redis_url)
        try:
            return await getattr(r, op)(*args)
        finally:
            await r.aclose()

    return asyncio.run(run())


def _drop_queue() -> None:
    """No worker runs here: remove every job this test queued (ingest and index)."""
    for queue in (QUEUE, INDEX_QUEUE):
        for job_id in _redis("zrange", queue, 0, -1):
            _redis("delete", f"arq:job:{job_id.decode()}")
        _redis("delete", queue)


def _drop_job(job_id: str) -> None:
    _redis("delete", f"arq:job:{job_id}")
    _redis("zrem", QUEUE, job_id)
    _redis("zrem", INDEX_QUEUE, job_id)


def _upload(client: TestClient) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    up = client.post("/documents", files={"file": ("a.txt", b"x")}, data={"title": "Doc"})
    assert up.status_code == 202, up.text
    doc, vid = uuid.UUID(up.json()["document_id"]), uuid.UUID(up.json()["version_id"])
    tenant = uuid.UUID(str(_run("SELECT tenant_id FROM documents WHERE id = :d", {"d": doc})[0][0]))
    return tenant, doc, vid


def _activate(doc: uuid.UUID, vid: uuid.UUID) -> None:
    _run("UPDATE document_versions SET status = 'ready' WHERE id = :v", {"v": vid})
    _run("UPDATE documents SET active_version_id = :v WHERE id = :d", {"v": vid, "d": doc})


def _state(
    tenant: uuid.UUID, doc: uuid.UUID, vid: uuid.UUID, status: str, error: str | None
) -> None:
    _run(
        "INSERT INTO chunk_index_state (document_id, tenant_id, status, indexed_version_id, "
        "indexed_version, chunk_count, error, attempts) "
        "VALUES (:d, :t, :s, :v, 1, 7, :e, 3)",
        {"d": doc, "t": tenant, "s": status, "v": vid, "e": error},
    )


def test_fr_chk_09_detail_index_fields(client: TestClient) -> None:
    tenant, doc, vid = _upload(client)
    body = client.get(f"/documents/{doc}").json()
    # No chunking state yet: fields are null, detail still loads.
    assert (body["index_status"], body["indexed_version"], body["chunk_count"]) == (None,) * 3

    # Cleanup-pending marker on an indexed document is internal, not an error.
    _state(tenant, doc, vid, "indexed", CLEANUP_PENDING)
    body = client.get(f"/documents/{doc}").json()
    assert (body["index_status"], body["indexed_version"], body["chunk_count"]) == (
        "indexed",
        1,
        7,
    )
    assert CLEANUP_PENDING not in str(body)
    # FR-CHK-18: the list carries the same fields.
    [listed] = [d for d in client.get("/documents").json() if d["id"] == str(doc)]
    assert (listed["index_status"], listed["indexed_version"], listed["chunk_count"]) == (
        "indexed",
        1,
        7,
    )


def test_fr_chk_10_reindex_resets_budget_and_enqueues(client: TestClient) -> None:
    tenant, doc, vid = _upload(client)
    _activate(doc, vid)
    _state(tenant, doc, vid, "failed", "embedding failed")
    job_id = index_job_id(doc)
    _drop_job(job_id)
    try:
        resp = client.post(f"/documents/{doc}/reindex")
        assert resp.status_code == 202, resp.text
        row = _run(
            "SELECT status, attempts, error, target_version_id FROM chunk_index_state "
            "WHERE document_id = :d",
            {"d": doc},
        )
        assert row == [("pending", 0, None, None)]
        raw = _redis("get", f"arq:job:{job_id}")
        assert raw is not None, "index job not enqueued under the per-document id"
        job = deserialize_job(raw)
        assert (job.function, job.args) == (INDEX_JOB, (str(tenant), str(doc)))
        body = client.get(f"/documents/{doc}").json()
        assert body["index_status"] == "pending"
    finally:
        _drop_job(job_id)


def test_fr_chk_10_reindex_404_409(client: TestClient) -> None:
    assert client.post(f"/documents/{uuid.uuid4()}/reindex").status_code == 404

    _, doc, vid = _upload(client)  # pending, no active version
    assert client.post(f"/documents/{doc}/reindex").status_code == 409

    # An active document of another tenant is not found, not re-indexed.
    _activate(doc, vid)

    other = uuid.uuid4()
    _run("INSERT INTO tenants (id, name) VALUES (:t, 'other')", {"t": other})
    _run("UPDATE documents SET tenant_id = :t WHERE id = :d", {"t": other, "d": doc})
    _run(
        "UPDATE document_versions SET tenant_id = :t WHERE document_id = :d", {"t": other, "d": doc}
    )
    assert client.post(f"/documents/{doc}/reindex").status_code == 404


def test_br_chk_04_reindex_is_admin_only(client: TestClient) -> None:
    _, doc, _ = _upload(client)
    created = client.post(
        "/admin/users", json={"email": "user@example.com", "password": "user-password-1"}
    )
    assert created.status_code == 201, created.text
    login = client.post(
        "/auth/login", json={"email": "user@example.com", "password": "user-password-1"}
    )
    user_auth = {"Authorization": f"Bearer {login.json()['access_token']}"}
    assert client.post(f"/documents/{doc}/reindex", headers=user_auth).status_code == 403
    assert client.get(f"/documents/{doc}/chunks", headers=user_auth).status_code == 403  # AC-CHK-12
    no_auth = {"Authorization": ""}
    assert client.post(f"/documents/{doc}/reindex", headers=no_auth).status_code == 401


def test_fr_chk_16_chunk_list_route(client: TestClient) -> None:
    _, doc, _ = _upload(client)
    res = client.get(f"/documents/{doc}/chunks")
    assert res.status_code == 200, res.text
    assert res.json()["chunks"] == [] and res.json()["version_id"] is None
    assert client.get(f"/documents/{uuid.uuid4()}/chunks").status_code == 404
