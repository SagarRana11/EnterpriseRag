"""Retrieval/api/005 seam: `POST /retrieval/search` through the API against real Postgres
(auth) and Qdrant, with real FastEmbed bm25 and fakes for the paid/remote ports (embedder,
reranker). FR-RET-09, BR-RET-01/02, AC-RET-06."""

import uuid
from collections.abc import Iterator

import pytest
from anyio.from_thread import BlockingPortal
from fastapi.testclient import TestClient

from alembic import command
from app import main
from app.core.ai.sparse import FastEmbedBm25
from app.core.config import load_settings
from app.modules.chunking.schemas import ChunkPayload
from app.modules.chunking.service import QdrantIndexSearch
from app.modules.chunking.vectorstore import Point, QdrantStore
from app.modules.retrieval.service import SearchParams, SearchService
from tests.integration.test_auth_schema_live import CFG, _run
from tests.unit.ai_fakes import FakeReranker
from tests.unit.chunking_fakes import FakeEmbedder
from tests.unit.retrieval_fakes import FakeTextRedactor

pytestmark = pytest.mark.integration

EMAIL, PASSWORD = "admin@example.com", "initial-admin-pass"  # test-only
OTHER_TENANT = uuid.uuid4()


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[TestClient, QdrantStore]]:
    command.downgrade(CFG, "base")
    command.upgrade(CFG, "head")
    monkeypatch.setenv("ADMIN_EMAIL", EMAIL)
    monkeypatch.setenv("ADMIN_PASSWORD", PASSWORD)
    settings = load_settings().model_copy(
        update={"qdrant_collection": f"test_ret_api_{uuid.uuid4().hex[:8]}", "embed_dim": 4}
    )
    store = QdrantStore(settings)
    try:
        with TestClient(main.app) as c:
            _portal(c).call(store.ensure_collection)
            main.app.state.search_service = SearchService(
                embedder=FakeEmbedder(dim=4),
                sparse=FastEmbedBm25(),
                index=QdrantIndexSearch(store),
                reranker=FakeReranker(),
                redactor=FakeTextRedactor(),
                params=SearchParams(prefetch=50, candidates=20, final_k=8, mmr_lambda=0.7),
            )
            _portal(c).call(_reset_login_limit)
            token = c.post("/auth/login", json={"email": EMAIL, "password": PASSWORD})
            c.headers["Authorization"] = f"Bearer {token.json()['access_token']}"
            yield c, store

            # Same loop as every other call on this store's client (no cross-loop pool reuse).
            async def drop() -> None:
                await store._c.delete_collection(settings.qdrant_collection)
                await store.close()

            _portal(c).call(drop)
            _portal(c).call(_reset_login_limit)  # leave the window clean for later tests
    finally:
        command.downgrade(CFG, "base")


async def _reset_login_limit() -> None:
    """The full integration run logs in many times from the same TestClient address; clear only
    this client's login window so the limiter (tested elsewhere) does not fail these tests."""
    redis = main.app.state.redis
    async for key in redis.scan_iter("rl:login:testclient:*"):
        await redis.delete(key)


def _portal(c: TestClient) -> BlockingPortal:
    assert c.portal is not None  # set while the TestClient context is open
    return c.portal


def _seed(c: TestClient, store: QdrantStore, tenant: uuid.UUID, doc: uuid.UUID, text: str) -> None:
    async def go() -> None:
        (sparse,) = await FastEmbedBm25().encode_documents([text])
        (dense,) = await FakeEmbedder(dim=4).embed([text])
        payload = ChunkPayload(
            tenant_id=tenant,
            document_id=doc,
            version_id=uuid.uuid4(),
            version=1,
            chunk_index=0,
            text=text,
            section=["Leave"],
            page_start=2,
            page_end=2,
            kind="text",
            source="upload",
            title="Handbook",
            filename="handbook.pdf",
        )
        await store.upsert([Point(dense=dense, sparse=sparse, payload=payload)])

    _portal(c).call(go)


def _admin_tenant() -> uuid.UUID:
    row = _run("SELECT tenant_id FROM users WHERE email = :e", {"e": EMAIL})
    return uuid.UUID(str(row[0][0]))


def test_fr_ret_09_admin_search_returns_cited_hits_of_own_tenant(
    client: tuple[TestClient, QdrantStore],
) -> None:
    c, store = client
    own, other = uuid.uuid4(), uuid.uuid4()
    _seed(c, store, _admin_tenant(), own, "Annual leave is 24 days per year.")
    _seed(c, store, OTHER_TENANT, other, "Annual leave is 30 days in the other tenant.")
    res = c.post("/retrieval/search", json={"query": "annual leave days"})
    assert res.status_code == 200, res.text
    body = res.json()
    assert [h["citation"]["document_id"] for h in body["hits"]] == [str(own)]
    hit = body["hits"][0]
    assert hit["citation"]["page_start"] == 2 and hit["citation"]["section"] == ["Leave"]
    assert hit["scores"]["rerank"] is not None and body["degraded"] == []


def test_ac_ret_06_tenant_in_body_is_ignored(client: tuple[TestClient, QdrantStore]) -> None:
    c, store = client
    _seed(c, store, OTHER_TENANT, uuid.uuid4(), "Annual leave other tenant.")
    res = c.post(
        "/retrieval/search", json={"query": "annual leave", "tenant_id": str(OTHER_TENANT)}
    )
    assert res.status_code == 200 and res.json()["hits"] == []


def test_ac_ret_06_validation_and_admin_only(client: tuple[TestClient, QdrantStore]) -> None:
    c, _ = client
    assert c.post("/retrieval/search", json={"query": ""}).status_code == 422
    assert c.post("/retrieval/search", json={"query": "x" * 2001}).status_code == 422
    assert c.post("/retrieval/search", json={"query": "q", "document_ids": []}).status_code == 422
    created = c.post(
        "/admin/users", json={"email": "user@example.com", "password": "user-password-1"}
    )
    assert created.status_code == 201, created.text
    login = c.post("/auth/login", json={"email": "user@example.com", "password": "user-password-1"})
    user = {"Authorization": f"Bearer {login.json()['access_token']}"}
    assert c.post("/retrieval/search", json={"query": "q"}, headers=user).status_code == 403
    assert (
        c.post("/retrieval/search", json={"query": "q"}, headers={"Authorization": ""}).status_code
        == 401
    )


def test_ac_ret_05_qdrant_down_is_503(client: tuple[TestClient, QdrantStore]) -> None:
    c, _ = client
    svc: SearchService = main.app.state.search_service
    broken = QdrantStore(load_settings().model_copy(update={"qdrant_url": "http://127.0.0.1:1"}))
    svc._index = QdrantIndexSearch(broken)
    try:
        res = c.post("/retrieval/search", json={"query": "annual leave"})
        assert res.status_code == 503 and res.json()["detail"] == "search unavailable"
    finally:
        _portal(c).call(broken.close)
