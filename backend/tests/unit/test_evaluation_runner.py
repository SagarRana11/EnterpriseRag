"""FR-EVL-03, FR-EVL-04, FR-EVL-10, BR-EVL-02, BR-EVL-03, NFR-EVL-02, AC-EVL-02, AC-EVL-06:
runner orchestration, lifecycle, summary, resume, and the run routes."""

import asyncio
import uuid
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from arq import Retry
from arq.jobs import JobStatus
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.modules.access.schemas import Classification, Scope, ScopeEntry
from app.modules.access.service import get_access
from app.modules.agent.schemas import (
    AgentCitation,
    AgentEvent,
    DoneEvent,
    ErrorEvent,
    Intent,
    Outcome,
    StepEvent,
    TurnInput,
)
from app.modules.auth import service as auth
from app.modules.evaluation import api, jobs, service
from app.modules.evaluation.judge import Judge
from app.modules.evaluation.models import EvalRun
from app.modules.evaluation.runner import execute_run
from app.modules.evaluation.schemas import RunStatus
from tests.unit.access_fakes import AccessWorld, user
from tests.unit.ai_fakes import FakeLLM
from tests.unit.auth_fakes import sync
from tests.unit.evaluation_fakes import FakeEvalRepo

TENANT = uuid.UUID("00000000-0000-0000-0000-000000000001")
ADMIN = uuid.uuid4()


def _cit(title: str, text: str) -> AgentCitation:
    return AgentCitation(
        n=1,
        document_id=uuid.uuid4(),
        title=title,
        filename=f"{title}.pdf",
        version=1,
        section=["S"],
        page_start=1,
        page_end=1,
        score=0.9,
        text=text,
    )


class FakeAgent:
    """Answers each golden question from a script; `fail_on` raises mid-run (MD-11)."""

    def __init__(self, script: dict[str, DoneEvent | None], fail_on: str | None = None) -> None:
        self.script = script
        self.fail_on = fail_on
        self.turns: list[TurnInput] = []

    async def run_turn(self, turn: TurnInput) -> AsyncIterator[AgentEvent]:
        self.turns.append(turn)
        if turn.message == self.fail_on:
            raise RuntimeError("agent crashed")
        yield StepEvent(name="searching")
        done = self.script.get(turn.message)
        if done is None:
            yield ErrorEvent(message="down")
            return
        yield done


class ConstJudge(FakeLLM):
    """Every judge call scores 0.5, except a failure on a chosen answer (AC-EVL-04)."""

    def __init__(self, fail_answer: str | None = None) -> None:
        super().__init__()
        self.fail_answer = fail_answer

    async def complete_json(self, messages, schema, max_tokens=None):  # type: ignore[no-untyped-def]
        from app.core.ai.llm import LLMUnavailable

        if self.fail_answer and self.fail_answer in messages[1].content:
            raise LLMUnavailable
        return schema(score=0.5, reason="half")


async def _setup(repo: FakeEvalRepo) -> tuple[EvalRun, list[Any]]:
    await service.seed_golden(repo, TENANT)
    scope = Scope(
        entries=(
            ScopeEntry(department_id=uuid.uuid4(), classifications=(Classification.INTERNAL,)),
        )
    )
    run = await service.start_run(repo, TENANT, ADMIN, "fintech-risk-golden", None, scope, "t")
    return run, await repo.items(run.golden_set_id)


def _script(items: list[Any]) -> dict[str, DoneEvent | None]:
    """Answerable items answer and cite their main evidence; unanswerable items refuse, except
    the first one, which answers (a gate failure); the first fact item's turn errors."""
    script: dict[str, DoneEvent | None] = {}
    first_unans = next(i for i in items if i.type == "unanswerable")
    first_fact = next(i for i in items if i.type == "fact")
    for it in items:
        if it is first_fact:
            script[it.question] = None
        elif it.type == "unanswerable":
            outcome = Outcome.ANSWERED if it is first_unans else Outcome.NO_INFO
            script[it.question] = DoneEvent(intent=Intent.KNOWLEDGE, outcome=outcome, answer="n/a")
        else:
            ev = next(e for e in it.evidence if e["grade"] == 3)
            text = " ".join(ev["all"])
            script[it.question] = DoneEvent(
                intent=Intent.KNOWLEDGE,
                outcome=Outcome.ANSWERED,
                answer=f"answer {it.item_key}",
                citations=[_cit(ev["doc"], text)],
            )
    return script


