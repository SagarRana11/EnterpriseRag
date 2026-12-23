"""FR-EVL-18, FR-EVL-19, AC-EVL-09: thumbs feedback on own messages and promotion to drafts."""

import asyncio
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.modules.access.service import get_access
from app.modules.auth import service as auth
from app.modules.auth.schemas import CurrentUser
from app.modules.conversation.schemas import TurnReview
from app.modules.conversation.service import ConversationNotFound
from app.modules.evaluation import api
from tests.unit.access_fakes import TENANT, AccessWorld, user
from tests.unit.evaluation_fakes import FakeEvalRepo

DEPT = uuid.uuid4()


class FakeConversations:
    """Owner-checked assistant messages and their review rows (conversation.service seam)."""

    def __init__(self, owner: CurrentUser) -> None:
        self.conv, self.msg, self.owner = uuid.uuid4(), uuid.uuid4(), owner

    async def owned_assistant_message(
        self, user: CurrentUser, conversation_id: uuid.UUID, message_id: uuid.UUID
    ) -> None:
        if (user.id, conversation_id, message_id) != (self.owner.id, self.conv, self.msg):
            raise ConversationNotFound

    async def review_turns(
        self,
        tenant_id: uuid.UUID | None = None,
        message_ids: list[uuid.UUID] | None = None,
        since: datetime | None = None,
        limit: int = 500,
    ) -> list[TurnReview]:
        if message_ids != [self.msg] or tenant_id != TENANT:
            return []
        cit: dict[str, Any] = {
            "n": 1,
            "title": "RC-POL-001 KYC Policy",
            "filename": "rc.pdf",
            "department_id": str(DEPT),
            "text": "EDD every 12 months",
        }
        return [
            TurnReview(
                message_id=self.msg,
                tenant_id=TENANT,
                conversation_id=self.conv,
                user_id=self.owner.id,
                question="How often is EDD reviewed?",
                answer="Every 6 months [1]",
                intent="knowledge",
                outcome="answered",
                citations=[cit, dict(cit, n=2)],
                trace_id=None,
                created_at=datetime.now(UTC),
            )
        ]


class Ctx:
    def __init__(self) -> None:
        self.owner, self.other, self.admin = user(), user(), user("admin")
        self.caller = self.owner
        self.repo = FakeEvalRepo()
        self.world = AccessWorld()
        self.convs = FakeConversations(self.owner)
        app = FastAPI()
        app.include_router(api.router)
        app.include_router(api.feedback_router)
        app.dependency_overrides[auth.require_user] = lambda: self.caller
        app.dependency_overrides[get_access] = lambda: self.world.service
        app.dependency_overrides[api.get_repo] = lambda: self.repo
        app.dependency_overrides[api.get_conversations] = lambda: self.convs
        self.client = TestClient(app)

    def url(self, msg: uuid.UUID | None = None) -> str:
        return f"/conversations/{self.convs.conv}/messages/{msg or self.convs.msg}/feedback"


@pytest.fixture
def ctx() -> Iterator[Ctx]:
    c = Ctx()
    with c.client:
        yield c


def test_ac_evl_09_feedback_set_changed_and_read_back(ctx: Ctx) -> None:
    assert ctx.client.get(ctx.url()).json()["rating"] is None
    assert ctx.client.put(ctx.url(), json={"rating": "up"}).json()["rating"] == "up"
    assert ctx.client.put(ctx.url(), json={"rating": "down"}).json()["rating"] == "down"
    assert ctx.client.get(ctx.url()).json()["rating"] == "down"
    assert len(ctx.repo.feedbacks) == 1  # one rating per user and message


def test_ac_evl_09_other_user_or_message_is_404_and_bad_rating_422(ctx: Ctx) -> None:
    ctx.caller = ctx.other
    assert ctx.client.put(ctx.url(), json={"rating": "up"}).status_code == 404
    assert ctx.client.get(ctx.url()).status_code == 404
    ctx.caller = ctx.owner
    assert ctx.client.put(ctx.url(uuid.uuid4()), json={"rating": "up"}).status_code == 404
    assert ctx.client.put(ctx.url(), json={"rating": "meh"}).status_code == 422
    assert ctx.repo.feedbacks == []


def test_ac_evl_09_promotion_creates_draft_from_turn(ctx: Ctx) -> None:
    promote = f"/admin/eval/feedback/{ctx.convs.msg}/promote"
    ctx.caller = ctx.admin
    assert ctx.client.post(promote).status_code == 409  # no thumbs-down yet
    ctx.caller = ctx.owner
    ctx.client.put(ctx.url(), json={"rating": "down"})
    ctx.caller = ctx.admin
    listed = ctx.client.get("/admin/eval/feedback").json()
    assert [f["message_id"] for f in listed] == [str(ctx.convs.msg)]
    r = ctx.client.post(promote)
    assert r.status_code == 201, r.text
    d = r.json()
    assert (d["question"], d["answer"]) == ("How often is EDD reviewed?", "Every 6 months [1]")
    assert d["evidence"] == [{"doc": "RC-POL-001 KYC Policy", "all": [], "grade": 3, "row": False}]
    assert (d["status"], d["source"], d["department_id"]) == ("pending", "feedback", str(DEPT))
    assert ctx.client.post(f"/admin/eval/feedback/{uuid.uuid4()}/promote").status_code == 404


def test_ac_evl_13_reviewer_reads_one_answer_audited_and_sees_promoted(ctx: Ctx) -> None:
    one = f"/admin/eval/feedback/{ctx.convs.msg}"
    ctx.caller = ctx.admin
    assert ctx.client.get(one).status_code == 404  # not a thumbs-down: not readable here
    ctx.caller = ctx.owner
    ctx.client.put(ctx.url(), json={"rating": "down"})
    ctx.caller = ctx.admin
    (row,) = ctx.client.get("/admin/eval/feedback").json()
    assert (row["conversation_id"], row["promoted"]) == (str(ctx.convs.conv), False)
    assert "answer" not in row and "question" not in row
    assert "admin_chat_read" not in ctx.world.audit.kinds()
    got = ctx.client.get(one).json()
    assert (got["question"], got["answer"]) == ("How often is EDD reviewed?", "Every 6 months [1]")
    assert ctx.world.audit.kinds().count("admin_chat_read") == 1  # FR-ACC-18
    assert ctx.client.post(f"{one}/promote").status_code == 201
    assert ctx.client.get("/admin/eval/feedback").json()[0]["promoted"] is True
    assert ctx.client.get(one).json()["promoted"] is True
    assert ctx.client.get(f"/admin/eval/feedback/{uuid.uuid4()}").status_code == 404


def test_evl_security_promotion_and_list_super_admin_only(ctx: Ctx) -> None:
    assert ctx.client.get(f"/admin/eval/feedback/{ctx.convs.msg}").status_code == 403
    assert ctx.client.get("/admin/eval/feedback").status_code == 403
    assert ctx.client.post(f"/admin/eval/feedback/{ctx.convs.msg}/promote").status_code == 403


def test_fr_evl_18_feedback_log_has_ids_not_text(
    ctx: Ctx, caplog: pytest.LogCaptureFixture
) -> None:
    import logging

    caplog.set_level(logging.INFO, logger="app.modules.evaluation.service")
    ctx.client.put(ctx.url(), json={"rating": "down"})
    assert any(getattr(r, "message_id", None) == str(ctx.convs.msg) for r in caplog.records)
    assert asyncio.run(ctx.repo.message_feedback(ctx.convs.msg))[0].rating == -1
