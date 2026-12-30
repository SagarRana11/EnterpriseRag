"""AC-PII-20, AC-PII-23, spec 023 end to end over HTTP and real Redis: upload, review, approval,
index, search and a chat answer, then a search for the document's personal data in every store.
Only the dense embedder, the reranker and the LLM provider are replaced (external ports)."""

import asyncio
import base64
import json
import logging
import re
import uuid
from collections.abc import AsyncIterator, Iterator, Sequence
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import main
from app.core.ai.llm import ChatMessage
from app.core.guardrails.identifiers import IDENTIFIER
from app.modules.agent.redacting_llm import RedactingLLM
from app.modules.agent.schemas import DoneEvent, TokenEvent, TurnInput
from app.modules.agent.service import AgentService
from app.modules.chunking.service import index_job_id
from app.modules.ingestion import jobs
from app.modules.ingestion.service import IngestionReader
from app.modules.privacy.jobs import pii_evaluate, pii_release
from app.modules.privacy.service import EVALUATE_JOB, RELEASE_JOB
from app.modules.retrieval.service import SearchParams, SearchService
from app.modules.tables.jobs import tables_job
from app.worker import _privacy_startup
from tests.integration.tables_live import scope
from tests.integration.test_auth_schema_live import _run
from tests.integration.test_chunking_e2e_live import JOBS, Worker, stack
from tests.unit.ai_fakes import FakeReranker
from tests.unit.chunking_fakes import FakeEmbedder

__all__ = ["stack"]  # pytest fixture re-export

pytestmark = pytest.mark.integration

Stack = tuple[TestClient, Worker]
JOBS |= {EVALUATE_JOB: pii_evaluate, RELEASE_JOB: pii_release}
KEPT, MASKED, MARKED = "Priya Sharma", "Rahul Verma", "Zubinko"
SECRETS = (MASKED, MARKED, "ABCPV1234F", "98765 43210", "rahul.verma@meridora.com")
BODY = f"""# Leave approval

The leave policy is owned by {KEPT}. Requests of ten days or more need a second signature.

The request of {MASKED} (PAN ABCPV1234F, phone +91 98765 43210, rahul.verma@meridora.com) was
approved. {MARKED} keeps the paper file.

| Team | Days | Contact |
|---|---|---|
| Payroll | 12 | {MASKED} |
| Audit | 7 | {MASKED} |
"""


@pytest.fixture
def privacy_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PII_REVIEW_ENABLED", "true")
    monkeypatch.setenv("PII_DATA_KEYS", base64.b64encode(b"e" * 32).decode())


@pytest.fixture
def reviewed(privacy_on: None, stack: Stack) -> Iterator[Stack]:
    client, worker = stack
    worker.ctx["risk_llm"] = None
    worker.ctx["collection_provisioner"] = None
    _privacy_startup(worker.ctx, worker.settings)
    yield client, worker
    _run("DELETE FROM document_versions")


class Cloud:
    model = "cloud"

    def __init__(self) -> None:
        self.seen: list[str] = []

    async def complete(self, messages: Sequence[ChatMessage], max_tokens: int | None = None) -> str:
        self.seen.append("\n".join(m.content for m in messages))
        return "ok"

    async def complete_json(
        self, messages: Sequence[ChatMessage], schema: Any, max_tokens: int | None = None
    ) -> Any:
        self.seen.append("\n".join(m.content for m in messages))
        return schema.model_validate_json('{"intent": "knowledge"}')

    async def stream(
        self, messages: Sequence[ChatMessage], max_tokens: int | None = None
    ) -> AsyncIterator[str]:
        text = "\n".join(m.content for m in messages)
        self.seen.append(text)
        who = [KEPT] if KEPT in text else []
        who += dict.fromkeys(m[0] for m in IDENTIFIER.finditer(text))
        for ch in f"It is owned by {' and '.join(who)} [1].\nOUTCOME: answered":
            yield ch


