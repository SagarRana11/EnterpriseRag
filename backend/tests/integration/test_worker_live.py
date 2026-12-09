"""AC-FND-05 against real Redis. Needs the stack up; run with `-m integration`."""

import asyncio
import uuid
from typing import Any

import pytest
from arq import Worker
from fastapi.testclient import TestClient

from app.core import queue as queue_mod
from tests.integration.test_auth_schema_live import migrated
from tests.integration.test_ingestion_upload_live import EMAIL, PASSWORD

__all__ = ["migrated"]

pytestmark = pytest.mark.integration


def _run_worker(queue_name: str) -> None:
    from app.worker import WorkerSettings

    opts: dict[str, Any] = {k: v for k, v in vars(WorkerSettings).items() if not k.startswith("_")}

    async def run() -> None:
        worker = Worker(**opts, queue_name=queue_name, burst=True, handle_signals=False)
        try:
            await worker.main()
        finally:
            await worker.close()

    asyncio.run(run())


def test_ac_fnd_05_api_enqueues_worker_executes_api_reads_result(
    monkeypatch: pytest.MonkeyPatch, migrated: None
) -> None:
    # Isolated queue so a running dev worker cannot take the job.
    queue_name = f"test:{uuid.uuid4()}"
    real_create = queue_mod.create_queue

    async def create_isolated(settings: Any) -> Any:
        q = await real_create(settings)
        q.default_queue_name = queue_name
        return q

    monkeypatch.setattr(queue_mod, "create_queue", create_isolated)
    # /internal/jobs requires an Admin JWT since D-0033 (TD-0024).
    monkeypatch.setenv("ADMIN_EMAIL", EMAIL)
    monkeypatch.setenv("ADMIN_PASSWORD", PASSWORD)
    from app.main import app

    with TestClient(app) as client:
        login = client.post("/auth/login", json={"email": EMAIL, "password": PASSWORD})
        client.headers["Authorization"] = f"Bearer {login.json()['access_token']}"
        resp = client.post("/internal/jobs/ping")
        assert resp.status_code == 202, resp.text
        job_id = resp.json()["job_id"]
        assert client.get(f"/internal/jobs/{job_id}").json()["status"] == "queued"

        _run_worker(queue_name)

        resp = client.get(f"/internal/jobs/{job_id}")
    assert resp.json() == {"status": "complete", "result": "pong"}
