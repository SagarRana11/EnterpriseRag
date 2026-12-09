"""AC-AUTH-06 / AC-AUTH-11 / FR-AUTH-07, FR-AUTH-10, FR-AUTH-14: route protection."""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from app import main
from app.core import queue
from app.modules.auth import service
from app.modules.auth.models import Role, User
from app.modules.auth.security import create_access_token
from tests.unit.auth_fakes import AllowAllLimiter, FakeRepo, make_user, settings
from tests.unit.test_auth_settings import BASE, _set_env

# D-0057: the Drive OAuth callback is authenticated by its one-time state, not a JWT.
PUBLIC = {"/health", "/metrics", "/auth/login", "/auth/refresh", "/connectors/gdrive/callback"}


USER = make_user()
ADMIN = make_user("admin@example.com", role=Role.ADMIN)
MUST_CHANGE = make_user("new@example.com")
MUST_CHANGE.must_change_password = True


def _token(user: User, now: datetime | None = None) -> dict[str, str]:
    tok = create_access_token(
        user.id, user.tenant_id, user.role.value, settings(), now or datetime.now(UTC)
    )
    return {"Authorization": f"Bearer {tok}"}


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    _set_env(monkeypatch, {**BASE, "JWT_SECRET": "s" * 32, "APP_ENV": "test"})
    main.app.dependency_overrides[service.get_repo] = lambda: FakeRepo(USER, ADMIN, MUST_CHANGE)
    main.app.dependency_overrides[service.get_rate_limiter] = AllowAllLimiter
    fake_queue = AsyncMock()
    fake_queue.enqueue_job.return_value.job_id = "j1"
    main.app.dependency_overrides[queue.get_queue] = lambda: fake_queue
    try:
        with TestClient(main.app) as c:
            yield c
    finally:
        main.app.dependency_overrides.clear()


def test_fr_auth_07_every_non_public_route_requires_auth(client: TestClient) -> None:
    # Behavioural sweep: new routes in any module are covered without listing them.
    paths = client.get("/openapi.json").json()["paths"]
    checked = 0
    for path, ops in paths.items():
        if path in PUBLIC:
            continue
        url = path.replace("{", "").replace("}", "")
        for method in ops:
            assert client.request(method, url).status_code == 401, (method, path)
            checked += 1
    assert checked >= 3


def test_fr_auth_10_every_gated_route_rejects_must_change(client: TestClient) -> None:
    allowed = PUBLIC | {"/auth/me", "/auth/logout", "/auth/password"}
    headers = _token(MUST_CHANGE)
    paths = client.get("/openapi.json").json()["paths"]
    for path, ops in paths.items():
        if path in allowed:
            continue
        url = path.replace("{", "").replace("}", "")
        for method in ops:
            assert client.request(method, url, headers=headers).status_code == 403, (method, path)


def test_ac_auth_06_public_routes_open(client: TestClient) -> None:
    assert client.get("/metrics").status_code == 200
    assert client.get("/health").status_code in {200, 503}  # backends absent; never 401


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Bearer tampered.token.value"},
        _token(USER, datetime.now(UTC) - timedelta(hours=1)),
    ],
    ids=["missing", "tampered", "expired"],
)
def test_ac_auth_06_protected_route_401(client: TestClient, headers: dict[str, str]) -> None:
    assert client.get("/auth/me", headers=headers).status_code == 401
    assert client.post("/internal/jobs/ping", headers=headers).status_code == 401


def test_fr_auth_10_must_change_password_gate(client: TestClient) -> None:
    headers = _token(MUST_CHANGE)
    assert client.get("/auth/me", headers=headers).status_code == 200
    assert (
        client.post("/auth/logout", json={"refresh_token": "x"}, headers=headers).status_code == 204
    )
    assert client.post("/internal/jobs/ping", headers=headers).status_code == 403


def test_ac_auth_08_must_change_user_can_change_password(client: TestClient) -> None:
    body = {"current_password": "wrong password!", "new_password": "brand new password"}
    # Reaches the handler (401 from wrong current password), not the 403 gate.
    r = client.post("/auth/password", json=body, headers=_token(MUST_CHANGE))
    assert r.status_code == 401


def test_ac_auth_07_user_calling_admin_endpoint_403(client: TestClient) -> None:
    assert client.get("/admin/users", headers=_token(USER)).status_code == 403
    assert client.get("/admin/users", headers=_token(ADMIN)).status_code == 200


def test_ac_auth_11_internal_jobs_require_admin(client: TestClient) -> None:
    assert client.post("/internal/jobs/ping", headers=_token(USER)).status_code == 403
    assert client.post("/internal/jobs/ping", headers=_token(ADMIN)).status_code == 202


def test_ac_auth_11_internal_jobs_404_in_prod(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_env(monkeypatch, {**BASE, "JWT_SECRET": "s" * 32, "APP_ENV": "prod"})
    main.app.dependency_overrides[service.get_repo] = lambda: FakeRepo(ADMIN)
    main.app.dependency_overrides[service.get_rate_limiter] = AllowAllLimiter
    try:
        with TestClient(main.app) as c:
            assert c.post("/internal/jobs/ping").status_code == 404
            assert c.post("/internal/jobs/ping", headers=_token(ADMIN)).status_code == 404
    finally:
        main.app.dependency_overrides.clear()