@sync
async def test_ac_evl_02_run_stores_59_results_and_summary() -> None:
    repo = FakeEvalRepo()
    run, items = await _setup(repo)
    agent = FakeAgent(_script(items))
    second = next(i for i in items[1:] if i.type != "unanswerable")
    await execute_run(repo, run, agent, Judge(ConstJudge(f"answer {second.item_key}"), 5))

    assert run.status == RunStatus.DONE and run.finished_at is not None
    results = await repo.results(run.id)
    assert len(results) == 59
    # FR-EVL-04: fresh turns with the run scope and the starter as user.
    assert all(t.recent == [] and t.summary is None for t in agent.turns)
    assert {t.user_id for t in agent.turns} == {ADMIN}
    assert agent.turns[0].scope == Scope.model_validate(run.scope)

    s = run.summary
    assert s is not None and s["items"] == 59
    # Hand-computed: 53 answerable, 1 errored turn (refusal 0, citation 0), 6 unanswerable
    # with 1 answered. Refusal = (52 + 5) / 59. Citation = 52 / 53.
    assert s["means"]["refusal"] == round(57 / 59, 4)
    assert s["means"]["citation_accuracy"] == round(52 / 53, 4)
    assert s["answered_unanswerable"] == 1
    # Faithfulness: answered turns only (52 answerable + 1 answered unanswerable), 0 for the
    # one without citations; one item's two judge calls failed (AC-EVL-04, excluded).
    assert s["errors"] == 2
    assert s["means"]["faithfulness"] == round((51 * 0.5 + 0.0) / 52, 4)
    assert s["means"]["correctness"] == 0.5
    assert s["by_type"]["unanswerable"]["items"] == 6
    assert s["latency_ms"]["p50"] is not None


@sync
async def test_ac_evl_06_crashed_run_resumes_without_duplicates() -> None:
    repo = FakeEvalRepo()
    run, items = await _setup(repo)
    script = _script(items)
    crash = items[20].question
    with pytest.raises(RuntimeError):
        await execute_run(repo, run, FakeAgent(script, fail_on=crash), Judge(ConstJudge(), 5))
    assert run.status == RunStatus.RUNNING and len(await repo.results(run.id)) == 20

    again = FakeAgent(script)
    await execute_run(repo, run, again, Judge(ConstJudge(), 5))
    assert len(again.turns) == 39  # only the unfinished items
    results = await repo.results(run.id)
    assert len(results) == 59 and len({r.item_id for r in results}) == 59
    assert run.status == RunStatus.DONE


@sync
async def test_br_evl_02_done_run_is_not_rescored() -> None:
    repo = FakeEvalRepo()
    run, items = await _setup(repo)
    await execute_run(repo, run, FakeAgent(_script(items)), Judge(ConstJudge(), 5))
    summary = dict(run.summary or {})
    agent = FakeAgent(_script(items))
    await execute_run(repo, run, agent, Judge(ConstJudge(), 5))
    assert agent.turns == [] and run.summary == summary


@sync
async def test_nfr_evl_02_concurrency_bounds_parallel_turns() -> None:
    repo = FakeEvalRepo()
    run, items = await _setup(repo)
    live = peak = 0

    class Counting(FakeAgent):
        async def run_turn(self, turn: TurnInput) -> AsyncIterator[AgentEvent]:
            nonlocal live, peak
            live += 1
            peak = max(peak, live)
            await asyncio.sleep(0.001)
            live -= 1
            async for e in super().run_turn(turn):
                yield e

    await execute_run(repo, run, Counting(_script(items)), Judge(ConstJudge(), 5), concurrency=2)
    assert peak == 2 and len(await repo.results(run.id)) == 59


