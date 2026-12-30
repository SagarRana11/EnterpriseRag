"""AC-FND-05: worker wiring and ping job, without Redis."""

import asyncio
import importlib

import pytest
from pydantic import SecretStr

from app.core.config import Settings
from app.core.jobs import ping
from app.core.queue import PING_JOB, redis_settings
from app.modules.chunking.service import INDEX_JOB, MIGRATE_JOB, RETAG_JOB, UNINDEX_JOB
from app.modules.evaluation.jobs import RUN_JOB, SYNTH_JOB
from app.modules.graphrag.service import GRAPH_BACKFILL_JOB, GRAPH_DEPARTMENT_JOB, GRAPH_JOB
from app.modules.ingestion.connectors import IMPORT_JOB, SYNC_JOB
from app.modules.ingestion.service import ENCRYPT_JOB, INGEST_JOB
from app.modules.privacy.service import EVALUATE_JOB, RELEASE_JOB
from app.modules.tables.service import TABLES_JOB

ENV = {
    "DATABASE_URL": "postgresql+asyncpg://u:p@db/rag",
    "REDIS_URL": "redis://cache:6380/2",
    "QDRANT_URL": "http://q",
    "NEO4J_URL": "bolt://n",
    "NEO4J_USER": "u",
    "NEO4J_PASSWORD": "p",
    "JWT_SECRET": "x" * 32,
    "S3_ENDPOINT_URL": "http://localhost:9000",
    "S3_ACCESS_KEY": "minio",
    "S3_SECRET_KEY": "test-only",
    "CLAMAV_HOST": "localhost",
}


def test_ac_fnd_05_ping_returns_pong() -> None:
    assert asyncio.run(ping({})) == "pong"


def test_ac_fnd_05_redis_settings_from_url() -> None:
    s = Settings(
        database_url="x",
        redis_url="redis://cache:6380/2",
        qdrant_url="x",
        neo4j_url="x",
        neo4j_user="u",
        neo4j_password=SecretStr("p"),
        jwt_secret=SecretStr("x" * 32),
        s3_endpoint_url="http://h",
        s3_access_key="a",
        s3_secret_key=SecretStr("x"),
        clamav_host="h",
    )
    rs = redis_settings(s)
    assert (rs.host, rs.port, rs.database) == ("cache", 6380, 2)


def test_ac_fnd_05_worker_settings_register_ping(monkeypatch: pytest.MonkeyPatch) -> None:
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    worker = importlib.reload(importlib.import_module("app.worker"))

    # Plain coroutines or arq `func` wrappers (ingestion job, Ingestion/008).
    def names(cls: type) -> list[str]:
        return [getattr(f, "name", None) or f.__name__ for f in cls.functions]  # type: ignore[attr-defined]

    # AC-CHK-15: each job is served by exactly one queue.
    assert names(worker.WorkerSettings) == [
        PING_JOB,
        INGEST_JOB,
        SYNC_JOB,
        IMPORT_JOB,
        ENCRYPT_JOB,  # FR-PII-30
        SYNTH_JOB,  # FR-EVL-16
        RUN_JOB,  # FR-EVL-03
        EVALUATE_JOB,  # FR-PII-12
        RELEASE_JOB,  # FR-PII-19
    ]
    assert names(worker.IndexWorkerSettings) == [
        INDEX_JOB,
        UNINDEX_JOB,
        RETAG_JOB,  # FR-ACC-15
        MIGRATE_JOB,  # FR-ACC-17
        TABLES_JOB,  # FR-TSQ-01
    ]
    # AC-GRF-10: graph work holds up neither parsing nor indexing.
    assert names(worker.GraphWorkerSettings) == [
        GRAPH_JOB,  # FR-GRF-03
        GRAPH_BACKFILL_JOB,  # FR-GRF-03
        GRAPH_DEPARTMENT_JOB,  # FR-GRF-02
    ]
    assert [c.name for c in worker.WorkerSettings.cron_jobs] == [
        "cron:sweep",
        "cron:gdrive_poll",
        "cron:pii_sweep",  # FR-PII-19
        "cron:lost_runs_job",  # FR-EVL-24
        "cron:online_sweep_job",  # FR-EVL-14
        "cron:retention_job",  # FR-OPS-01
    ]
    assert [c.name for c in worker.IndexWorkerSettings.cron_jobs] == [
        "cron:sweep_job",
        "cron:tables_sweep_job",  # FR-TSQ-01
        "cron:provision_sweep",  # FR-ACC-10 retry of department collections
    ]
    assert [c.name for c in worker.GraphWorkerSettings.cron_jobs] == [
        "cron:graph_sweep_job",  # FR-GRF-08
    ]
    # D-0175, D-0183: one job at a time per queue unless set otherwise.
    queues = (worker.WorkerSettings, worker.IndexWorkerSettings, worker.GraphWorkerSettings)
    assert [q.max_jobs for q in queues] == [1, 1, 1]
    assert worker.WorkerSettings.redis_settings.host == "cache"


def _client_env(monkeypatch: pytest.MonkeyPatch, app_env: str) -> None:
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("APP_ENV", app_env)


def test_ac_fnd_05_api_starts_without_redis_pool(monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi.testclient import TestClient

    from app.main import app

    _client_env(monkeypatch, "test")
    with TestClient(app):
        assert app.state.queue is None  # lazy: no Redis contact at startup (D-0025)


def test_ac_fnd_05_job_routes_hidden_in_prod(monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi.testclient import TestClient

    from app.main import app

    _client_env(monkeypatch, "prod")
    with TestClient(app) as client:
        assert client.post("/internal/jobs/ping").status_code == 404
        assert client.get("/internal/jobs/abc").status_code == 404
