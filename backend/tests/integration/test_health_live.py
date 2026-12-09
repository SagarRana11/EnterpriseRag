"""AC-FND-02 / AC-FND-12 against real services. Needs the stack up; run with `-m integration`."""

import asyncio

import pytest
from fastapi.testclient import TestClient

from app.core.config import load_settings
from app.core.health import build_checks, run_checks
from tests.integration.test_auth_schema_live import migrated

__all__ = ["migrated"]

pytestmark = pytest.mark.integration


def test_ac_fnd_02_ac_fnd_12_live_all_up(migrated: None) -> None:
    # Startup seeds the admin when ADMIN_EMAIL is set, so the schema must exist (TD-0036).
    from app.main import app

    with TestClient(app) as client:
        resp = client.get("/health")
    assert resp.status_code == 200, resp.text
    assert resp.json() == {
        "status": "ok",
        "dependencies": {n: "ok" for n in ("postgres", "qdrant", "redis", "neo4j")},
    }


@pytest.mark.parametrize("down", ["postgres", "qdrant", "redis", "neo4j"])
def test_ac_fnd_02_ac_fnd_12_live_wrong_endpoint_is_down(
    down: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    bad = {
        "postgres": ("DATABASE_URL", "postgresql+asyncpg://rag:rag@127.0.0.1:1/rag"),
        "qdrant": ("QDRANT_URL", "http://127.0.0.1:1"),
        "redis": ("REDIS_URL", "redis://127.0.0.1:1/0"),
        "neo4j": ("NEO4J_URL", "bolt://127.0.0.1:1"),
    }[down]
    monkeypatch.setenv(*bad)
    result = asyncio.run(run_checks(build_checks(load_settings()), timeout_s=2.0))
    assert result[down] == "down"
    assert all(v == "ok" for k, v in result.items() if k != down)
