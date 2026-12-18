"""FR-ING-03, BR-ING-02, AC-ING-06, AC-ING-11 against real Postgres + MinIO through the API:
upload, new version, duplicate, download, tenant isolation, soft delete."""

import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from alembic import command
from app import main
from app.modules.ingestion import api
from tests.integration.access_live import tag_uploads
from tests.integration.test_auth_schema_live import CFG, _run
from tests.unit.ingestion_fakes import FakeEnqueuer

pytestmark = pytest.mark.integration

EMAIL, PASSWORD = "admin@example.com", "initial-admin-pass"  # test-only


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    command.downgrade(CFG, "base")
    command.upgrade(CFG, "head")
    monkeypatch.setenv("ADMIN_EMAIL", EMAIL)
    monkeypatch.setenv("ADMIN_PASSWORD", PASSWORD)
    # No worker here; keep jobs out of the shared Redis queue.
    main.app.dependency_overrides[api.get_enqueuer] = FakeEnqueuer
    try:
        with TestClient(main.app) as c:
            token = c.post("/auth/login", json={"email": EMAIL, "password": PASSWORD})
            c.headers["Authorization"] = f"Bearer {token.json()['access_token']}"
            tag_uploads(c)
            yield c
    finally:
        main.app.dependency_overrides.clear()
        command.downgrade(CFG, "base")


def test_fr_ing_03_upload_version_download_delete(client: TestClient) -> None:
    up = client.post("/documents", files={"file": ("a.txt", b"one")}, data={"title": "Doc"})
    assert up.status_code == 202, up.text
    doc, v1 = up.json()["document_id"], up.json()["version_id"]

    dup = client.post(f"/documents/{doc}/versions", files={"file": ("a.txt", b"one")})
    assert dup.status_code == 200 and dup.json()["version_id"] == v1  # BR-ING-02

    v2 = client.post(f"/documents/{doc}/versions", files={"file": ("a.txt", b"two")})
    assert v2.status_code == 202 and v2.json()["version"] == 2

    old = client.get(f"/documents/{doc}/versions/{v1}/original")  # AC-ING-06: kept
    assert old.status_code == 200 and old.content == b"one"

    rows = _run(
        "SELECT version, status, object_key FROM document_versions "
        "WHERE document_id = :d ORDER BY version",
        {"d": uuid.UUID(doc)},
    )
    tenant = _run("SELECT tenant_id FROM documents WHERE id = :d", {"d": uuid.UUID(doc)})[0][0]
    assert rows == [
        (1, "pending", f"tenants/{tenant}/documents/{doc}/v1/original"),
        (2, "pending", f"tenants/{tenant}/documents/{doc}/v2/original"),
    ]

    assert client.delete(f"/documents/{doc}").status_code == 204
    assert client.get("/documents").json() == []
    assert _run("SELECT deleted_at IS NOT NULL FROM documents WHERE id = :d", {"d": uuid.UUID(doc)})


def test_ac_ing_11_other_tenant_document_is_404(client: TestClient) -> None:
    up = client.post("/documents", files={"file": ("a.txt", b"x")})
    doc = uuid.UUID(up.json()["document_id"])
    other = uuid.uuid4()
    _run("INSERT INTO tenants (id, name) VALUES (:t, 'other')", {"t": other})
    _run("UPDATE documents SET tenant_id = :t WHERE id = :d", {"t": other, "d": doc})
    _run(
        "UPDATE document_versions SET tenant_id = :t WHERE document_id = :d", {"t": other, "d": doc}
    )
    assert client.get(f"/documents/{doc}").status_code == 404
    assert client.delete(f"/documents/{doc}").status_code == 404
    assert client.get("/documents").json() == []


def test_br_ing_02_concurrent_new_versions_get_distinct_numbers(client: TestClient) -> None:
    doc = client.post("/documents", files={"file": ("a.txt", b"base")}).json()["document_id"]
    url = f"/documents/{doc}/versions"
    with ThreadPoolExecutor(max_workers=4) as pool:
        codes = list(
            pool.map(
                lambda i: client.post(url, files={"file": ("a.txt", f"v{i}".encode())}).status_code,
                range(4),
            )
        )
    assert codes == [202] * 4
    rows = _run(
        "SELECT version FROM document_versions WHERE document_id = :d ORDER BY version",
        {"d": uuid.UUID(doc)},
    )
    assert [r[0] for r in rows] == [1, 2, 3, 4, 5]


# --- Spec 013: department lifecycle (AC-ACC-01, AC-ACC-09) -------------------------------------
def test_ac_acc_09_archive_then_two_step_purge_removes_collection_and_documents(
    client: TestClient,
) -> None:
    c = client
    listed = c.get("/departments").json()
    assert {d["slug"] for d in listed} >= {
        "retail-banking",
        "loans-credit",
        "payments",
        "hr",
        "org-wide",
        "unassigned",
    }
    assert {d["status"] for d in listed} == {"active"}  # AC-ACC-01: each has its collection
    hr = next(d["id"] for d in listed if d["slug"] == "hr")

    # A throwaway department: purging it drops only its own collection.
    made = c.post("/admin/departments", json={"slug": f"tmp-{uuid.uuid4().hex[:8]}", "name": "Tmp"})
    assert made.status_code == 201 and made.json()["status"] == "active", made.text
    tmp = made.json()["id"]
    store = main.app.state.chunk_store
    name = store.collection(uuid.UUID(tmp))
    assert c.portal is not None
    assert c.portal.call(store._c.collection_exists, name) is True

    only = c.post("/documents", files={"file": ("a.txt", b"only tmp")}, data={"departments": tmp})
    both = c.post(
        "/documents", files={"file": ("b.txt", b"tmp and hr")}, data={"departments": [tmp, hr]}
    )
    assert only.status_code == both.status_code == 202, (only.text, both.text)

    url = f"/admin/departments/{tmp}"
    assert c.post(f"{url}/purge").status_code == 409  # not archived yet
    assert c.post(f"{url}/archive").json()["status"] == "archived"
    assert tmp not in {d["id"] for d in c.get("/access/me").json()["departments"]}
    token = c.post(f"{url}/purge").json()["confirm_token"]
    wrong = c.post(f"{url}/purge/confirm", json={"confirm_token": "not-the-token"})
    assert wrong.status_code == 409
    assert c.portal.call(store._c.collection_exists, name) is True  # nothing dropped yet
    assert c.post(f"{url}/purge/confirm", json={"confirm_token": token}).status_code == 204

    assert tmp not in {d["id"] for d in c.get("/departments").json()}
    assert c.portal.call(store._c.collection_exists, name) is False
    assert c.get(f"/documents/{only.json()['document_id']}").status_code == 404
    kept = c.get(f"/documents/{both.json()['document_id']}")
    assert kept.status_code == 200 and kept.json()["department_ids"] == [hr]
    kinds = [
        e["refs"]["kind"]
        for e in c.get("/admin/security-events", params={"rail": "access"}).json()["items"]
    ]
    assert {"department_created", "department_archived", "department_purged"} <= set(kinds)