def _groups(client: TestClient, review: str) -> dict[str, Any]:
    out = client.get(f"/privacy/reviews/{review}/groups?limit=100")
    assert out.status_code == 200, out.text
    return {g["value"]: g for g in out.json()["groups"]}


def _post(client: TestClient, path: str, body: Any, code: int = 200) -> Any:
    out = client.post(f"/privacy{path}", json=body)
    assert out.status_code == code, out.text
    return out.json()


def _indexed(worker: Worker, tenant: uuid.UUID, doc: uuid.UUID) -> dict[str, int]:
    """AC-PII-07: also when the job for tables runs early. The graph reads the same active
    version as the two indexes; no graph facts are made here."""
    worker.ctx["tables_settings"] = worker.settings
    worker.run(tables_job(worker.ctx, str(tenant), str(doc)))
    ((rows,),) = _run(
        "SELECT count(*) FROM data_table_rows r JOIN data_tables t ON t.id = r.table_id"
        " WHERE t.document_id = :d",
        {"d": doc},
    )
    ((chunks,),) = _run(
        "SELECT coalesce(sum(chunk_count), 0) FROM chunk_index_state WHERE document_id = :d",
        {"d": doc},
    )
    return {"chunks": int(str(chunks)), "rows": int(str(rows))}


def test_upload_to_answer_and_no_personal_data_left_behind(
    reviewed: Stack, caplog: pytest.LogCaptureFixture
) -> None:
    client, worker = reviewed
    caplog.set_level(logging.DEBUG)
    tenant = uuid.UUID(client.get("/auth/me").json()["tenant_id"])
    names = {c["name"]: c["id"] for c in client.get("/privacy/categories").json()}
    up = client.post(
        "/documents",
        files={"file": (f"Leave {MASKED}.md", BODY.encode())},
        data={"departments": str(worker.dept), "category": names["HR"]},
    )
    assert up.status_code == 202, up.text
    doc, version = (uuid.UUID(up.json()[k]) for k in ("document_id", "version_id"))
    assert worker.job(jobs.job_id(version)) == "awaiting_review"

    # Nothing is searchable before the approval.
    detail = client.get(f"/documents/{doc}").json()
    assert detail["versions"][0]["status"] == "awaiting_review"
    review = detail["versions"][0]["review"]["review_id"]
    index_id = index_job_id(doc)
    redis = worker.ctx["redis"]
    assert worker.run(redis.get(f"arq:job:{index_id}")) is None
    assert _indexed(worker, tenant, doc) == {"chunks": 0, "rows": 0}

    found = _groups(client, review)
    assert {KEPT, MASKED} <= set(found), found.keys()
    rev = client.get(f"/privacy/reviews/{review}").json()["revision"]
    body = {"revision": rev, "group": found[KEPT]["group"], "wrong": True}
    rev = _post(client, f"/reviews/{review}/corrections", body)["revision"]
    parts = client.get(f"/privacy/reviews/{review}/elements?limit=100").json()["parts"]
    part = next(p for p in parts if MARKED in p["text"])
    start = part["text"].index(MARKED) + part["offset"]
    mark = {"at": part["at"], "start": start, "end": start + len(MARKED), "entity": "PERSON"}
    rev = _post(client, f"/reviews/{review}/marks", {"revision": rev, **mark})["revision"]
    _post(client, f"/reviews/{review}/approve", {"revision": rev}, 202)
    assert worker.job(worker.queued(f"{RELEASE_JOB}:{review}")) == "released"
    assert worker.job(index_id) == "indexed"
    after = _indexed(worker, tenant, doc)
    assert after["chunks"] > 0 and after["rows"] == 2

    # Search and chat, wired as main.py does with a cloud provider.
    redactor = main.app.state.guardrails_service._redactor
    reader = IngestionReader(worker.ctx["db_engine"], worker.settings)
    from app.core.ai.sparse import FastEmbedBm25
    from app.modules.chunking.service import QdrantIndexSearch

    search = SearchService(
        embedder=FakeEmbedder(dim=8),
        sparse=FastEmbedBm25(),
        index=QdrantIndexSearch(worker.store),
        reranker=FakeReranker(),
        redactor=redactor,
        params=SearchParams(prefetch=10, candidates=10, final_k=4, mmr_lambda=0.7),
        reviewed=reader.reviewed,
    )
    cloud = Cloud()
    guard = main.app.state.guardrails_service
    agent = AgentService(
        RedactingLLM(cloud, redactor), search, guard=guard, reviewed=reader.reviewed
    )
    question = "I am Rahul Verma. Who owns the leave policy?"
    turn = TurnInput(tenant_id=tenant, message=question, session_id="e2e", scope=scope(worker.dept))

    async def ask() -> list[Any]:
        return [e async for e in agent.run_turn(turn)]

    events = worker.run(ask())
    answer = "".join(e.text for e in events if isinstance(e, TokenEvent))
    done = events[-1]
    assert isinstance(done, DoneEvent) and done.citations, events
    sent = "\n".join(cloud.seen)
    assert KEPT in sent and KEPT in answer and KEPT in done.answer
    for value in SECRETS:
        assert value not in sent and value not in answer
        # The question itself goes back to the person who typed it.
        assert value not in done.model_dump_json(exclude={"standalone_query"})

    _nothing_left(client, worker, doc, caplog)


