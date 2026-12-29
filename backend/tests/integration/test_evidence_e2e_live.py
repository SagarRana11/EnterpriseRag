"""Specs 018 and 019 end to end: upload over HTTP, jobs through real Redis, then the agent
sources exactly as main.py and worker.py wire them, on real Postgres, Qdrant and Neo4j. Only
the LLM and the dense embedder are replaced. AC-GRF-01, AC-GRF-02."""

import json
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.evidence import document_notifier, evidence_sources
from app.modules.access.schemas import Scope
from app.modules.agent.schemas import SourceKind
from app.modules.chunking import jobs as chunking_jobs
from app.modules.chunking.service import ChunkReader, index_job_id
from app.modules.graphrag.jobs import graph_backfill_job, graph_department_job, graph_job
from app.modules.graphrag.service import (
    GRAPH_BACKFILL_JOB,
    GRAPH_DEPARTMENT_JOB,
    GRAPH_JOB,
    ArqGraphNotifier,
    open_graph_store,
)
from app.modules.ingestion import jobs
from app.modules.tables.jobs import tables_job
from app.modules.tables.service import TABLES_JOB
from tests.integration.tables_live import scope
from tests.integration.test_auth_schema_live import _run
from tests.integration.test_chunking_e2e_live import JOBS, Worker, stack
from tests.unit.ai_fakes import FakeLLM

__all__ = ["stack"]  # pytest fixture re-export

pytestmark = pytest.mark.integration

DOCS = Path(__file__).parents[3] / "docs" / "loans-credit"
REGISTER = "LC-REG-002_Loan_Portfolio_Register.xlsx"
POLICY = "LC-POL-001_Retail_Credit_Policy_v4.1.docx"
JOBS |= {
    TABLES_JOB: tables_job,
    GRAPH_JOB: graph_job,
    GRAPH_BACKFILL_JOB: graph_backfill_job,
    GRAPH_DEPARTMENT_JOB: graph_department_job,
}
Stack = tuple[TestClient, Worker]


@pytest.fixture
def wired(stack: Stack) -> Iterator[Stack]:
    """`Worker` plus what `app.worker.startup` adds for tables and graph."""
    client, worker = stack
    ctx, settings = worker.ctx, worker.settings

    async def start() -> None:
        ctx["index_notifier"] = document_notifier(lambda: chunking_jobs._redis(ctx))
        ctx["tables_settings"] = ctx["graph_settings"] = settings
        ctx["graph_store"] = open_graph_store(settings)
        ctx["graph_llm"] = FakeLLM(json_replies=['{"entities": [], "relations": []}'] * 50)
        ctx["chunk_reader"] = ChunkReader(ctx["db_engine"], ctx["chunk_store"])
        ctx["on_indexed"] = ArqGraphNotifier(lambda: chunking_jobs._redis(ctx)).indexed

    worker.run(start())
    try:
        yield client, worker
    finally:
        me = client.get("/auth/me").json()
        tenant = uuid.UUID(me["tenant_id"])
        worker.run(ctx["graph_store"].delete_department(tenant, worker.dept))
        worker.run(ctx["graph_store"].close())


def _upload(client: TestClient, worker: Worker, name: str) -> uuid.UUID:
    up = client.post("/documents", files={"file": (name, (DOCS / name).read_bytes())})
    assert up.status_code == 202, up.text
    assert worker.job(jobs.job_id(uuid.UUID(up.json()["version_id"]))) == "ready"
    return uuid.UUID(up.json()["document_id"])


def _ask(worker: Worker, kind: SourceKind, tenant: uuid.UUID, q: str, who: Scope, *r: str) -> Any:
    ctx = worker.ctx
    sources = evidence_sources(
        worker.settings,
        async_sessionmaker(ctx["db_engine"], expire_on_commit=False),
        ctx["ingestion_reader"],
        ctx["chunk_reader"],
        ctx["graph_store"],
        FakeLLM(json_replies=list(r)),
    )
    return worker.run(sources[kind].answer(tenant, q, who))


