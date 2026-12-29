"""AC-AUTH-03..05 / FR-AUTH-11 over HTTP: status codes, generic 401, bearer handling."""

import uuid
from collections.abc import Iterator

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.modules.auth import api, service
from app.modules.auth.models import Role
from tests.unit.auth_fakes import PASSWORD, AllowAllLimiter, FakeRepo, make_user, settings


@pytest.fixture
def client() -> Iterator[TestClient]:
    app = FastAPI()
    app.include_router(api.router)
    repo = FakeRepo(make_user())
    app.dependency_overrides[service.get_repo] = lambda: repo
    app.dependency_overrides[service.get_settings] = settings
    app.dependency_overrides[service.get_rate_limiter] = AllowAllLimiter
    with TestClient(app) as c:
        yield c


def _login(client: TestClient, password: str = PASSWORD) -> dict[str, object]:
    r = client.post("/auth/login", json={"email": "user@example.com", "password": password})
    assert r.status_code == 200, r.text
    body: dict[str, object] = r.json()
    return body


def test_ac_auth_03_login_ok(client: TestClient) -> None:
    body = _login(client)
    assert set(body) == {"access_token", "refresh_token", "token_type", "expires_in"}


@pytest.mark.parametrize(
    "payload",
    [
        {"email": "user@example.com", "password": "wrong password!"},
        {"email": "nobody@example.com", "password": PASSWORD},
    ],
)
def test_ac_auth_03_bad_login_generic_401(client: TestClient, payload: dict[str, str]) -> None:
    r = client.post("/auth/login", json=payload)
    assert r.status_code == 401
    assert r.json() == {"detail": "Invalid credentials"}


def test_ac_auth_03_login_validation_422(client: TestClient) -> None:
    assert client.post("/auth/login", json={"email": "nope", "password": "x"}).status_code == 422


def test_ac_auth_04_refresh_and_reuse(client: TestClient) -> None:
    first = _login(client)
    r = client.post("/auth/refresh", json={"refresh_token": first["refresh_token"]})
    assert r.status_code == 200
    again = client.post("/auth/refresh", json={"refresh_token": first["refresh_token"]})
    assert again.status_code == 401
    assert again.json() == {"detail": "Invalid credentials"}


def test_fr_auth_11_me(client: TestClient) -> None:
    token = _login(client)["access_token"]
    r = client.get("/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200
    assert set(r.json()) == {"id", "email", "role", "tenant_id", "must_change_password"}


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer garbage"}])
def test_fr_auth_11_me_requires_valid_token(client: TestClient, headers: dict[str, str]) -> None:
    r = client.get("/auth/me", headers=headers)
    assert r.status_code == 401
    assert r.headers["www-authenticate"] == "Bearer"


def test_ac_auth_05_logout(client: TestClient) -> None:
    pair = _login(client)
    auth = {"Authorization": f"Bearer {pair['access_token']}"}
    body = {"refresh_token": pair["refresh_token"]}
    assert client.post("/auth/logout", json=body).status_code == 401
    assert client.post("/auth/logout", json=body, headers=auth).status_code == 204
    assert client.post("/auth/refresh", json=body).status_code == 401


@pytest.fixture
def admin_client() -> Iterator[tuple[TestClient, FakeRepo]]:
    app = FastAPI()
    app.include_router(api.router)
    app.include_router(api.admin_router)
    admin = make_user("admin@example.com", role=Role.ADMIN)
    repo = FakeRepo(admin, make_user())
    app.dependency_overrides[service.get_repo] = lambda: repo
    app.dependency_overrides[service.get_settings] = settings
    app.dependency_overrides[service.get_rate_limiter] = AllowAllLimiter
    with TestClient(app) as c:
        token = c.post(
            "/auth/login", json={"email": "admin@example.com", "password": PASSWORD}
        ).json()["access_token"]
        c.headers["Authorization"] = f"Bearer {token}"
        yield c, repo


def test_ac_auth_07_admin_crud_over_http(admin_client: tuple[TestClient, FakeRepo]) -> None:
    c, _ = admin_client
    new = {"email": "new@example.com", "password": "temporary pass 1"}
    r = c.post("/admin/users", json=new)
    assert r.status_code == 201 and r.json()["must_change_password"] is True
    uid = r.json()["id"]
    assert c.post("/admin/users", json=new).status_code == 409
    assert (
        c.post(
            "/admin/users", json={**new, "email": "x@example.com", "password": "short"}
        ).status_code
        == 422
    )
    assert len(c.get("/admin/users").json()) == 3
    assert c.get(f"/admin/users/{uid}").status_code == 200
    assert c.get(f"/admin/users/{uuid.uuid4()}").status_code == 404
    assert c.patch(f"/admin/users/{uid}", json={"is_active": False}).json()["is_active"] is False
    pw = {"password": "another temp pass"}
    assert c.post(f"/admin/users/{uid}/reset-password", json=pw).status_code == 204


def test_br_auth_03_self_demote_409(admin_client: tuple[TestClient, FakeRepo]) -> None:
    c, _ = admin_client
    me = c.get("/auth/me").json()["id"]
    assert c.patch(f"/admin/users/{me}", json={"role": "user"}).status_code == 409


def test_ac_auth_08_change_password_over_http(admin_client: tuple[TestClient, FakeRepo]) -> None:
    c, _ = admin_client
    body = {"current_password": PASSWORD, "new_password": "brand new password"}
    r = c.post("/auth/password", json=body)
    assert r.status_code == 200 and "refresh_token" in r.json()
