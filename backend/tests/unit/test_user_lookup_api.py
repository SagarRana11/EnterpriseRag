"""Spec 014 `GET /users/lookup` over HTTP: who may call it (FR-ULK-03), `q` validation
(FR-ULK-02), response shape (FR-ULK-01), rate limit and fail-open (NFR-ULK-01), log (FR-ULK-05)."""

import logging
from collections.abc import Iterator

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.modules.access import api
from app.modules.access.service import get_access
from app.modules.auth import service as auth
from app.modules.auth.ratelimit import RateLimiter
from app.modules.auth.schemas import CurrentUser
from tests.unit.access_fakes import AccessWorld, user
from tests.unit.auth_fakes import FakeRepo, make_user, settings
from tests.unit.test_auth_ratelimit import FakeRedis


class Ctx:
    def __init__(self) -> None:
        self.world = AccessWorld()
        self.redis = FakeRedis()
        self.caller: CurrentUser = user()
        self.repo = FakeRepo(
            make_user("alice@example.com"),
            make_user("alan@example.com"),
            make_user("albert@example.com", active=False),
            make_user("bob@example.com"),
            *[make_user(f"al{i:02d}@example.com") for i in range(25)],
        )
        app = FastAPI()
        app.include_router(api.router)
        app.dependency_overrides[get_access] = lambda: self.world.service
        app.dependency_overrides[auth.require_user] = lambda: self.caller
        app.dependency_overrides[auth.get_repo] = lambda: self.repo
        app.dependency_overrides[auth.get_settings] = settings
        app.dependency_overrides[auth.get_rate_limiter] = lambda: RateLimiter(self.redis)  # type: ignore[arg-type]
        self.client = TestClient(app)


@pytest.fixture
def ctx() -> Iterator[Ctx]:
    c = Ctx()
    with c.client:
        yield c


def _dept_admin(ctx: Ctx) -> None:
    ctx.caller = ctx.world.member(user(), ctx.world.dept("Finance"), "dept_admin")


def test_ac_ulk_01_dept_admin_gets_id_and_email_only(ctx: Ctx) -> None:
    _dept_admin(ctx)
    r = ctx.client.get("/users/lookup", params={"q": " ALI "})
    assert r.status_code == 200, r.text
    assert r.json() == [{"id": r.json()[0]["id"], "email": "alice@example.com"}]


def test_ac_ulk_01_super_admin_allowed_max_20(ctx: Ctx) -> None:
    ctx.caller = user(role="admin")
    r = ctx.client.get("/users/lookup", params={"q": "al"})
    assert r.status_code == 200
    emails = [h["email"] for h in r.json()]
    assert len(emails) == 20 and "albert@example.com" not in emails


@pytest.mark.parametrize("role", ["viewer", "contributor", None])
def test_ac_ulk_01_non_admins_get_403(ctx: Ctx, role: str | None) -> None:
    if role:
        ctx.caller = ctx.world.member(user(), ctx.world.dept("Finance"), role)
    r = ctx.client.get("/users/lookup", params={"q": "al"})
    assert r.status_code == 403
    assert ctx.world.audit.events[-1]["denied"] is True


def test_fr_ulk_03_dept_admin_of_archived_department_only_gets_403(ctx: Ctx) -> None:
    ctx.caller = ctx.world.member(user(), ctx.world.dept("Old", status="archived"), "dept_admin")
    assert ctx.client.get("/users/lookup", params={"q": "al"}).status_code == 403


@pytest.mark.parametrize("q", ["a", " a ", "", "x" * 321])
def test_ac_ulk_03_short_query_422(ctx: Ctx, q: str) -> None:
    _dept_admin(ctx)
    assert ctx.client.get("/users/lookup", params={"q": q}).status_code == 422


def test_ac_ulk_04_31st_call_limited_then_fail_open(ctx: Ctx) -> None:
    _dept_admin(ctx)
    for _ in range(30):
        assert ctx.client.get("/users/lookup", params={"q": "al"}).status_code == 200
    limited = ctx.client.get("/users/lookup", params={"q": "al"})
    assert limited.status_code == 429 and "Retry-After" in limited.headers
    ctx.redis.down = True
    assert ctx.client.get("/users/lookup", params={"q": "al"}).status_code == 200


def test_ac_ulk_05_log_has_count_not_query_or_emails(
    ctx: Ctx, caplog: pytest.LogCaptureFixture
) -> None:
    _dept_admin(ctx)
    with caplog.at_level(logging.INFO):
        ctx.client.get("/users/lookup", params={"q": "alic"})
    rec = next(r for r in caplog.records if r.getMessage() == "user_lookup")
    assert rec.count == "1" and rec.actor_id == str(ctx.caller.id)  # type: ignore[attr-defined]
    assert all("alic" not in str(v) for v in vars(rec).values())
