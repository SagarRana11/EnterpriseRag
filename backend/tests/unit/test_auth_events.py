"""AC-AUTH-12 / FR-AUTH-15: every security event is emitted; no password or token in any log."""

import logging
from collections.abc import Iterator

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.logging import JsonFormatter
from app.modules.auth import api, service
from app.modules.auth.models import Role
from app.modules.auth.ratelimit import RateLimiter
from tests.unit.auth_fakes import PASSWORD, AllowAllLimiter, FakeRepo, make_user, settings
from tests.unit.test_auth_ratelimit import T0, Clock, FakeRedis

TEMP = "temporary password 1"
NEW = "brand new password 2"
WRONG = "wrong password!!"


@pytest.fixture
def env(caplog: pytest.LogCaptureFixture) -> Iterator[tuple[TestClient, FakeRepo, list[str]]]:
    app = FastAPI()
    app.include_router(api.router)
    app.include_router(api.admin_router)
    admin = make_user("admin@example.com", role=Role.ADMIN)
    repo = FakeRepo(admin, make_user())
    secrets: list[str] = [PASSWORD, TEMP, NEW, WRONG]
    app.dependency_overrides[service.get_repo] = lambda: repo
    app.dependency_overrides[service.get_settings] = settings
    app.dependency_overrides[service.get_rate_limiter] = AllowAllLimiter
    caplog.set_level(logging.DEBUG)
    with TestClient(app) as c:
        yield c, repo, secrets


def _events(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == "security"]


def _login(c: TestClient, secrets: list[str], email: str, password: str) -> dict[str, str]:
    r = c.post("/auth/login", json={"email": email, "password": password})
    body: dict[str, str] = r.json() if r.status_code == 200 else {}
    secrets.extend(v for k, v in body.items() if k.endswith("_token"))
    return body


def _assert_no_secrets(caplog: pytest.LogCaptureFixture, secrets: list[str]) -> None:
    fmt = JsonFormatter()
    for record in caplog.records:
        line = fmt.format(record)
        for secret in secrets:
            assert secret not in line, (secret, line)


def test_ac_auth_12_all_flows_emit_events_without_secrets(
    env: tuple[TestClient, FakeRepo, list[str]], caplog: pytest.LogCaptureFixture
) -> None:
    c, repo, secrets = env
    # login failure x5 -> lockout
    for _ in range(5):
        _login(c, secrets, "user@example.com", WRONG)
    _login(c, secrets, "nobody@example.com", WRONG)
    admin = _login(c, secrets, "admin@example.com", PASSWORD)
    h = {"Authorization": f"Bearer {admin['access_token']}"}
    # refresh rotation then reuse
    c.post("/auth/refresh", json={"refresh_token": admin["refresh_token"]})
    c.post("/auth/refresh", json={"refresh_token": admin["refresh_token"]})
    admin = _login(c, secrets, "admin@example.com", PASSWORD)
    h = {"Authorization": f"Bearer {admin['access_token']}"}
    created = c.post("/admin/users", json={"email": "n@example.com", "password": TEMP}, headers=h)
    uid = created.json()["id"]
    c.patch(f"/admin/users/{uid}", json={"role": "admin"}, headers=h)
    c.patch(f"/admin/users/{uid}", json={"is_active": False}, headers=h)
    c.post(f"/admin/users/{uid}/reset-password", json={"password": TEMP}, headers=h)
    c.post(
        "/auth/password",
        json={"current_password": PASSWORD, "new_password": NEW},
        headers=h,
    )
    # authorisation denied: plain user on admin route
    user = _login(c, secrets, "user@example.com", PASSWORD)  # still locked -> failure
    repo_user = next(u for u in repo.users.values() if u.email == "user@example.com")
    repo_user.locked_until = None
    user = _login(c, secrets, "user@example.com", PASSWORD)
    c.get("/admin/users", headers={"Authorization": f"Bearer {user['access_token']}"})

    me = c.get("/auth/me", headers=h)
    c.patch(f"/admin/users/{me.json()['id']}", json={"role": "user"}, headers=h)
    c.get("/auth/me", headers={"Authorization": "Bearer junk"})

    events = set(_events(caplog))
    assert {
        "login_succeeded",
        "login_failed",
        "account_locked",
        "refresh_token_reuse",
        "user_created",
        "role_changed",
        "user_disabled",
        "password_reset",
        "password_changed",
        "authorisation_denied",
        "authentication_failed",
        "user_update_rejected",
    } <= events
    recs = [r.__dict__ for r in caplog.records if r.name == "security"]
    reasons = {r["reason"] for r in recs if r["msg"] == "login_failed"}
    assert reasons == {"unknown_user", "bad_password", "locked"}
    locked = next(r for r in recs if r["msg"] == "account_locked")
    assert locked["user_id"] and locked["until"]
    for name in ("user_created", "role_changed", "user_disabled", "password_reset"):
        rec = next(r for r in recs if r["msg"] == name)
        assert rec["actor_id"] and rec["target_id"], name
    rejected = next(r for r in recs if r["msg"] == "user_update_rejected")
    assert rejected["reason"] == "self"
    _assert_no_secrets(caplog, secrets)


def test_ac_auth_12_failed_login_does_not_log_submitted_email(
    env: tuple[TestClient, FakeRepo, list[str]], caplog: pytest.LogCaptureFixture
) -> None:
    c, _, secrets = env
    _login(c, secrets, "typo-or-password@example.com", WRONG)
    assert "login_failed" in _events(caplog)
    _assert_no_secrets(caplog, [*secrets, "typo-or-password@example.com"])


def test_ac_auth_12_rate_limit_exceeded_event(caplog: pytest.LogCaptureFixture) -> None:
    app = FastAPI()
    app.include_router(api.router)
    repo = FakeRepo(make_user())
    limiter = RateLimiter(FakeRedis(), Clock(T0))  # type: ignore[arg-type]
    app.dependency_overrides[service.get_repo] = lambda: repo
    app.dependency_overrides[service.get_settings] = settings
    app.dependency_overrides[service.get_rate_limiter] = lambda: limiter
    caplog.set_level(logging.INFO)
    with TestClient(app) as c:
        for _ in range(11):
            c.post("/auth/login", json={"email": "user@example.com", "password": WRONG})
    assert "rate_limit_exceeded" in _events(caplog)
    _assert_no_secrets(caplog, [WRONG])


def test_ac_auth_12_events_tagged_security(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    service._event("login_succeeded", user_id="u1")
    (record,) = [r for r in caplog.records if r.name == "security"]
    assert record.__dict__["event_type"] == "security"
    assert record.__dict__["user_id"] == "u1"
