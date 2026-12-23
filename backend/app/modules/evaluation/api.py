"""HTTP routes for the evaluation module (spec 017). Golden sets and runs: Super Admin only."""

import uuid
from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request, UploadFile, status
from fastapi.responses import PlainTextResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.queue import queue_from_state
from app.modules.access.service import AccessDenied, AccessService, get_access
from app.modules.auth.schemas import CurrentUser
from app.modules.auth.service import require_admin, require_user
from app.modules.conversation.service import ConversationNotFound, ConversationService
from app.modules.evaluation import report, service
from app.modules.evaluation.jobs import RUN_JOB, SYNTH_JOB, run_job_id
from app.modules.evaluation.repository import EvaluationRepository, SqlEvaluationRepository
from app.modules.evaluation.schemas import (
    DraftDecision,
    DraftOut,
    DraftStatus,
    FeedbackDetail,
    FeedbackIn,
    FeedbackOut,
    FeedbackQueueItem,
    GoldenSetOut,
    ResultOut,
    RunCreate,
    RunListItem,
    RunOut,
    SynthRequest,
)

router = APIRouter(prefix="/admin/eval", tags=["evaluation"])

MAX_GOLDEN_BYTES = 5 * 1024 * 1024


async def get_repo(request: Request) -> AsyncIterator[EvaluationRepository]:
    async with AsyncSession(request.app.state.db_engine, expire_on_commit=False) as session:
        yield SqlEvaluationRepository(session)


Repo = Annotated[EvaluationRepository, Depends(get_repo)]
Admin = Annotated[CurrentUser, Depends(require_admin)]
Access = Annotated[AccessService, Depends(get_access)]
User = Annotated[CurrentUser, Depends(require_user)]


def get_conversations(request: Request) -> ConversationService:
    svc: ConversationService = request.app.state.conversation_service
    return svc


Conversations = Annotated[ConversationService, Depends(get_conversations)]
# FR-EVL-18: feedback lives under the user's own conversation.
feedback_router = APIRouter(prefix="/conversations", tags=["evaluation"])
_MSG_NOT_FOUND = HTTPException(status.HTTP_404_NOT_FOUND, "Message not found")
_RUN_NOT_FOUND = HTTPException(status.HTTP_404_NOT_FOUND, "Run not found")


@router.post("/golden-sets", status_code=status.HTTP_201_CREATED)
async def import_golden_set(
    repo: Repo, admin: Admin, file: UploadFile, name: Annotated[str, Form(min_length=1)]
) -> GoldenSetOut:
    raw = await file.read(MAX_GOLDEN_BYTES + 1)
    if len(raw) > MAX_GOLDEN_BYTES:
        raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, "Golden set too large")
    try:
        items = service.parse_golden_jsonl(raw.decode("utf-8"))
    except (UnicodeDecodeError, service.GoldenImportError) as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from None
    return await service.import_golden_set(repo, admin.tenant_id, name.strip(), items, admin.id)


@router.get("/golden-sets")
async def list_golden_sets(repo: Repo, admin: Admin) -> list[GoldenSetOut]:
    return await service.list_golden_sets(repo, admin.tenant_id)


@router.post("/runs", status_code=status.HTTP_202_ACCEPTED)
async def start_run(
    body: RunCreate, request: Request, repo: Repo, admin: Admin, access: Access
) -> RunOut:
    """FR-EVL-03: scope resolved (and audited when cross-department, BR-EVL-03) now, then
    the job runs it."""
    try:
        scope = await access.resolve_scope(admin, body.departments)
    except AccessDenied:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Forbidden") from None
    try:
        run = await service.start_run(
            repo, admin.tenant_id, admin.id, body.golden_set, body.version, scope, body.label
        )
    except service.GoldenSetNotFound:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Golden set not found") from None
    queue = await queue_from_state(request.app.state)
    await queue.enqueue_job(RUN_JOB, str(run.id), str(admin.tenant_id), _job_id=run_job_id(run.id))
    return service.run_out(run)


@router.get("/runs")
async def list_runs(
    repo: Repo, admin: Admin, limit: Annotated[int, Query(ge=1, le=200)] = 100
) -> list[RunListItem]:
    return await service.list_runs(repo, admin.tenant_id, limit)


@router.get("/runs/{run_id}")
async def get_run(run_id: uuid.UUID, repo: Repo, admin: Admin) -> RunOut:
    try:
        return service.run_out(await service.get_run(repo, admin.tenant_id, run_id))
    except service.RunNotFound:
        raise _RUN_NOT_FOUND from None


@router.get("/runs/{run_id}/results")
async def run_results(run_id: uuid.UUID, repo: Repo, admin: Admin) -> list[ResultOut]:
    try:
        return await service.run_results(repo, admin.tenant_id, run_id)
    except service.RunNotFound:
        raise _RUN_NOT_FOUND from None


