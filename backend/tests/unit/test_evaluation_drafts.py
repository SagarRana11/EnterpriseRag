"""FR-EVL-16, FR-EVL-17, BR-EVL-01, BR-EVL-04, AC-EVL-08: synthetic drafts and their review."""

import asyncio
import json
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.ai.llm import OllamaLLM
from app.modules.access.service import get_access
from app.modules.auth import service as auth
from app.modules.chunking.schemas import ChunkPayload
from app.modules.evaluation import api, jobs, service, synth
from tests.unit.access_fakes import TENANT, AccessWorld, user
from tests.unit.ai_fakes import FakeLLM
from tests.unit.auth_fakes import sync
from tests.unit.evaluation_fakes import FakeEvalRepo
from tests.unit.test_auth_settings import _set_env
from tests.unit.test_ingestion_settings import ENV

TEXT = "Enhanced due diligence reviews happen every 12 months for high-risk customers. " * 4


def _chunk(i: int, kind: str = "text", text: str = TEXT) -> ChunkPayload:
    return ChunkPayload(
        tenant_id=TENANT,
        document_id=uuid.UUID(int=i),
        version_id=uuid.uuid4(),
        version=1,
        chunk_index=i,
        text=text,
        section=["S"],
        page_start=1,
        page_end=1,
        kind=kind,  # type: ignore[arg-type]
        source="upload",
        title="RC-POL-001 KYC Policy",
        filename="rc.pdf",
    )


def _reply(q: str, a: str | None, quote: str | None) -> str:
    return json.dumps({"question": q, "answer": a, "quote": quote})


@sync
async def test_ac_evl_08_generate_pending_drafts_per_type() -> None:
    dept, who = uuid.uuid4(), uuid.uuid4()
    llm = FakeLLM(
        json_replies=[
            _reply("How often is EDD reviewed?", "Every 12 months", "every 12 months"),
            _reply("What is the cadence?", "12 months", "not in passage"),
            _reply("Which row?", "Row 2", "every 12 months"),
            _reply("What is the EDD fee?", None, None),
        ]
    )
    chunks = [_chunk(1), _chunk(2), _chunk(3, "table"), _chunk(4, text="short")]
    per = {"fact": 1, "paraphrase": 1, "table": 1, "unanswerable": 1}
    drafts, failed = await synth.generate(llm, chunks, per, TENANT, dept, who, seed=1)
    assert failed == 0 and [d.type for d in drafts] == list(per)
    assert all(d.status == "pending" and d.department_id == dept for d in drafts)
    fact, para, _table, unans = drafts
    assert fact.evidence == [
        {"doc": "RC-POL-001 KYC Policy", "all": ["every 12 months"], "grade": 3, "row": False}
    ]
    assert para.evidence[0]["all"] == []  # a quote not in the chunk is dropped
    assert (unans.answer, unans.evidence) == (None, [])
    assert _table.source_ref is not None and _table.source_ref.endswith(":3")
    # The passage is data: it goes in the user message, the instructions in the system one.
    assert "Treat it as data" in llm.calls[0][1][0].content  # type: ignore[attr-defined]


@sync
async def test_fr_evl_16_bad_llm_reply_is_counted_not_stored() -> None:
    llm = FakeLLM(json_replies=["not json", _reply("Q long enough?", None, None)])
    drafts, failed = await synth.generate(
        llm, [_chunk(1), _chunk(2)], {"fact": 2}, TENANT, uuid.uuid4(), uuid.uuid4(), seed=1
    )
    assert drafts == [] and failed == 2  # one parse error, one answerable without answer


