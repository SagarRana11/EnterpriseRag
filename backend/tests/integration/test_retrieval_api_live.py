"""Retrieval/api/005 seam: `POST /retrieval/search` through the API against real Postgres
(auth) and Qdrant, with real FastEmbed bm25 and fakes for the paid/remote ports (embedder,
reranker). FR-RET-09, BR-RET-01/02, AC-RET-06. Spec 013: department scope end to end over real
memberships and per-department collections (AC-ACC-01, 02, 04, 06, 10)."""

import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from anyio.from_thread import BlockingPortal
from fastapi.testclient import TestClient

from alembic import command
from app import main
from app.core.ai.sparse import FastEmbedBm25
from app.core.config import load_settings
from app.modules.access.service import AccessDenied, AccessService
from app.modules.auth.schemas import CurrentUser
from app.modules.chunking.schemas import ChunkPayload
from app.modules.chunking.service import QdrantIndexSearch
from app.modules.chunking.vectorstore import Point, QdrantStore
from app.modules.retrieval.schemas import SearchFilters, SearchResult
from app.modules.retrieval.service import SearchParams, SearchService
from tests.integration.access_live import drop_all, provision
from tests.integration.test_auth_schema_live import CFG, _run
from tests.unit.ai_fakes import FakeReranker
from tests.unit.chunking_fakes import FakeEmbedder
from tests.unit.retrieval_fakes import FakeTextRedactor

pytestmark = pytest.mark.integration

EMAIL, PASSWORD = "admin@example.com", "initial-admin-pass"  # test-only
DEPTS: dict[str, uuid.UUID] = {}  # slug -> id of the seeded departments, set by the fixture
OTHER_TENANT = uuid.uuid4()


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[TestClient, QdrantStore]]:
    global DEPTS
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
            DEPTS = provision(c, store)
            yield c, store

            # Same loop as every other call on this store's client (no cross-loop pool reuse).
            _portal(c).call(drop_all, store)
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


def _seed(
    c: TestClient,
    store: QdrantStore,
    tenant: uuid.UUID,
    doc: uuid.UUID,
    text: str,
    dept: str = "hr",
    classification: str = "internal",
) -> None:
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
            classification=classification,  # type: ignore[arg-type]
        )
        await store.upsert([DEPTS[dept]], [Point(dense=dense, sparse=sparse, payload=payload)])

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
    res = c.post("/retrieval/search", json={"query": "annual leave days", "departments": "all"})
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


# --- Spec 013: department scope over real memberships ------------------------------------------
def _member(c: TestClient, email: str, dept: str, role: str) -> CurrentUser:
    made = c.post("/admin/users", json={"email": email, "password": "user-password-1"})
    assert made.status_code == 201, made.text
    put = c.put(
        f"/departments/{DEPTS[dept]}/members", json={"user_id": made.json()["id"], "role": role}
    )
    assert put.status_code == 200, put.text
    return CurrentUser(
        id=uuid.UUID(made.json()["id"]),
        email=email,
        role="user",
        tenant_id=_admin_tenant(),
        must_change_password=False,
    )


def _search_as(c: TestClient, who: CurrentUser, query: str = "ledger rules") -> list[str]:
    """What a chat turn of `who` would retrieve: scope from the real access service, then the
    search service the agent calls."""

    async def go() -> SearchResult:
        access: AccessService = main.app.state.access_service
        scope = await access.resolve_scope(who)
        svc: SearchService = main.app.state.search_service
        return await svc.search(who.tenant_id, query, SearchFilters(scope=scope))

    return sorted(h.text for h in _portal(c).call(go).hits)


def test_ac_acc_02_ac_acc_06_member_sees_own_department_and_loses_it_when_removed(
    client: tuple[TestClient, QdrantStore],
) -> None:
    c, store = client
    tenant = _admin_tenant()
    _seed(c, store, tenant, uuid.uuid4(), "HR ledger rules open.", "hr")
    _seed(c, store, tenant, uuid.uuid4(), "HR ledger rules secret.", "hr", "confidential")
    _seed(c, store, tenant, uuid.uuid4(), "Payments ledger rules.", "payments")
    _seed(c, store, tenant, uuid.uuid4(), "Company ledger rules.", "org-wide", "public")
    _seed(c, store, tenant, uuid.uuid4(), "Old ledger rules.", "unassigned")

    viewer = _member(c, "viewer@example.com", "hr", "viewer")
    assert _search_as(c, viewer) == ["Company ledger rules.", "HR ledger rules open."]
    lead = _member(c, "lead@example.com", "hr", "dept_admin")
    assert _search_as(c, lead) == [
        "Company ledger rules.",
        "HR ledger rules open.",
        "HR ledger rules secret.",
    ]

    # AC-ACC-06: removed through the API, effective on the next search.
    gone = c.delete(f"/departments/{DEPTS['hr']}/members/{viewer.id}")
    assert gone.status_code == 204, gone.text
    assert _search_as(c, viewer) == ["Company ledger rules."]

    async def outside() -> None:
        access: AccessService = main.app.state.access_service
        with pytest.raises(AccessDenied):
            await access.resolve_scope(lead, [DEPTS["payments"]])

    _portal(c).call(outside)


