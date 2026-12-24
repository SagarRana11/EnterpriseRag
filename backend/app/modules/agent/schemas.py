"""Public contracts of the agent module (spec 008). The conversation module calls
`agent.service.AgentService.run_turn` with a `TurnInput` and relays `AgentEvent`s."""

import enum
import uuid
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.modules.access.schemas import Scope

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
    BLOCKED = "blocked"  # FR-GRD-08: a guardrail ended the turn


class HistoryTurn(BaseModel):
    role: Literal["user", "assistant"]
    content: str


class TurnInput(BaseModel):
    tenant_id: uuid.UUID
    user_id: uuid.UUID | None = None  # guardrail security events (FR-GRD-09)
    conversation_id: uuid.UUID | None = None
    session_id: str | None = None  # groups a conversation's turns in Langfuse (NFR-AGT-02)
    message: str
    summary: str | None = None
    recent: list[HistoryTurn] = Field(default_factory=list)
    # FR-ACC-12: what this turn may search; empty finds nothing (NFR-ACC-02).
    scope: Scope = Scope()


class AgentCitation(BaseModel):
    """Internal (D-0101): persisted and traced, never sent to the user."""

    n: int
    document_id: uuid.UUID
    department_id: uuid.UUID | None = None  # FR-ACC-13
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
    name: Literal[
        "classifying",
        "rewriting",
        "planning",
        "expanding",
        "querying_tables",  # FR-TSQ-12
        "exploring_graph",  # FR-GRF-09
        "searching",
        "evaluating",
        "retrying",
        "answering",
    ]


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
    level: Literal["l1", "l2"] = "l1"
    loops: int = 0  # L2 self-correction loops run (BR-AGL-01)
    # FR-GRD-13: which rail ended the turn; input blocks count toward the chat cooldown.
    blocked_by: Literal["input", "output"] | None = None


class TraceEvent(BaseModel):
    """Spec 010: what a node decided. Admin-only on the wire (BR-ATR-01), never persisted."""

    type: Literal["trace"] = "trace"
    node: str
    data: dict[str, Any] = Field(default_factory=dict)


class ErrorEvent(BaseModel):
    type: Literal["error"] = "error"
    message: str


AgentEvent = StepEvent | TokenEvent | TraceEvent | DoneEvent | ErrorEvent


class SourceKind(enum.StrEnum):
    """Evidence beside passage search; the classifier says which ones a question needs."""

    TABLE = "table"  # spec 018
    GRAPH = "graph"  # spec 019


class L2Params(BaseModel):
    """Spec 009 settings the agent needs (from AGENT_* settings)."""

    enabled: bool = True
    max_subquestions: int = 3
    max_retries: int = 1  # D-0108
    expansions: int = 2
    hyde: bool = True
    judge_min_score: float = 0.3  # D-0111: a part is covered when its best rerank score >= this