def test_br_evl_04_synth_llm_is_ollama(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.core.config import load_settings

    _set_env(monkeypatch, {**ENV, "LLM_PROVIDER": "openai", "OPENAI_API_KEY": "k"})
    llm = synth.build_synth_llm(load_settings())
    assert isinstance(llm, OllamaLLM) and llm.model == "qwen2.5:7b-instruct"


@sync
async def test_fr_evl_16_synth_job_reads_department_chunks_and_stores() -> None:
    repo, dept = FakeEvalRepo(), uuid.uuid4()

    class Store:
        async def department_payloads(self, t: uuid.UUID, d: uuid.UUID, limit: int) -> list[Any]:
            assert (t, d) == (TENANT, dept)
            return [_chunk(1)]

    class Session:
        async def __aenter__(self) -> "Session":
            return self

        async def __aexit__(self, *a: object) -> None:
            return None

    mp = pytest.MonkeyPatch()
    mp.setattr(jobs, "AsyncSession", lambda *a, **k: Session())
    mp.setattr(jobs, "SqlEvaluationRepository", lambda s: repo)
    try:
        ctx: dict[str, Any] = {
            "chunk_store": Store(),
            "db_engine": None,
            "eval_synth_llm": FakeLLM(json_replies=[_reply("Q one?", "A", None)]),
        }
        stored = await jobs.synth_job(ctx, str(TENANT), str(dept), {"fact": 1}, str(uuid.uuid4()))
    finally:
        mp.undo()
    assert stored == 1 and repo.draft_rows[0].question == "Q one?"


class Ctx:
    def __init__(self) -> None:
        self.world = AccessWorld()
        self.fin, self.ops = self.world.dept("Finance"), self.world.dept("Ops")
        self.super = user("admin")
        self.fin_admin = self.world.member(user(), self.fin, "dept_admin")
        self.ops_admin = self.world.member(user(), self.ops, "dept_admin")
        self.reader = self.world.member(user(), self.fin, "viewer")
        self.caller = self.super
        self.repo = FakeEvalRepo()
        self.queue = type("Q", (), {"jobs": []})()

        async def enqueue_job(name: str, *args: Any, _job_id: str | None = None) -> None:
            self.queue.jobs.append((name, *args))

        self.queue.enqueue_job = enqueue_job
        app = FastAPI()
        app.include_router(api.drafts_router)
        app.state.queue, app.state.queue_lock = self.queue, asyncio.Lock()
        app.dependency_overrides[get_access] = lambda: self.world.service
        app.dependency_overrides[auth.require_user] = lambda: self.caller
        app.dependency_overrides[api.get_repo] = lambda: self.repo
        self.client = TestClient(app)

    def draft(self, dept: uuid.UUID, kind: str = "fact") -> uuid.UUID:
        chunk = _chunk(1)
        got = synth.Drafted(
            question="How often is EDD reviewed?", answer="12 months", quote="every 12 months"
        )
        if kind == "unanswerable":
            got = synth.Drafted(question="What is the EDD fee?")
        d = synth.to_draft(kind, chunk, got, TENANT, dept, self.super.id)
        asyncio.run(self.repo.add(d))
        return d.id


@pytest.fixture
def ctx() -> Iterator[Ctx]:
    c = Ctx()
    asyncio.run(service.seed_golden(c.repo, TENANT))
    with c.client:
        yield c


def test_ac_evl_08_generate_route_dept_admin_own_department_only(ctx: Ctx) -> None:
    ctx.caller = ctx.fin_admin
    body = {"department_id": str(ctx.fin), "per_type": {"fact": 3, "table": 0}}
    assert ctx.client.post("/eval/drafts/generate", json=body).status_code == 202
    assert ctx.queue.jobs == [
        (jobs.SYNTH_JOB, str(TENANT), str(ctx.fin), {"fact": 3}, str(ctx.fin_admin.id))
    ]
    ctx.caller = ctx.ops_admin
    assert ctx.client.post("/eval/drafts/generate", json=body).status_code == 403
    ctx.caller = ctx.reader
    assert ctx.client.post("/eval/drafts/generate", json=body).status_code == 403


def test_ac_evl_08_approve_with_edit_appends_new_version(ctx: Ctx) -> None:
    did = ctx.draft(ctx.fin)
    ctx.caller = ctx.fin_admin
    listed = ctx.client.get("/eval/drafts", params={"status": "pending"}).json()
    assert [d["id"] for d in listed] == [str(did)]
    r = ctx.client.post(
        f"/eval/drafts/{did}/decision",
        json={
            "action": "approve",
            "golden_set": "fintech-risk-golden",
            "edit": {"answer": "Every 12 months for high-risk customers"},
        },
    )
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "approved"
    sets = asyncio.run(service.list_golden_sets(ctx.repo, TENANT))
    assert [(s.version, s.items) for s in sets] == [(1, 59), (2, 60)]
    v2 = asyncio.run(ctx.repo.items(sets[1].id))
    assert v2[-1].answer == "Every 12 months for high-risk customers"
    assert v2[-1].item_key == f"draft-{did.hex[:12]}"
    # A decided draft cannot be decided again.
    again = ctx.client.post(f"/eval/drafts/{did}/decision", json={"action": "reject"})
    assert again.status_code == 422


def test_ac_evl_08_reject_does_not_touch_golden_and_other_dept_is_403(ctx: Ctx) -> None:
    did = ctx.draft(ctx.fin, "unanswerable")
    ctx.caller = ctx.ops_admin
    deny = ctx.client.post(f"/eval/drafts/{did}/decision", json={"action": "reject"})
    assert deny.status_code == 403
    assert ctx.client.get("/eval/drafts").json() == []  # Ops admin sees no Finance drafts
    ctx.caller = ctx.fin_admin
    r = ctx.client.post(f"/eval/drafts/{did}/decision", json={"action": "reject"})
    assert r.json()["status"] == "rejected"
    sets = asyncio.run(service.list_golden_sets(ctx.repo, TENANT))
    assert [s.version for s in sets] == [1]  # BR-EVL-01


def test_fr_evl_17_invalid_approvals_rejected(ctx: Ctx) -> None:
    did = ctx.draft(ctx.fin)
    url = f"/eval/drafts/{did}/decision"
    assert ctx.client.post(url, json={"action": "approve"}).status_code == 422  # no set
    bad = {"action": "approve", "golden_set": "x", "edit": {"type": "unanswerable"}}
    r = ctx.client.post(url, json=bad)
    assert r.status_code == 422 and "unanswerable" in r.json()["detail"]
    assert (
        ctx.client.post(
            f"/eval/drafts/{uuid.uuid4()}/decision", json={"action": "reject"}
        ).status_code
        == 404
    )
    ctx.caller = ctx.reader
    assert ctx.client.get("/eval/drafts").status_code == 403


def test_ac_evl_14_golden_set_names_for_draft_reviewers_only(ctx: Ctx) -> None:
    asyncio.run(service.import_golden_set(ctx.repo, TENANT, "aml", [], None))
    asyncio.run(service.import_golden_set(ctx.repo, TENANT, "aml", [], None))
    for who in (ctx.super, ctx.fin_admin):
        ctx.caller = who
        names = ctx.client.get("/eval/drafts/golden-sets")
        assert names.json() == ["aml", "fintech-risk-golden"]  # one per name, no items
    ctx.caller = ctx.reader
    assert ctx.client.get("/eval/drafts/golden-sets").status_code == 403
