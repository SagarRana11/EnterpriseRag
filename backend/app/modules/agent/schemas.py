"""Public contracts of the agent module (spec 008). The conversation module calls
`agent.service.AgentService.run_turn` with a `TurnInput` and relays `AgentEvent`s."""

import enum
import uuid
from typing import Literal

from pydantic import BaseModel, Field

# Shown on an SSE error when the turn cannot finish (public: conversation relays it).
LLM_DOWN_TEXT = "The assistant is temporarily unavailable, please retry."


class Intent(enum.StrEnum):  # FR-AGT-02
    SMALL_TALK = "small_talk"
    KNOWLEDGE = "knowledge"
    FOLLOW_UP = "follow_up"
    OUT_OF_SCOPE = "out_of_scope"


class Outcome(enum.StrEnum):  # FR-AGT-07
    ANSWERED = "answered"
    PARTIAL = "partial"
    NO_INFO = "no_info"
    CONFLICTING = "conflicting"
    RETRIEVAL_UNAVAILABLE = "retrieval_unavailable"
    LLM_UNAVAILABLE = "llm_unavailable"


class HistoryTurn(BaseModel):
    role: Literal["user", "assistant"]
    content: str


class TurnInput(BaseModel):
    tenant_id: uuid.UUID
    session_id: str | None = None  # groups a conversation's turns in Langfuse (NFR-AGT-02)
    message: str
    summary: str | None = None
    recent: list[HistoryTurn] = Field(default_factory=list)


class AgentCitation(BaseModel):
    """Internal (D-0101): persisted and traced, never sent to the user."""

    n: int
    document_id: uuid.UUID
    title: str
    filename: str
    version: int
    section: list[str]
    page_start: int | None
    page_end: int | None
    score: float
    text: str


class StepEvent(BaseModel):
    type: Literal["step"] = "step"
    name: Literal["classifying", "rewriting", "searching", "answering"]


class TokenEvent(BaseModel):
    type: Literal["token"] = "token"
    text: str


class DoneEvent(BaseModel):
    type: Literal["done"] = "done"
    intent: Intent
    outcome: Outcome | None  # None for small talk and out-of-scope
    answer: str  # user-facing text, markers stripped
    standalone_query: str | None = None
    citations: list[AgentCitation] = Field(default_factory=list)
    degraded: list[str] = Field(default_factory=list)


class ErrorEvent(BaseModel):
    type: Literal["error"] = "error"
    message: str


AgentEvent = StepEvent | TokenEvent | DoneEvent | ErrorEvent
