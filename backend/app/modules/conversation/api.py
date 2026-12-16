"""HTTP routes of the conversation module (FR-AGT-10, FR-AGT-12). `require_user` (with the
per-user rate limit) is applied by main.py; the citations route also needs Admin (D-0101)."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import StreamingResponse

from app.modules.auth.schemas import CurrentUser
from app.modules.auth.service import require_admin, require_chat_allowed, require_user
from app.modules.conversation.schemas import (
    ConversationOut,
    MessageCitationsOut,
    MessageIn,
    MessageOut,
)
from app.modules.conversation.service import ConversationNotFound, ConversationService

router = APIRouter(prefix="/conversations", tags=["conversation"])
admin_router = APIRouter(prefix="/admin/conversations", tags=["conversation"])

_NOT_FOUND = HTTPException(status.HTTP_404_NOT_FOUND, "conversation not found")


def get_conversations(request: Request) -> ConversationService:
    svc: ConversationService = request.app.state.conversation_service  # set by main.py
    return svc


Svc = Annotated[ConversationService, Depends(get_conversations)]


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_conversation(
    svc: Svc, user: Annotated[CurrentUser, Depends(require_user)]
) -> ConversationOut:
    return await svc.create(user)


@router.get("/{conversation_id}/messages")
async def list_messages(
    conversation_id: uuid.UUID, svc: Svc, user: Annotated[CurrentUser, Depends(require_user)]
) -> list[MessageOut]:
    try:
        return await svc.history(user, conversation_id)
    except ConversationNotFound:
        raise _NOT_FOUND from None


@router.post("/{conversation_id}/messages")
async def send_message(
    conversation_id: uuid.UUID,
    body: MessageIn,
    svc: Svc,
    user: Annotated[CurrentUser, Depends(require_chat_allowed)],  # FR-GRD-13 cooldown
) -> StreamingResponse:
    try:
        turn = await svc.start_turn(user, conversation_id, body.content)
    except ConversationNotFound:
        raise _NOT_FOUND from None
    return StreamingResponse(
        svc.stream_turn(user, conversation_id, turn),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@admin_router.get("/{conversation_id}/messages/{message_id}/citations")
async def message_citations(
    conversation_id: uuid.UUID,
    message_id: uuid.UUID,
    svc: Svc,
    admin: Annotated[CurrentUser, Depends(require_admin)],
) -> MessageCitationsOut:
    try:
        return await svc.citations(admin, conversation_id, message_id)
    except ConversationNotFound:
        raise _NOT_FOUND from None
