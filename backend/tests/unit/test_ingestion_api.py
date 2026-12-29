"""AC-ING-02, AC-ING-03, FR-ING-03, BR-ING-02 over HTTP (fakes behind the routes), and the
spec 013 document guards: read by scope, manage by Dept Admin, upload by tag permission."""

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from app import main
from app.core import queue
from app.modules.access import service as access_service
from app.modules.access.models import Membership
from app.modules.auth import service as auth_service
from app.modules.auth.models import Role, User
from app.modules.auth.security import create_access_token
from app.modules.ingestion import api
from app.modules.ingestion import service as ingestion_service
from app.modules.ingestion.models import VersionStatus
from tests.unit.access_fakes import AccessWorld
from tests.unit.auth_fakes import AllowAllLimiter, FakeRepo, make_user, settings
from tests.unit.ingestion_fakes import DEPT, FakeEnqueuer, FakeIngestionRepo, FakeObjectStore
from tests.unit.test_auth_settings import _set_env
from tests.unit.test_ingestion_settings import ENV

ADMIN = make_user("admin@example.com", role=Role.ADMIN)
USER = make_user()  # no department membership
VIEWER = make_user("viewer@example.com")
CONTRIBUTOR = make_user("contributor@example.com")
LEAD = make_user("lead@example.com")  # Dept Admin of DEPT
ID = uuid.uuid4()
OTHER_DEPT = uuid.UUID("00000000-0000-0000-0000-0000000000d2")


def _auth(user: User) -> dict[str, str]:
    tok = create_access_token(
        user.id, user.tenant_id, user.role.value, settings(), datetime.now(UTC)
    )
    return {"Authorization": f"Bearer {tok}"}


def _membership(who: User, role: str) -> Membership:
    return Membership(
        id=uuid.uuid4(), tenant_id=who.tenant_id, user_id=who.id, department_id=DEPT, role=role
    )


class _Client(TestClient):
    """Uploads go to DEPT unless the test names departments (FR-ACC-08 makes them required)."""

    def post(self, url: str, **kw: Any) -> Any:  # type: ignore[override]
        if url == "/documents":
            kw["data"] = {"departments": str(DEPT), **(kw.get("data") or {})}
        return super().post(url, **kw)


class Fakes:
    def __init__(self) -> None:
        self.repo = FakeIngestionRepo()
        self.store = FakeObjectStore()
        self.queue = FakeEnqueuer()
        self.access = AccessWorld(ADMIN.tenant_id)
        self.access.dept("HR", dept_id=DEPT)
        self.access.dept("Payments", dept_id=OTHER_DEPT)
        for who, role in ((VIEWER, "viewer"), (CONTRIBUTOR, "contributor"), (LEAD, "dept_admin")):
            self.access.repo.members_by_id[who.id] = _membership(who, role)


@pytest.fixture
def fakes() -> Fakes:
    return Fakes()


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch, fakes: Fakes) -> Iterator[TestClient]:
    _set_env(monkeypatch, {**ENV, "JWT_SECRET": "s" * 32, "APP_ENV": "test"})
    o = main.app.dependency_overrides
    o[auth_service.get_repo] = lambda: FakeRepo(USER, ADMIN, VIEWER, CONTRIBUTOR, LEAD)
    o[access_service.get_access] = lambda: fakes.access.service
    o[auth_service.get_rate_limiter] = AllowAllLimiter
    o[queue.get_queue] = lambda: AsyncMock()
    o[api.get_repo] = lambda: fakes.repo
    o[api.get_store] = lambda: fakes.store
    o[api.get_enqueuer] = lambda: fakes.queue
    o[api.get_index_notifier] = lambda: ingestion_service.NULL_NOTIFIER  # no real queue
    try:
        with _Client(main.app) as c:
            yield c
    finally:
        o.clear()


def _post(client: TestClient, name: str, data: bytes, url: str = "/documents") -> object:
    return client.post(url, files={"file": (name, data)}, headers=_auth(ADMIN))


def _doc_routes(client: TestClient) -> list[tuple[str, str]]:
    """Every ingestion route that names a document, as (method, path template)."""
    paths = client.get("/openapi.json").json()["paths"]
    return [
        (method, path)
        for path, ops in paths.items()
        if path.startswith("/documents/{document_id}")
        for method, op in ops.items()
        if "ingestion" in op.get("tags", [])  # other modules' routes have their own seam tests
    ]