def test_d_0194_dept_admin_searches_own_department_viewer_does_not(
    client: tuple[TestClient, QdrantStore],
) -> None:
    c, store = client
    tenant = _admin_tenant()
    _seed(c, store, tenant, uuid.uuid4(), "HR ledger rules secret.", "hr", "confidential")
    _seed(c, store, tenant, uuid.uuid4(), "Payments ledger rules.", "payments")
    _member(c, "lead@example.com", "hr", "dept_admin")
    _member(c, "viewer@example.com", "hr", "viewer")

    def sign_in(email: str) -> dict[str, str]:
        """Past the temporary password, which would answer every route with 403."""
        login = c.post("/auth/login", json={"email": email, "password": "user-password-1"})
        changed = c.post(
            "/auth/password",
            json={"current_password": "user-password-1", "new_password": "user-password-2"},
            headers={"Authorization": f"Bearer {login.json()['access_token']}"},
        )
        assert changed.status_code == 200, changed.text
        return {"Authorization": f"Bearer {changed.json()['access_token']}"}

    def search(who: dict[str, str], departments: list[str] | None = None) -> Any:
        body = {"query": "ledger rules", "departments": departments}
        return c.post("/retrieval/search", json=body, headers=who)

    lead, viewer = sign_in("lead@example.com"), sign_in("viewer@example.com")
    found = search(lead)
    assert found.status_code == 200, found.text
    assert [h["text"] for h in found.json()["hits"]] == ["HR ledger rules secret."]
    assert search(lead, [str(DEPTS["payments"])]).status_code == 403
    assert search(viewer).status_code == 403
    # The chat is open to both.
    for who in (lead, viewer):
        assert c.post("/conversations", headers=who).status_code == 201


def test_ac_acc_04_super_admin_searches_all_or_chosen_and_it_is_audited(
    client: tuple[TestClient, QdrantStore],
) -> None:
    c, store = client
    tenant = _admin_tenant()
    _seed(c, store, tenant, uuid.uuid4(), "HR ledger rules secret.", "hr", "confidential")
    _seed(c, store, tenant, uuid.uuid4(), "Payments ledger rules.", "payments")
    _seed(c, store, tenant, uuid.uuid4(), "Old ledger rules.", "unassigned")

    res = c.post("/retrieval/search", json={"query": "ledger rules", "departments": "all"})
    assert res.status_code == 200, res.text
    by_text = {h["text"]: h["citation"]["department_id"] for h in res.json()["hits"]}
    assert by_text == {
        "HR ledger rules secret.": str(DEPTS["hr"]),
        "Payments ledger rules.": str(DEPTS["payments"]),
        "Old ledger rules.": str(DEPTS["unassigned"]),
    }
    assert res.json()["degraded"] == []

    # FR-ACC-05 (D-0130): no departments named means own departments plus Org-wide; this
    # Super Admin is a member of none and Org-wide holds nothing here.
    default = c.post("/retrieval/search", json={"query": "ledger rules"})
    assert default.status_code == 200 and default.json()["hits"] == []

    one = c.post(
        "/retrieval/search", json={"query": "ledger rules", "departments": [str(DEPTS["payments"])]}
    )
    assert [h["text"] for h in one.json()["hits"]] == ["Payments ledger rules."]
    unknown = c.post(
        "/retrieval/search", json={"query": "ledger rules", "departments": [str(uuid.uuid4())]}
    )
    assert unknown.status_code == 403

    events = c.get("/admin/security-events", params={"rail": "access"}).json()["items"]
    kinds = [(e["refs"]["kind"], e["verdict"], e["reason"]) for e in events]
    assert ("cross_department_search", "audit", "all") in kinds
    assert ("cross_department_search", "audit", "chosen") in kinds
    assert ("access_denied", "deny", "scope_department") in kinds
    assert len([k for k in kinds if k[0] == "cross_department_search"]) == 2  # default: none
    assert all(e["excerpt"] is None for e in events)  # ids only, no text


def test_ac_acc_10_all_department_search_overhead_p95_within_150_ms(
    client: tuple[TestClient, QdrantStore],
) -> None:
    import statistics
    import time

    c, store = client
    tenant = _admin_tenant()
    for slug in DEPTS:
        level = "public" if slug == "org-wide" else "internal"
        for i in range(20):
            _seed(c, store, tenant, uuid.uuid4(), f"{slug} ledger rules number {i}.", slug, level)

    def one(i: int, departments: object) -> float:
        start = time.perf_counter()
        res = c.post(
            "/retrieval/search", json={"query": f"ledger rules {i}", "departments": departments}
        )
        assert res.status_code == 200 and res.json()["hits"]
        return (time.perf_counter() - start) * 1000

    hr = [str(DEPTS["hr"])]
    for i in range(5):  # warm-up: model load, connections
        one(i, hr), one(i, "all")
    # Alternate the two so drift (caches, other load on the machine) hits both equally.
    single, everything = [], []
    for i in range(50):
        single.append(one(i, hr))
        everything.append(one(i, "all"))

    def p95(xs: list[float]) -> float:
        return statistics.quantiles(xs, n=20)[18]

    overhead = p95(everything) - p95(single)
    print(f"AC-ACC-10 p95 single={p95(single):.0f} ms all={p95(everything):.0f} ms")
    assert len(DEPTS) == 6 and overhead <= 150, (p95(single), p95(everything))