@sync
async def test_job_retries_then_marks_failed_on_last_try() -> None:
    repo = FakeEvalRepo()
    run, items = await _setup(repo)

    class Session:
        async def __aenter__(self) -> "Session":
            return self

        async def __aexit__(self, *a: object) -> None:
            return None

        async def rollback(self) -> None:
            return None

    agent = FakeAgent(_script(items), fail_on=items[0].question)
    ctx: dict[str, Any] = {"eval_agent": agent, "eval_judge": Judge(ConstJudge(), 5)}
    ctx |= {"eval_concurrency": 1, "db_engine": None, "job_try": 1}
    mp = pytest.MonkeyPatch()
    mp.setattr(jobs, "AsyncSession", lambda *a, **k: Session())
    mp.setattr(jobs, "SqlEvaluationRepository", lambda s: repo)
    try:
        with pytest.raises(Retry) as retry:  # Arq re-queues only on Retry
            await jobs.run_eval_job(ctx, str(run.id), str(TENANT))
        assert retry.value.defer_score == jobs.RUN_RETRY_BASE_S * 1000
        assert run.status == RunStatus.RUNNING
        ctx["job_try"] = jobs.RUN_MAX_TRIES
        await jobs.run_eval_job(ctx, str(run.id), str(TENANT))
        assert (run.status, run.error) == (RunStatus.FAILED, "RuntimeError")
    finally:
        mp.undo()


class FakeQueue:
    def __init__(self) -> None:
        self.jobs: list[tuple[Any, ...]] = []

    async def enqueue_job(self, name: str, *args: Any, _job_id: str | None = None) -> None:
        self.jobs.append((name, *args, _job_id))


class Ctx:
    def __init__(self) -> None:
        self.world = AccessWorld()
        self.repo = FakeEvalRepo()
        self.queue = FakeQueue()
        self.caller = user("admin")
        app = FastAPI()
        app.include_router(api.router)
        app.state.queue, app.state.queue_lock = self.queue, asyncio.Lock()
        app.dependency_overrides[get_access] = lambda: self.world.service
        app.dependency_overrides[auth.require_user] = lambda: self.caller
        app.dependency_overrides[api.get_repo] = lambda: self.repo
        self.client = TestClient(app)


@pytest.fixture
def ctx() -> Iterator[Ctx]:
    c = Ctx()
    asyncio.run(service.seed_golden(c.repo, TENANT))
    with c.client:
        yield c


def test_fr_evl_03_start_run_enqueues_and_returns_pending(ctx: Ctx) -> None:
    fin = ctx.world.dept("Finance")
    r = ctx.client.post(
        "/admin/eval/runs",
        json={"golden_set": "fintech-risk-golden", "departments": [str(fin)], "label": "b1"},
    )
    assert r.status_code == 202, r.text
    body = r.json()
    assert (body["status"], body["label"]) == ("pending", "b1")
    assert ctx.queue.jobs == [(jobs.RUN_JOB, body["id"], str(TENANT), f"eval-run:{body['id']}")]
    stored = ctx.repo.runs_by_id[uuid.UUID(body["id"])]
    assert str(fin) in str(stored.scope)
    # BR-EVL-03: naming departments is a cross-department read, audited at start.
    assert "cross_department_search" in ctx.world.audit.kinds()
    got = ctx.client.get(f"/admin/eval/runs/{body['id']}")
    assert got.json()["status"] == "pending"
    assert ctx.client.get(f"/admin/eval/runs/{body['id']}/results").json() == []


def test_fr_evl_03_unknown_set_404_unknown_run_404_and_bad_department_403(ctx: Ctx) -> None:
    assert ctx.client.post("/admin/eval/runs", json={"golden_set": "nope"}).status_code == 404
    assert ctx.client.get(f"/admin/eval/runs/{uuid.uuid4()}").status_code == 404
    r = ctx.client.post(
        "/admin/eval/runs",
        json={"golden_set": "fintech-risk-golden", "departments": [str(uuid.uuid4())]},
    )
    assert r.status_code == 403 and ctx.queue.jobs == []