@router.get("/runs/{run_id}/report", response_model=None)
async def run_report(
    run_id: uuid.UUID,
    request: Request,
    repo: Repo,
    admin: Admin,
    baseline: uuid.UUID | None = None,
    fmt: Annotated[str, Query(alias="format", pattern="^(json|md)$")] = "json",
) -> dict[str, object] | PlainTextResponse:
    settings = request.app.state.settings
    try:
        out = await service.run_report(
            repo,
            admin.tenant_id,
            run_id,
            baseline,
            settings.eval_gate_max_drop,
            settings.eval_judge_trusted,
        )
    except service.RunNotFound:
        raise _RUN_NOT_FOUND from None
    if fmt == "md":
        return PlainTextResponse(report.markdown(out), media_type="text/markdown")
    return out


@feedback_router.put("/{conversation_id}/messages/{message_id}/feedback")
async def set_feedback(
    conversation_id: uuid.UUID,
    message_id: uuid.UUID,
    body: FeedbackIn,
    repo: Repo,
    user: User,
    conversations: Conversations,
) -> FeedbackOut:
    try:
        await conversations.owned_assistant_message(user, conversation_id, message_id)
    except ConversationNotFound:
        raise _MSG_NOT_FOUND from None
    return await service.set_feedback(repo, user, conversation_id, message_id, body.rating)


@feedback_router.get("/{conversation_id}/messages/{message_id}/feedback")
async def get_feedback(
    conversation_id: uuid.UUID,
    message_id: uuid.UUID,
    repo: Repo,
    user: User,
    conversations: Conversations,
) -> FeedbackOut:
    try:
        await conversations.owned_assistant_message(user, conversation_id, message_id)
    except ConversationNotFound:
        raise _MSG_NOT_FOUND from None
    return await service.get_feedback(repo, user, message_id)


@router.get("/feedback")
async def list_thumbs_down(repo: Repo, admin: Admin) -> list[FeedbackQueueItem]:
    return await service.recent_thumbs_down(repo, admin.tenant_id)


@router.get("/feedback/{message_id}")
async def read_feedback(
    message_id: uuid.UUID, repo: Repo, admin: Admin, conversations: Conversations, access: Access
) -> FeedbackDetail:
    try:
        out = await service.feedback_detail(repo, conversations, admin, message_id)
    except service.DraftNotFound:
        raise _MSG_NOT_FOUND from None
    await access.audit_chat_read(admin, out.conversation_id)  # FR-ACC-18
    return out


@router.post("/feedback/{message_id}/promote", status_code=status.HTTP_201_CREATED)
async def promote_feedback(
    message_id: uuid.UUID, repo: Repo, admin: Admin, conversations: Conversations
) -> DraftOut:
    try:
        return await service.promote_feedback(repo, conversations, admin, message_id)
    except service.DraftNotFound:
        raise _MSG_NOT_FOUND from None
    except service.NotPromotable as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from None


# --- Drafts: Super Admin, or Dept Admin of the department (FR-EVL-16, FR-EVL-17) -----------
drafts_router = APIRouter(prefix="/eval/drafts", tags=["evaluation"])
_FORBIDDEN = HTTPException(status.HTTP_403_FORBIDDEN, "Forbidden")


@drafts_router.post("/generate", status_code=status.HTTP_202_ACCEPTED)
async def generate_drafts(
    body: SynthRequest, request: Request, user: User, access: Access
) -> dict[str, str]:
    try:
        await service.check_synth_allowed(access, user, body.department_id)
    except service.DraftForbidden:
        raise _FORBIDDEN from None
    queue = await queue_from_state(request.app.state)
    per_type = {k: v for k, v in body.per_type.items() if v > 0}
    await queue.enqueue_job(
        SYNTH_JOB, str(user.tenant_id), str(body.department_id), per_type, str(user.id)
    )
    return {"status": "queued"}


@drafts_router.get("")
async def list_drafts(
    repo: Repo,
    user: User,
    access: Access,
    draft_status: Annotated[DraftStatus | None, Query(alias="status")] = None,
) -> list[DraftOut]:
    try:
        return await service.list_drafts(repo, access, user, draft_status)
    except service.DraftForbidden:
        raise _FORBIDDEN from None


@drafts_router.get("/golden-sets")
async def list_golden_set_names(repo: Repo, user: User, access: Access) -> list[str]:
    try:
        return await service.golden_set_names(repo, access, user)
    except service.DraftForbidden:
        raise _FORBIDDEN from None


@drafts_router.post("/{draft_id}/decision")
async def decide_draft(
    draft_id: uuid.UUID, body: DraftDecision, repo: Repo, user: User, access: Access
) -> DraftOut:
    try:
        return await service.decide_draft(repo, access, user, draft_id, body)
    except service.DraftNotFound:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Draft not found") from None
    except service.DraftForbidden:
        raise _FORBIDDEN from None
    except service.DraftInvalid as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from None
