"""Spec 017 against real Postgres: golden import and versions, a run on a fake agent with
checkpoints and resume, tenant isolation (AC-EVL-01, AC-EVL-02, AC-EVL-06)."""

import asyncio
import uuid
from collections.abc import Awaitable, Callable

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.db import create_engine
from app.modules.access.schemas import Scope
from app.modules.evaluation import service
from app.modules.evaluation.judge import Judge
from app.modules.evaluation.repository import SqlEvaluationRepository
from app.modules.evaluation.runner import execute_run
from app.modules.evaluation.schemas import RunStatus
from tests.integration.test_auth_tokens_live import settings
from tests.unit.test_evaluation_runner import ConstJudge, FakeAgent, _script

__all__ = ["settings"]  # pytest fixture re-export

pytestmark = pytest.mark.integration

TENANT = uuid.UUID("00000000-0000-0000-0000-000000000001")
ADMIN = uuid.uuid4()


def _call[T](settings: Settings, fn: Callable[[SqlEvaluationRepository], Awaitable[T]]) -> T:
    async def go() -> T:
        engine = create_engine(settings)
        try:
            async with AsyncSession(engine, expire_on_commit=False) as s:
                return await fn(SqlEvaluationRepository(s))
        finally:
            await engine.dispose()

    return asyncio.run(go())


def test_ac_evl_01_seed_and_reimport_versions(settings: Settings) -> None:
    assert _call(settings, lambda r: service.seed_golden(r, TENANT)) is True
    assert _call(settings, lambda r: service.seed_golden(r, TENANT)) is False
    items = service.parse_golden_jsonl(service.DEFAULT_GOLDEN.read_text())
    v2 = _call(
        settings,
        lambda r: service.import_golden_set(r, TENANT, "fintech-risk-golden", items[:3], ADMIN),
    )
    assert (v2.version, v2.items) == (2, 3)
    listed = _call(settings, lambda r: service.list_golden_sets(r, TENANT))
    assert [(s.version, s.items) for s in listed] == [(1, 59), (2, 3)]
    assert _call(settings, lambda r: service.list_golden_sets(r, uuid.uuid4())) == []


def test_ac_evl_02_06_run_stores_results_resumes_without_duplicates(settings: Settings) -> None:
    async def go() -> None:
        engine = create_engine(settings)
        try:
            async with AsyncSession(engine, expire_on_commit=False) as s:
                repo = SqlEvaluationRepository(s)
                await service.seed_golden(repo, TENANT)
                run = await service.start_run(
                    repo, TENANT, ADMIN, "fintech-risk-golden", 1, Scope(), "live"
                )
                run_id = run.id
                items = await repo.items(run.golden_set_id)
                script = _script(items)
                crash = FakeAgent(script, fail_on=items[10].question)
                with pytest.raises(RuntimeError):
                    await execute_run(repo, run, crash, Judge(ConstJudge(), 5))
                await s.rollback()
            # A fresh session, as a retried job would open (AC-EVL-06).
            async with AsyncSession(engine, expire_on_commit=False) as s:
                repo = SqlEvaluationRepository(s)
                again = await service.get_run(repo, TENANT, run_id)
                assert again.status == RunStatus.RUNNING
                assert len(await repo.results(run_id)) == 10
                agent = FakeAgent(script)
                await execute_run(repo, again, agent, Judge(ConstJudge(), 5))
                assert len(agent.turns) == 49
            async with AsyncSession(engine, expire_on_commit=False) as s:
                repo = SqlEvaluationRepository(s)
                done = await service.get_run(repo, TENANT, run_id)
                assert done.status == RunStatus.DONE and done.summary is not None
                assert done.summary["items"] == 59 and done.summary["answered_unanswerable"] == 1
                out = await service.run_results(repo, TENANT, run_id)
                assert len(out) == 59 and len({o.item_key for o in out}) == 59
                with pytest.raises(service.RunNotFound):
                    await service.get_run(repo, uuid.uuid4(), run_id)
                (listed,) = await service.list_runs(repo, TENANT)  # AC-EVL-12
                assert (listed.id, listed.golden_set, listed.golden_version) == (
                    run_id,
                    "fintech-risk-golden",
                    1,
                )
                assert await service.list_runs(repo, uuid.uuid4()) == []
        finally:
            await engine.dispose()

    asyncio.run(go())