def test_ac_evl_12_runs_listed_newest_first_with_golden_set_and_tenant_only(ctx: Ctx) -> None:
    for label in ("first", "second"):
        body = {"golden_set": "fintech-risk-golden", "label": label}
        assert ctx.client.post("/admin/eval/runs", json=body).status_code == 202
    listed = ctx.client.get("/admin/eval/runs").json()
    assert [r["label"] for r in listed] == ["second", "first"]
    assert (listed[0]["golden_set"], listed[0]["golden_version"]) == ("fintech-risk-golden", 1)
    assert len(ctx.client.get("/admin/eval/runs", params={"limit": 1}).json()) == 1
    ctx.caller = user("admin", tenant_id=uuid.uuid4())
    assert ctx.client.get("/admin/eval/runs").json() == []


def test_evl_security_run_routes_super_admin_only(ctx: Ctx) -> None:
    ctx.caller = user("user")
    assert ctx.client.get("/admin/eval/runs").status_code == 403
    assert ctx.client.post("/admin/eval/runs", json={"golden_set": "x"}).status_code == 403
    assert ctx.client.get(f"/admin/eval/runs/{uuid.uuid4()}").status_code == 403


def test_evl_run_of_other_tenant_is_404(ctx: Ctx) -> None:
    other = EvalRun(
        id=uuid.uuid4(),
        tenant_id=uuid.uuid4(),
        golden_set_id=uuid.uuid4(),
        label="",
        scope={},
        status="pending",
        started_by=uuid.uuid4(),
    )
    ctx.repo.runs_by_id[other.id] = other
    assert ctx.client.get(f"/admin/eval/runs/{other.id}").status_code == 404


def test_fr_evl_11_report_route_json_and_markdown_with_baseline(ctx: Ctx) -> None:
    from app.core.config import Settings

    ctx.client.app.state.settings = Settings.model_construct(  # type: ignore[attr-defined]
        eval_gate_max_drop=0.05, eval_judge_trusted=False
    )

    async def two_runs() -> tuple[uuid.UUID, uuid.UUID]:
        ids = []
        for _ in range(2):
            run = await service.start_run(
                ctx.repo, TENANT, ADMIN, "fintech-risk-golden", None, Scope(), "r"
            )
            items = await ctx.repo.items(run.golden_set_id)
            await execute_run(ctx.repo, run, FakeAgent(_script(items)), Judge(ConstJudge(), 5))
            ids.append(run.id)
        return ids[0], ids[1]

    ctx.caller = user("admin", tenant_id=TENANT)
    base, cur = asyncio.run(two_runs())
    r = ctx.client.get(f"/admin/eval/runs/{cur}/report", params={"baseline": str(base)})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["baseline"] == str(base) and body["gate"]["deltas"]["refusal"] == 0.0
    assert body["gate"]["passed"] is False  # the script answers one unanswerable item
    md = ctx.client.get(f"/admin/eval/runs/{cur}/report", params={"format": "md"})
    assert md.headers["content-type"].startswith("text/markdown") and "Gate: **FAIL**" in md.text
    assert ctx.client.get(f"/admin/eval/runs/{uuid.uuid4()}/report").status_code == 404


