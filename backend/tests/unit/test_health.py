"""AC-FND-02 and AC-FND-12: /health aggregates per-dependency status."""

import asyncio
from collections.abc import Mapping

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.core.config import Settings
from app.core.health import (
    DEPENDENCIES,
    HealthCheck,
    build_checks,
    get_health_checks,
    get_timeout,
    router,
    run_checks,
)


async def _ok() -> None:
    return None


async def _fail() -> None:
    raise ConnectionError("secret-host:5432 refused")


async def _hang() -> None:
    await asyncio.sleep(10)


def _client(checks: Mapping[str, HealthCheck]) -> TestClient:
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_health_checks] = lambda: checks
    app.dependency_overrides[get_timeout] = lambda: 1.0
    return TestClient(app)


def test_ac_fnd_02_ac_fnd_12_dependencies_cover_all_stores() -> None:
    assert set(DEPENDENCIES) == {"postgres", "qdrant", "redis", "neo4j"}


def test_ac_fnd_02_all_up_returns_200() -> None:
    resp = _client({name: _ok for name in DEPENDENCIES}).get("/health")
    assert resp.status_code == 200
    assert resp.json() == {
        "status": "ok",
        "dependencies": {name: "ok" for name in DEPENDENCIES},
    }


@pytest.mark.parametrize("down", DEPENDENCIES)
def test_ac_fnd_02_ac_fnd_12_one_down_returns_503_naming_it(down: str) -> None:
    checks = {name: (_fail if name == down else _ok) for name in DEPENDENCIES}
    resp = _client(checks).get("/health")
    assert resp.status_code == 503
    body = resp.json()
    assert body["status"] == "error"
    assert body["dependencies"][down] == "down"
    assert all(v == "ok" for k, v in body["dependencies"].items() if k != down)


def test_ac_fnd_02_error_detail_not_exposed() -> None:
    resp = _client({name: _fail for name in DEPENDENCIES}).get("/health")
    assert "secret-host" not in resp.text
    assert "refused" not in resp.text


def test_ac_fnd_02_hanging_check_times_out() -> None:
    checks = {"postgres": _hang, "redis": _ok}
    result = asyncio.run(run_checks(checks, timeout_s=0.05))
    assert result == {"postgres": "down", "redis": "ok"}


def test_ac_fnd_02_checks_run_concurrently() -> None:
    # Each check waits until all 4 have started; sequential execution would time out.
    async def go() -> dict[str, str]:
        barrier = asyncio.Barrier(4)

        async def check() -> None:
            await barrier.wait()

        return dict(await run_checks({str(i): check for i in range(4)}, timeout_s=1.0))

    assert set(asyncio.run(go()).values()) == {"ok"}


def test_ac_fnd_02_build_checks_covers_dependencies() -> None:
    settings = Settings(
        database_url="postgresql+asyncpg://u:p@h/db",
        redis_url="redis://h",
        qdrant_url="http://h",
        neo4j_url="bolt://h",
        neo4j_user="u",
        neo4j_password="p",  # type: ignore[arg-type]  # noqa: S106
        jwt_secret="x" * 32,  # type: ignore[arg-type]
        s3_endpoint_url="http://h",
        s3_access_key="a",
        s3_secret_key=SecretStr("x"),
        clamav_host="h",
    )
    assert set(build_checks(settings)) == set(DEPENDENCIES)


def test_ac_fnd_02_health_mounted_on_app() -> None:
    from app.main import app

    assert "/health" in app.openapi()["paths"]
