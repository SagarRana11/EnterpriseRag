"""Public types of the conversation module (FR-AGT-08..10)."""

import enum
import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

from app.modules.access.schemas import RequestedDepartments


class Role(enum.StrEnum):
    USER = "user"
    ASSISTANT = "assistant"


class MessageStatus(enum.StrEnum):
    COMPLETE = "complete"
    INTERRUPTED = "interrupted"  # client left mid-stream (spec 008 edge cases)


class Turn(BaseModel):
    role: Role
    content: str


class Memory(BaseModel):
    """What the agent sees of past turns (FR-AGT-09)."""

    summary: str | None = None
    recent: list[Turn] = Field(default_factory=list)


class ConversationOut(BaseModel):
    id: uuid.UUID
    created_at: datetime


class MessageOut(BaseModel):
    """User-facing message: no citations (D-0101)."""

    id: uuid.UUID
    role: Role
    content: str
    status: MessageStatus
    created_at: datetime


class MessageCitationsOut(BaseModel):
    """Admin only (D-0101, FR-AGT-12): what the answer was grounded on."""

    message_id: uuid.UUID
    intent: str | None
    outcome: str | None
    citations: list[dict[str, Any]]


class MessageIn(BaseModel):
    content: str = Field(min_length=1, max_length=4000)
    # FR-ACC-12: departments to search (a list, or "all" for a Super Admin); omitted means
    # every department the caller may search.
    departments: RequestedDepartments = None


class AdminConversationOut(BaseModel):
    """FR-ACC-14: any user's conversation, as a Super Admin lists it."""

    id: uuid.UUID
    user_id: uuid.UUID
    created_at: datetime
    updated_at: datetime


class TurnReview(BaseModel):
    """Spec 017 (FR-EVL-14, FR-EVL-19): one finished assistant turn with the user message that
    asked it, read by the evaluation module. Carries text: never logged."""

    message_id: uuid.UUID
    tenant_id: uuid.UUID
    conversation_id: uuid.UUID
    user_id: uuid.UUID
    question: str
    answer: str
    intent: str | None
    outcome: str | None
    citations: list[dict[str, Any]]
    trace_id: str | None
    created_at: datetime
