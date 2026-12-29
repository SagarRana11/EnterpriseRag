"""BR-ING-01, FR-ING-13, FR-ING-14, D-0056, D-0057: Drive connector routes over HTTP (fakes)."""

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from unittest.mock import AsyncMock

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from app import main
from app.core import queue
from app.modules.access import service as access_service
from app.modules.auth import service as auth_service
from app.modules.auth.models import Role, User
from app.modules.auth.security import create_access_token
from app.modules.ingestion import api
from app.modules.ingestion.gdrive import TokenCipher
from app.modules.ingestion.imports import RedisImportLog
from app.modules.ingestion.models import ConnectionStatus, GdriveConnection
from tests.unit.access_fakes import AccessWorld
from tests.unit.auth_fakes import AllowAllLimiter, FakeRepo, make_user, settings
from tests.unit.ingestion_fakes import (
    DEPT,
    FakeDrive,
    FakeGdriveRepo,
    FakeOAuth,
    FakeRedisHash,
    FakeStates,
    FakeSyncEnqueuer,
    drive_file,
)
from tests.unit.test_auth_settings import _set_env
from tests.unit.test_ingestion_settings import DRIVE, ENV

ADMIN = make_user("admin@example.com", role=Role.ADMIN)
USER = make_user()
KEY = Fernet.generate_key().decode()
REDIRECT = "http://ui.example/settings"


def _auth(user: User) -> dict[str, str]:
    tok = create_access_token(
        user.id, user.tenant_id, user.role.value, settings(), datetime.now(UTC)
    )
    return {"Authorization": f"Bearer {tok}"}


# FR-ACC-08: a folder or an import names the departments its files go to.
TAGS = {"department_ids": [str(DEPT)]}


class Fakes:
    def __init__(self) -> None:
        self.repo = FakeGdriveRepo()
        self.states = FakeStates()
        self.oauth = FakeOAuth()
        self.drive = FakeDrive()
        self.sync = FakeSyncEnqueuer()
        self.imports = RedisImportLog(FakeRedisHash())
        self.cipher = TokenCipher(KEY)


def _client(
    monkeypatch: pytest.MonkeyPatch, fakes: Fakes, enabled: bool = True
) -> Iterator[TestClient]:
    env = {**ENV, "JWT_SECRET": "s" * 32, "APP_ENV": "test"}
    if enabled:
        env |= {**DRIVE, "GDRIVE_TOKEN_KEY": KEY, "GDRIVE_CONNECTED_REDIRECT_URL": REDIRECT}
    _set_env(monkeypatch, env)
    o = main.app.dependency_overrides
    o[auth_service.get_repo] = lambda: FakeRepo(USER, ADMIN)
    world = AccessWorld(ADMIN.tenant_id)
    world.dept("HR", dept_id=DEPT)
    o[access_service.get_access] = lambda: world.service
    o[auth_service.get_rate_limiter] = AllowAllLimiter
    o[queue.get_queue] = lambda: AsyncMock()
    o[api.get_gdrive_repo] = lambda: fakes.repo
    o[api.get_states] = lambda: fakes.states
    o[api.get_oauth] = lambda: fakes.oauth
    o[api.get_cipher] = lambda: fakes.cipher
    o[api.get_drive_factory] = lambda: lambda _token: fakes.drive
    o[api.get_sync_enqueuer] = lambda: fakes.sync
    o[api.get_import_log] = lambda: fakes.imports
    try:
        with TestClient(main.app, follow_redirects=False) as c:
            yield c
    finally:
        o.clear()


@pytest.fixture
def fakes() -> Fakes:
    return Fakes()


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch, fakes: Fakes) -> Iterator[TestClient]:
    yield from _client(monkeypatch, fakes)


def _connect(fakes: Fakes) -> None:
    fakes.repo.connections[ADMIN.tenant_id] = GdriveConnection(
        id=uuid.uuid4(),
        tenant_id=ADMIN.tenant_id,
        encrypted_refresh_token=fakes.cipher.encrypt("tok"),
        account_email="a@drive.example",
        status=ConnectionStatus.ACTIVE.value,
        created_by=ADMIN.id,
        created_at=datetime.now(UTC),
    )


def test_br_ing_01_non_admin_forbidden_on_connector_routes(client: TestClient) -> None:
    paths = client.get("/openapi.json").json()["paths"]
    checked = 0
    for path, ops in paths.items():
        if not path.startswith("/connectors/gdrive") or path.endswith("/callback"):
            continue
        url = path.replace("{folder_id}", str(uuid.uuid4()))
        for method in ops:
            assert client.request(method, url, headers=_auth(USER)).status_code == 403, path
            checked += 1
    assert checked == 10