def test_upload_to_table_and_graph_evidence(wired: Stack) -> None:
    client, worker = wired
    tenant = uuid.UUID(client.get("/auth/me").json()["tenant_id"])
    who = scope(worker.dept)
    register, policy = (_upload(client, worker, n) for n in (REGISTER, POLICY))

    # Tables: one event, one job, an exact figure from formula cells (AC-TSQ-02, AC-TSQ-03).
    assert worker.job(worker.queued(f"tables:{register}")) == "indexed"
    stored = _run(
        "SELECT section->>-1, row_count, (SELECT count(*) FROM jsonb_array_elements(columns) c "
        "WHERE c->>'type' = 'number') FROM data_tables WHERE document_id = :d ORDER BY 2",
        {"d": register},
    )
    assert [tuple(r) for r in stored] == [  # AC-TSQ-01
        ("Sheet: Portfolio summary", 4, 7),
        ("Sheet: Top 20 exposures", 20, 5),
        ("Sheet: Branch exposure", 30, 6),
    ]
    plan = {
        "table": 1,
        "filters": [{"column": "Region", "op": "eq", "values": ["West"]}],
        "aggregates": [{"fn": "sum", "column": "Total"}],
    }
    question = "Total exposure of branches in the West region"
    (hit,) = _ask(worker, SourceKind.TABLE, tenant, question, who, json.dumps(plan))
    assert "| 5387.1 |" in hit.text and hit.citation.filename == REGISTER

    # Graph: off by default, on over HTTP, extracted from the chunks in Qdrant (AC-GRF-02).
    assert worker.job(index_job_id(policy)) == "indexed"
    assert worker.job(worker.queued(f"graph:{policy}")) == "off"
    listed = {d["department_id"]: d for d in client.get("/admin/graph/departments").json()}
    assert not any(d["enabled"] for d in listed.values())
    url = f"/admin/graph/departments/{worker.dept}"
    on = client.put(url, json={"enabled": True})
    assert (on.status_code, on.json()["enabled"], on.json()["documents"]) == (200, True, 2)
    assert worker.job(worker.queued(f"graph-dept:{worker.dept}")) == "queued"
    # One document has chunks, the other is not indexed yet; the backfill passes over it.
    outcomes = [worker.job(worker.queued("graph-backfill:")) for _ in range(3)]
    assert sorted(outcomes) == ["done", "indexed", "waiting"]
    ask = "Which documents refer to LC-POL-009?"
    (hit,) = _ask(worker, SourceKind.GRAPH, tenant, ask, who)
    assert hit.citation.filename == POLICY and "LC-POL-009" in hit.text.partition("\n\n")[2]
    assert _ask(worker, SourceKind.GRAPH, tenant, ask, scope(uuid.uuid4())) == []

    # Deleting the document removes both, and neither is used before the jobs have run.
    assert client.delete(f"/documents/{policy}").status_code in (200, 202, 204)
    assert _ask(worker, SourceKind.GRAPH, tenant, ask, who) == []
    assert worker.job(worker.queued(f"graph:{policy}")) == "removed"
    assert client.put(url, json={"enabled": False}).json()["enabled"] is False
    assert worker.job(worker.queued(f"graph-dept:{worker.dept}")) == "cleared"


def test_ac_grf_01_only_a_super_admin_may_switch(stack: Stack) -> None:
    client, worker = stack
    url = "/admin/graph/departments"
    assert client.put(f"{url}/{uuid.uuid4()}", json={"enabled": True}).status_code == 404
    assert client.put(f"{url}/{worker.dept}", json={}).status_code == 422
    user = {"email": "user@example.com", "password": "user-password-1"}
    assert client.post("/admin/users", json=user).status_code == 201
    token = client.post("/auth/login", json=user).json()["access_token"]
    as_user = {"Authorization": f"Bearer {token}"}
    assert client.get(url, headers=as_user).status_code == 403
    body = {"enabled": True}
    assert client.put(f"{url}/{worker.dept}", json=body, headers=as_user).status_code == 403
    client.headers.pop("Authorization")
    assert client.get(url).status_code == 401