# D-0129: the original file is not here; it needs Dept Admin or Super Admin.
_READ = {
    ("get", "/documents/{document_id}"),
    ("get", "/documents/{document_id}/versions/{version_id}/parsed"),
}


def test_ac_ing_02_ac_acc_02_document_outside_scope_is_404_on_every_route(
    client: TestClient,
) -> None:
    """A user with no membership in the document's department cannot tell it exists."""
    up = _post(client, "a.txt", b"x").json()  # type: ignore[attr-defined]
    routes = _doc_routes(client)
    # 7 spec 003 (incl. parsed, FR-ING-18), access (FR-ACC-15), FR-INJ-11, FR-RRV-01
    assert len(routes) == 10
    for method, path in routes:
        url = path.replace("{document_id}", up["document_id"]).replace(
            "{version_id}", up["version_id"]
        )
        assert client.request(method, url, headers=_auth(USER)).status_code == 404, (method, path)
    assert client.get("/documents", headers=_auth(USER)).json() == []
    assert [d["id"] for d in client.get("/documents", headers=_auth(VIEWER)).json()] == [
        up["document_id"]
    ]


def test_fr_acc_19_member_reads_but_only_dept_admin_changes(client: TestClient) -> None:
    up = _post(client, "a.txt", b"x").json()  # type: ignore[attr-defined]
    for method, path in _doc_routes(client):
        url = path.replace("{document_id}", up["document_id"]).replace(
            "{version_id}", up["version_id"]
        )
        if (method, path) in _READ:
            continue
        # A Viewer sees the document, so the refusal is an honest 403.
        assert client.request(method, url, headers=_auth(VIEWER)).status_code == 403, (
            method,
            path,
        )
    assert client.get(f"/documents/{up['document_id']}", headers=_auth(VIEWER)).status_code == 200
    original = f"/documents/{up['document_id']}/versions/{up['version_id']}/original"
    assert client.get(original, headers=_auth(CONTRIBUTOR)).status_code == 403
    assert client.get(original, headers=_auth(LEAD)).content == b"x"
    assert client.delete(f"/documents/{up['document_id']}", headers=_auth(LEAD)).status_code == 204


def test_ac_acc_05_upload_needs_tag_permission(client: TestClient, fakes: Fakes) -> None:
    def upload(who: User, **data: str) -> int:
        resp = client.post(
            "/documents", files={"file": ("a.txt", b"x")}, data=data, headers=_auth(who)
        )
        return int(resp.status_code)

    assert upload(VIEWER) == 403
    assert upload(USER) == 403
    assert upload(CONTRIBUTOR, classification="confidential") == 403
    assert upload(CONTRIBUTOR, departments=str(OTHER_DEPT)) == 403
    assert not fakes.repo.documents and not fakes.store.objects
    assert upload(CONTRIBUTOR) == 202
    assert upload(LEAD, classification="confidential") == 202
    assert "access_denied" in fakes.access.audit.kinds()
    stored = sorted(d.classification for d in fakes.repo.documents.values())
    assert stored == ["confidential", "internal"]
    assert all(d.department_ids == [DEPT] for d in fakes.repo.documents.values())
    # The Contributor does not see the confidential one (BR-ACC-01).
    seen = client.get("/documents", headers=_auth(CONTRIBUTOR)).json()
    assert [d["classification"] for d in seen] == ["internal"]


def test_ac_acc_07_change_departments_and_classification(client: TestClient, fakes: Fakes) -> None:
    up = _post(client, "a.txt", b"x").json()  # type: ignore[attr-defined]
    url = f"/documents/{up['document_id']}/access"
    body = {"department_ids": [str(DEPT), str(OTHER_DEPT)], "classification": "confidential"}
    # A Dept Admin of HR alone cannot push the document into Payments.
    assert client.patch(url, json=body, headers=_auth(LEAD)).status_code == 403
    ok = client.patch(url, json=body, headers=_auth(ADMIN))
    assert ok.status_code == 200 and ok.json() == body
    doc = fakes.repo.documents[uuid.UUID(up["document_id"])]
    assert (doc.department_ids, doc.classification) == ([DEPT, OTHER_DEPT], "confidential")
    assert "classification_changed" in fakes.access.audit.kinds()  # FR-ACC-18
    # Now in two departments: HR's Dept Admin no longer manages it alone.
    assert client.delete(f"/documents/{up['document_id']}", headers=_auth(LEAD)).status_code == 403


