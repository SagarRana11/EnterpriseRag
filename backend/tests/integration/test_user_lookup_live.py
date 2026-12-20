"""Spec 014 against real Postgres: `auth.service.search_users` filters, order, limit, escaping."""

import asyncio
import time
import uuid

import pytest

from app.core.config import Settings
from app.core.db import create_engine
from app.modules.auth import service
from app.modules.auth.repository import SqlAuthRepository
from tests.integration.test_auth_schema_live import _run
from tests.integration.test_auth_tokens_live import PASSWORD, _call, _with_repo, settings

__all__ = ["settings"]  # pytest fixture re-export

pytestmark = pytest.mark.integration

TEMP = "temporary pass 1"  # noqa: S105 - test-only


def _admin(settings: Settings) -> service.CurrentUser:
    pair = _call(settings, lambda r: service.login(r, settings, "admin@example.com", PASSWORD))
    return _call(settings, lambda r: service.current_user(r, settings, pair.access_token))


def test_ac_ulk_02_search_filters_orders_limits(settings: Settings) -> None:
    admin = _admin(settings)
    for email in ["Alice@example.com", "al_x@example.com", "alz@example.com", "bob@example.com"]:
        _call(settings, lambda r, e=email: service.create_user(r, admin, e, TEMP, "user"))  # type: ignore[misc]
    gone = _call(
        settings, lambda r: service.create_user(r, admin, "alold@example.com", TEMP, "user")
    )
    _call(settings, lambda r: service.update_user(r, admin, gone.id, role=None, is_active=False))
    other_tenant = uuid.uuid4()
    _run("INSERT INTO tenants (id, name) VALUES (:t, 'other')", {"t": other_tenant})
    _run(
        "INSERT INTO users (id, tenant_id, email, password_hash, role) "
        "VALUES (:id, :t, 'alien@example.com', 'x', 'user')",
        {"id": uuid.uuid4(), "t": other_tenant},
    )

    hits = _call(settings, lambda r: service.search_users(r, admin.tenant_id, "AL", 20))
    # Case-insensitive prefix; inactive and other-tenant users excluded; ordered by email.
    assert [h.email for h in hits] == ["al_x@example.com", "alice@example.com", "alz@example.com"]
    assert set(hits[0].model_dump()) == {"id", "email"}

    # BR-ULK-03: `_` is literal, not a single-character wildcard.
    literal = _call(settings, lambda r: service.search_users(r, admin.tenant_id, "al_", 20))
    assert [h.email for h in literal] == ["al_x@example.com"]
    pct = _call(settings, lambda r: service.search_users(r, admin.tenant_id, "%", 20))
    assert pct == []
    assert _call(settings, lambda r: service.search_users(r, admin.tenant_id, "a%", 20)) == []
    back = _call(settings, lambda r: service.search_users(r, admin.tenant_id, "al\\", 20))
    assert back == []

    limited = _call(settings, lambda r: service.search_users(r, admin.tenant_id, "a", 2))
    assert len(limited) == 2


def test_nfr_ulk_02_p95_under_100ms_for_10k_users(settings: Settings) -> None:
    admin = _admin(settings)
    _run(
        "INSERT INTO users (id, tenant_id, email, password_hash, role) "
        "SELECT gen_random_uuid(), :t, 'user' || g || '@example.com', 'x', 'user' "
        "FROM generate_series(1, 10000) g",
        {"t": admin.tenant_id},
    )
    _run("ANALYZE users")

    async def go() -> list[float]:
        engine = create_engine(settings)
        times: list[float] = []
        try:
            for i in range(40):
                start = time.perf_counter()
                prefix = f"user{i}"

                async def search(r: SqlAuthRepository, p: str = prefix) -> object:
                    return await service.search_users(r, admin.tenant_id, p, 20)

                await _with_repo(search, engine)
                times.append(time.perf_counter() - start)
        finally:
            await engine.dispose()
        return sorted(times)

    times = asyncio.run(go())
    assert times[int(len(times) * 0.95) - 1] < 0.1
    plan = _run(
        "EXPLAIN SELECT id FROM users WHERE tenant_id = :t AND lower(email) LIKE 'user1%'",
        {"t": admin.tenant_id},
    )
    assert "ix_users_tenant_email_prefix" in " ".join(str(r[0]) for r in plan)