def test_fr_ing_13_connect_flow_end_to_end(client: TestClient, fakes: Fakes) -> None:
    resp = client.get("/connectors/gdrive/auth-url", headers=_auth(ADMIN))
    assert resp.status_code == 200
    state = resp.json()["url"].split("state=")[1]

    cb = client.get(f"/connectors/gdrive/callback?code=c1&state={state}")

    assert cb.status_code == 302
    assert cb.headers["location"] == f"{REDIRECT}?gdrive=connected"
    got = client.get("/connectors/gdrive", headers=_auth(ADMIN)).json()
    assert (got["account_email"], got["status"]) == ("admin@drive.example", "active")
    replay = client.get(f"/connectors/gdrive/callback?code=c1&state={state}")
    assert replay.headers["location"] == f"{REDIRECT}?gdrive=error"


@pytest.mark.parametrize(
    "query", ["", "?code=c1&state=unknown", "?error=access_denied&state=x"], ids=str
)
def test_d_0057_callback_errors_redirect_without_detail(client: TestClient, query: str) -> None:
    resp = client.get(f"/connectors/gdrive/callback{query}")
    assert resp.status_code == 302
    assert resp.headers["location"] == f"{REDIRECT}?gdrive=error"


def test_fr_ing_13_folders_crud(client: TestClient, fakes: Fakes) -> None:
    h = _auth(ADMIN)
    assert (
        client.post(
            "/connectors/gdrive/folders", json={"folder_id": "f1", **TAGS}, headers=h
        ).status_code
        == 409
    )
    _connect(fakes)
    fakes.drive.folder_node("f1")

    created = client.post("/connectors/gdrive/folders", json={"folder_id": "f1", **TAGS}, headers=h)
    assert created.status_code == 201, created.text
    dup = client.post("/connectors/gdrive/folders", json={"folder_id": "f1", **TAGS}, headers=h)
    assert dup.status_code == 409
    missing = client.post("/connectors/gdrive/folders", json={"folder_id": "zz", **TAGS}, headers=h)
    assert missing.status_code == 404
    listed = client.get("/connectors/gdrive/folders", headers=h).json()
    assert [f["folder_id"] for f in listed] == ["f1"]
    row = listed[0]["id"]
    assert client.delete(f"/connectors/gdrive/folders/{row}", headers=h).status_code == 204
    assert client.delete(f"/connectors/gdrive/folders/{row}", headers=h).status_code == 404


def test_fr_ing_14_manual_sync_enqueues(client: TestClient, fakes: Fakes) -> None:
    h = _auth(ADMIN)
    assert client.post("/connectors/gdrive/sync", headers=h).status_code == 409
    _connect(fakes)
    resp = client.post("/connectors/gdrive/sync", headers=h)
    assert resp.status_code == 202
    assert fakes.sync.tenants == [ADMIN.tenant_id]


def test_d_0060_browse_and_import_routes(client: TestClient, fakes: Fakes) -> None:
    h = _auth(ADMIN)
    assert client.get("/connectors/gdrive/browse", headers=h).status_code == 409
    _connect(fakes)
    fakes.drive.folder_node("root")
    fakes.drive.put("root", drive_file("f1", "a.txt", b"a"), b"a")

    listed = client.get("/connectors/gdrive/browse", headers=h)
    assert listed.status_code == 200, listed.text
    assert [(i["id"], i["supported"]) for i in listed.json()] == [("f1", True)]
    assert client.get("/connectors/gdrive/browse?folder_id=zz", headers=h).status_code == 404

    resp = client.post("/connectors/gdrive/import", json={"file_ids": ["f1"], **TAGS}, headers=h)
    assert resp.status_code == 202
    assert fakes.sync.imports == [(ADMIN.tenant_id, ["f1"])]
    listed = client.get("/connectors/gdrive/imports", headers=h)  # FR-ING-19
    assert [(i["file_id"], i["state"]) for i in listed.json()] == [("f1", "queued")]
    assert (
        client.post(
            "/connectors/gdrive/import", json={"file_ids": [], **TAGS}, headers=h
        ).status_code
        == 422
    )
    too_many = {"file_ids": [f"f{i}" for i in range(51)]}
    assert client.post("/connectors/gdrive/import", json=too_many, headers=h).status_code == 422
    bad = {"file_ids": ["f1", "a' or 'x"]}
    assert client.post("/connectors/gdrive/import", json=bad, headers=h).status_code == 422

    fakes.drive.revoked = True
    # Revoked behaves like no active connection: 409, Admin must reconnect.
    assert client.get("/connectors/gdrive/browse", headers=h).status_code == 409
    assert client.get("/connectors/gdrive", headers=h).json()["status"] == "revoked"


def test_fr_ing_15_disconnect(client: TestClient, fakes: Fakes) -> None:
    h = _auth(ADMIN)
    _connect(fakes)
    assert client.delete("/connectors/gdrive", headers=h).status_code == 204
    assert client.delete("/connectors/gdrive", headers=h).status_code == 404
    assert client.get("/connectors/gdrive", headers=h).status_code == 404


def test_fr_ing_13_routes_unavailable_when_drive_not_configured(
    monkeypatch: pytest.MonkeyPatch, fakes: Fakes
) -> None:
    for c in _client(monkeypatch, fakes, enabled=False):
        assert c.get("/connectors/gdrive/auth-url", headers=_auth(ADMIN)).status_code == 503
        assert c.get("/connectors/gdrive/callback?code=a&state=b").status_code == 503