def test_fr_ing_03_upload_returns_202_and_enqueues(client: TestClient, fakes: Fakes) -> None:
    resp = client.post(
        "/documents",
        files={"file": ("a.txt", b"hello")},
        data={"title": "Report"},
        headers=_auth(ADMIN),
    )
    assert resp.status_code == 202, resp.text
    body = resp.json()
    assert (body["version"], body["status"], body["created"]) == (1, "pending", True)
    assert fakes.queue.jobs == [uuid.UUID(body["version_id"])]
    assert fakes.repo.documents[uuid.UUID(body["document_id"])].title == "Report"


@pytest.mark.parametrize(
    ("name", "data", "code"),
    [("a.exe", b"MZ", 415), ("a.pdf", b"text", 415), ("a.txt", b"", 400)],
)
def test_ac_ing_03_rejected_upload_stores_nothing(
    client: TestClient, fakes: Fakes, name: str, data: bytes, code: int
) -> None:
    resp = client.post("/documents", files={"file": (name, data)}, headers=_auth(ADMIN))
    assert resp.status_code == code
    assert not fakes.store.objects and not fakes.repo.documents and not fakes.queue.jobs


def test_ac_ing_03_over_50mb_rejected_413(
    client: TestClient, fakes: Fakes, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(main.app.state.settings, "ingest_max_bytes", 10)
    resp = client.post("/documents", files={"file": ("a.txt", b"x" * 11)}, headers=_auth(ADMIN))
    assert resp.status_code == 413 and not fakes.store.objects


def test_br_ing_02_duplicate_version_returns_200(client: TestClient) -> None:
    first = client.post("/documents", files={"file": ("a.txt", b"x")}, headers=_auth(ADMIN))
    doc = first.json()["document_id"]
    url = f"/documents/{doc}/versions"
    dup = client.post(url, files={"file": ("a.txt", b"x")}, headers=_auth(ADMIN))
    assert dup.status_code == 200 and dup.json()["created"] is False
    new = client.post(url, files={"file": ("a.txt", b"y")}, headers=_auth(ADMIN))
    assert new.status_code == 202 and new.json()["version"] == 2


def test_fr_ing_05_download_list_delete_flow(client: TestClient) -> None:
    up = client.post("/documents", files={"file": ("rép.txt", b"body")}, headers=_auth(ADMIN))
    doc, vid = up.json()["document_id"], up.json()["version_id"]
    dl = client.get(f"/documents/{doc}/versions/{vid}/original", headers=_auth(ADMIN))
    assert dl.status_code == 200 and dl.content == b"body"
    assert dl.headers["content-disposition"] == "attachment; filename*=UTF-8''r%C3%A9p.txt"
    assert [d["id"] for d in client.get("/documents", headers=_auth(ADMIN)).json()] == [doc]
    assert client.delete(f"/documents/{doc}", headers=_auth(ADMIN)).status_code == 204
    assert client.get(f"/documents/{doc}", headers=_auth(ADMIN)).status_code == 404
    gone = client.get(f"/documents/{doc}/versions/{vid}/original", headers=_auth(ADMIN))
    assert gone.status_code == 404


def test_fr_ing_05_retry_non_failed_conflict(client: TestClient) -> None:
    up = client.post("/documents", files={"file": ("a.txt", b"x")}, headers=_auth(ADMIN))
    doc, vid = up.json()["document_id"], up.json()["version_id"]
    resp = client.post(f"/documents/{doc}/versions/{vid}/retry", headers=_auth(ADMIN))
    assert resp.status_code == 409


def test_ac_ing_03_content_length_over_cap_rejected_before_parsing(
    client: TestClient, fakes: Fakes, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(main.app.state.settings, "ingest_max_bytes", 10)
    big = b"x" * (64 * 1024 + 100)
    resp = client.post("/documents", files={"file": ("a.txt", big)}, headers=_auth(ADMIN))
    assert resp.status_code == 413 and resp.json()["detail"] == "file too large"
    assert not fakes.repo.documents


def test_fr_ing_05_html_downloaded_as_octet_stream(client: TestClient) -> None:
    up = client.post(
        "/documents",
        files={"file": ("p.html", b"<html><body>x</body></html>")},
        headers=_auth(ADMIN),
    )
    doc, vid = up.json()["document_id"], up.json()["version_id"]
    dl = client.get(f"/documents/{doc}/versions/{vid}/original", headers=_auth(ADMIN))
    assert dl.headers["content-type"] == "application/octet-stream"
    assert dl.headers["x-content-type-options"] == "nosniff"


def test_ac_ing_07_quarantine_decision_over_http(client: TestClient, fakes: Fakes) -> None:
    up = client.post("/documents", files={"file": ("a.txt", b"x")}, headers=_auth(ADMIN))
    doc, vid = up.json()["document_id"], up.json()["version_id"]
    url = f"/documents/{doc}/versions/{vid}/quarantine-decision"
    assert client.post(url, json={"decision": "approve"}, headers=_auth(ADMIN)).status_code == 409
    fakes.repo.versions_by_id[uuid.UUID(vid)].status = VersionStatus.QUARANTINED
    assert client.post(url, json={"decision": "maybe"}, headers=_auth(ADMIN)).status_code == 422
    ok = client.post(url, json={"decision": "approve"}, headers=_auth(ADMIN))
    assert ok.status_code == 200 and ok.json()["status"] == "ready"
    missing = f"/documents/{doc}/versions/{uuid.uuid4()}/quarantine-decision"
    assert (
        client.post(missing, json={"decision": "reject"}, headers=_auth(ADMIN)).status_code == 404
    )


def test_ac_ing_12_detail_has_checks(client: TestClient) -> None:
    up = client.post("/documents", files={"file": ("a.txt", b"x")}, headers=_auth(ADMIN))
    detail = client.get(f"/documents/{up.json()['document_id']}", headers=_auth(ADMIN)).json()
    checks = detail["latest_version"]["checks"]
    assert [c["name"] for c in checks] == [
        "malware",
        "parsing",
        "picture_description",
        "prompt_injection",
        "pii",
    ]
    assert {c["result"] for c in checks} == {"pending"}
    assert all("checks" in v for v in detail["versions"])


def test_fr_ing_18_parsed_output_admin_only(client: TestClient, fakes: Fakes) -> None:
    from app.modules.ingestion.schemas import ParsedDocument, ParsedElement
    from app.modules.ingestion.storage import parsed_key

    up = client.post("/documents", files={"file": ("a.txt", b"x")}, headers=_auth(ADMIN)).json()
    doc, vid = up["document_id"], up["version_id"]
    url = f"/documents/{doc}/versions/{vid}/parsed"
    assert client.get(url, headers=_auth(ADMIN)).status_code == 404  # not parsed yet

    parsed = ParsedDocument(
        page_count=1,
        elements=[ParsedElement(kind="text", text="Hello <EMAIL_ADDRESS>", page=1, section=["A"])],
    )
    v = next(iter(fakes.repo.versions_by_id.values()))
    fakes.store.objects[parsed_key(v.tenant_id, v.document_id, v.version)] = (
        parsed.model_dump_json().encode(),
        "application/json",
    )
    resp = client.get(url, headers=_auth(ADMIN))
    assert resp.status_code == 200
    assert resp.json()["elements"][0]["text"] == "Hello <EMAIL_ADDRESS>"
    assert client.get(url, headers=_auth(USER)).status_code == 404  # outside their scope
    assert client.get(url, headers=_auth(VIEWER)).status_code == 200  # HR member
    other = f"/documents/{doc}/versions/{uuid.uuid4()}/parsed"
    assert client.get(other, headers=_auth(ADMIN)).status_code == 404


def test_fr_ing_18_rejected_version_is_404_even_if_object_remains(
    client: TestClient, fakes: Fakes
) -> None:
    from app.modules.ingestion.storage import parsed_key

    up = client.post("/documents", files={"file": ("a.txt", b"x")}, headers=_auth(ADMIN)).json()
    v = next(iter(fakes.repo.versions_by_id.values()))
    fakes.store.objects[parsed_key(v.tenant_id, v.document_id, v.version)] = (
        b'{"schema_version":1,"page_count":1,"elements":[]}',
        "application/json",
    )
    v.status = VersionStatus.REJECTED  # delete of parsed.json failed on reject
    url = f"/documents/{up['document_id']}/versions/{up['version_id']}/parsed"
    assert client.get(url, headers=_auth(ADMIN)).status_code == 404