def _nothing_left(
    client: TestClient, worker: Worker, doc: uuid.UUID, caplog: pytest.LogCaptureFixture
) -> None:
    """AC-PII-23, NFR-PII-04: logs, metrics, Redis, Postgres, Qdrant and the object store."""
    secrets = (*SECRETS, "Rahul", "Verma")

    def clean(where: str, text: str) -> None:
        for value in secrets:
            at = text.find(value)
            assert at < 0, (where, value, text[max(0, at - 80) : at + 40])

    lines = [(r.name, r.levelname, json.dumps(r.__dict__, default=str)) for r in caplog.records]
    assert {(n, level) for n, level, x in lines if any(v in x for v in secrets)} == set()
    metrics = client.get("/metrics")
    clean("metrics", metrics.text)

    async def redis_text() -> str:
        redis = worker.ctx["redis"]
        out = []
        for key in await redis.keys("*"):
            kind = (await redis.type(key)).decode()
            if kind == "string":
                out.append(repr(await redis.get(key)))
            elif kind == "zset":
                out.append(repr(await redis.zrange(key, 0, -1)))
            elif kind == "hash":
                out.append(repr(await redis.hgetall(key)))
            out.append(repr(key))
        return "\n".join(out)

    clean("redis", worker.run(redis_text()))
    tables = _run(
        "SELECT table_name FROM information_schema.tables WHERE table_schema = current_schema()"
        " AND table_type = 'BASE TABLE'"
    )
    assert len(tables) > 20
    for (table,) in tables:
        rows = _run(f'SELECT t::text FROM "{table}" t')  # noqa: S608
        clean(str(table), "\n".join(str(r[0]) for r in rows))

    async def stored() -> dict[str, bytes]:
        store = worker.ctx["object_store"]
        inner = getattr(store, "_inner", store)
        listed = await asyncio.to_thread(
            inner._client.list_objects_v2, Bucket=inner._bucket, Prefix=""
        )
        # Other tests use the same bucket, with documents that keep such values on purpose.
        keys = [o["Key"] for o in listed["Contents"] if str(doc) in o["Key"]]
        return {k: await inner.get_bytes(k) for k in keys}

    files = worker.run(stored())
    assert {k.rsplit("/", 1)[-1] for k in files} >= {
        "original",
        "review.bin",
        "parsed.json",
    } or len(files) >= 3, files.keys()
    for key, data in files.items():
        clean(key, data.decode("latin-1"))
        assert not re.search(r"Rahul|Verma", key)