@sync
async def test_md_10_last_try_reloads_run_after_rollback_then_fails_it() -> None:
    """A real rollback expires loaded rows; the job must reload the run before fail_run."""
    repo = FakeEvalRepo()
    run, items = await _setup(repo)
    stale = EvalRun(
        **{
            c: getattr(run, c)
            for c in ("id", "tenant_id", "golden_set_id", "label", "scope", "status", "started_by")
        }
    )

    class Session:
        async def __aenter__(self) -> "Session":
            return self

        async def __aexit__(self, *a: object) -> None:
            return None

        async def rollback(self) -> None:
            stale.status = "expired"  # stands in for an expired attribute

    gets = 0
    real_get = service.get_run

    async def counting_get(*a: Any) -> EvalRun:
        nonlocal gets
        gets += 1
        return stale if gets == 1 else await real_get(*a)

    agent = FakeAgent(_script(items), fail_on=items[0].question)
    ctx: dict[str, Any] = {"eval_agent": agent, "eval_judge": Judge(ConstJudge(), 5)}
    ctx |= {"eval_concurrency": 1, "db_engine": None, "job_try": jobs.RUN_MAX_TRIES}
    mp = pytest.MonkeyPatch()
    mp.setattr(jobs, "AsyncSession", lambda *a, **k: Session())
    mp.setattr(jobs, "SqlEvaluationRepository", lambda s: repo)
    mp.setattr(service, "get_run", counting_get)
    try:
        await jobs.run_eval_job(ctx, str(run.id), str(TENANT))
    finally:
        mp.undo()
    assert gets == 2 and (run.status, run.error) == (RunStatus.FAILED, "RuntimeError")


class SlowCommitRepo(FakeEvalRepo):
    """A real database commit yields to the loop; answers from a fast agent pile up meanwhile."""

    async def commit(self) -> None:
        await asyncio.sleep(0.01)
        await super().commit()


@sync
async def test_ac_evl_06_item_failure_keeps_answered_checkpoints() -> None:
    repo = SlowCommitRepo()
    run, items = await _setup(repo)
    script = _script(items)
    agent = FakeAgent(script, fail_on=items[10].question)
    with pytest.raises(RuntimeError):
        await execute_run(repo, run, agent, Judge(ConstJudge(), 5))
    assert len(agent.turns) == 11  # no item starts after the failure
    assert len(await repo.results(run.id)) == 10 and repo.commits >= 10


@pytest.mark.parametrize(
    ("age", "in_queue", "resumed", "status"),
    [
        (timedelta(hours=2), False, True, RunStatus.RUNNING),
        (timedelta(days=6), False, False, RunStatus.FAILED),
        (timedelta(days=6), True, False, RunStatus.RUNNING),  # its job still waits or works
        (timedelta(minutes=1), False, False, RunStatus.RUNNING),  # may not be queued yet
    ],
)
@sync
async def test_ac_evl_15_run_without_a_job_resumes_or_fails(
    monkeypatch: pytest.MonkeyPatch, age: timedelta, in_queue: bool, resumed: bool, status: str
) -> None:
    repo, queue, now = FakeEvalRepo(), FakeQueue(), datetime.now(UTC)
    run, _ = await _setup(repo)
    run.status, run.created_at = RunStatus.RUNNING, now - age

    class FakeJob:
        def __init__(self, job_id: str, redis: Any) -> None:
            assert (job_id, redis) == (jobs.run_job_id(run.id), queue)

        async def status(self) -> JobStatus:
            return JobStatus.in_progress if in_queue else JobStatus.not_found

    monkeypatch.setattr(jobs, "Job", FakeJob)
    await jobs.recover_lost_runs(repo, queue, now)
    job = (jobs.RUN_JOB, str(run.id), str(TENANT), jobs.run_job_id(run.id))
    assert queue.jobs == ([job] if resumed else [])
    assert run.status == status
    assert run.error == (jobs.INTERRUPTED if status == RunStatus.FAILED else None)


@sync
async def test_ac_evl_15_run_that_just_finished_is_left_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo, queue, now = FakeEvalRepo(), FakeQueue(), datetime.now(UTC)
    run, _ = await _setup(repo)
    run.status, run.created_at = RunStatus.RUNNING, now - timedelta(days=2)

    class FinishingJob:
        def __init__(self, *_: Any) -> None: ...

        async def status(self) -> JobStatus:
            run.status = RunStatus.DONE
            return JobStatus.not_found

    monkeypatch.setattr(jobs, "Job", FinishingJob)
    await jobs.recover_lost_runs(repo, queue, now)
    assert run.status == RunStatus.DONE and queue.jobs == []