def test_ac_evl_09_08_feedback_promotion_and_draft_approval(settings: Settings) -> None:
    """FR-EVL-14/18/19 reads through conversation.service, then FR-EVL-17 into v2."""
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from app.modules.access.schemas import org_wide_id
    from app.modules.auth.schemas import CurrentUser
    from app.modules.conversation.service import ConversationService
    from app.modules.evaluation.schemas import DraftDecision
    from tests.integration.test_auth_schema_live import _run

    owner_id, conv, ask, ans = uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    dept = org_wide_id(TENANT)
    _run("INSERT INTO tenants (id, name) VALUES (:t, 'eval') ON CONFLICT DO NOTHING", {"t": TENANT})
    _run(
        "INSERT INTO conversations (id, tenant_id, user_id) VALUES (:c, :t, :u)",
        {"c": conv, "t": TENANT, "u": owner_id},
    )
    _run(
        "INSERT INTO messages (id, conversation_id, tenant_id, seq, role, content) "
        "VALUES (:id, :c, :t, 1, 'user', 'How often is EDD reviewed?')",
        {"id": ask, "c": conv, "t": TENANT},
    )
    _run(
        "INSERT INTO messages (id, conversation_id, tenant_id, seq, role, content, intent, "
        "outcome, citations) VALUES (:id, :c, :t, 2, 'assistant', 'Every 6 months', 'knowledge', "
        "'answered', CAST(:cits AS jsonb))",
        {
            "id": ans,
            "c": conv,
            "t": TENANT,
            "cits": '[{"n": 1, "title": "RC-POL-001", "text": "12 months", "department_id": "'
            + str(dept)
            + '"}]',
        },
    )
    owner = CurrentUser(
        id=owner_id,
        email="o@example.com",
        role="user",
        tenant_id=TENANT,
        must_change_password=False,
    )
    admin = owner.model_copy(update={"id": ADMIN, "role": "admin"})

    class SuperAccess:
        async def me(self, user: CurrentUser) -> object:
            return type("Me", (), {"super_admin": True, "departments": []})()

    async def go() -> None:
        engine = create_engine(settings)
        try:
            convs = ConversationService(
                sessions=async_sessionmaker(engine, expire_on_commit=False),
                agent=None,  # type: ignore[arg-type]
                llm=None,  # type: ignore[arg-type]
                settings=settings,
            )
            turns = await convs.review_turns(since=None)
            assert [(t.message_id, t.question) for t in turns] == [
                (ans, "How often is EDD reviewed?")
            ]
            assert await convs.review_turns(uuid.uuid4(), [ans]) == []  # other tenant
            await convs.owned_assistant_message(owner, conv, ans)
            async with AsyncSession(engine, expire_on_commit=False) as s:
                repo = SqlEvaluationRepository(s)
                await service.seed_golden(repo, TENANT)
                await service.set_feedback(repo, owner, conv, ans, "up")
                fb = await service.set_feedback(repo, owner, conv, ans, "down")
                assert fb.rating == "down" and len(await repo.message_feedback(ans)) == 1
                (queued,) = await service.recent_thumbs_down(repo, TENANT)  # AC-EVL-13
                assert (queued.conversation_id, queued.promoted) == (conv, False)
                draft = await service.promote_feedback(repo, convs, admin, ans)
                detail = await service.feedback_detail(repo, convs, admin, ans)
                assert (detail.answer, detail.promoted) == ("Every 6 months", True)
                assert (draft.question, draft.department_id) == ("How often is EDD reviewed?", dept)
                decision = DraftDecision.model_validate(
                    {
                        "action": "approve",
                        "golden_set": "fintech-risk-golden",
                        "edit": {
                            "answer": "Every 12 months",
                            "evidence": [{"doc": "RC-POL-001", "all": ["12 months"]}],
                        },
                    }
                )
                done = await service.decide_draft(repo, SuperAccess(), admin, draft.id, decision)  # type: ignore[arg-type]
                assert done.status == "approved"
                sets = await service.list_golden_sets(repo, TENANT)
                assert [(x.version, x.items) for x in sets] == [(1, 59), (2, 60)]
        finally:
            await engine.dispose()

    asyncio.run(go())
