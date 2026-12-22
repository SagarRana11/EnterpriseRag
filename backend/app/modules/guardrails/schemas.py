"""Public request/response contracts of the guardrails module (spec 012)."""

import uuid
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel

# FR-GRD-08: one fixed message for every block; it never says which rail fired.
REFUSAL_MESSAGE = (
    "I can't help with that request. Please rephrase your question about the knowledge base."
)


class Rail(StrEnum):
    INPUT_INJECTION = "input_injection"
    CONVERSATION_INJECTION = "conversation_injection"
    TOPIC = "topic"
    RETRIEVAL_INJECTION = "retrieval_injection"
    OUTPUT_PII = "output_pii"
    OUTPUT_TOXICITY = "output_toxicity"
    OUTPUT_PROMPT_LEAK = "output_prompt_leak"
    ACCESS = "access"  # spec 013 audit events (FR-ACC-18)
    INGESTION_INJECTION = "ingestion_injection"  # spec 015 document risk (FR-INJ-10)


class Verdict(StrEnum):
    BLOCK = "block"  # turn ends with the refusal
    DROP = "drop"  # retrieved chunk removed, turn continues
    ERROR = "error"  # rail failed and failed open (BR-GRD-01)
    AUDIT = "audit"  # allowed action recorded for review (FR-ACC-18)
    DENY = "deny"  # permission check refused the action (spec 013)
    FLAG = "flag"  # document ready but marked suspicious (FR-INJ-09)
    QUARANTINE = "quarantine"  # document quarantined as malicious (FR-INJ-09)


@dataclass(frozen=True)
class TurnContext:
    tenant_id: uuid.UUID
    user_id: uuid.UUID | None = None
    conversation_id: uuid.UUID | None = None


@dataclass(frozen=True)
class RailDecision:
    allowed: bool
    rail: Rail | None = None  # the rail that blocked


@dataclass(frozen=True)
class ChunkIn:
    text: str
    document_id: uuid.UUID | None = None
    version_id: uuid.UUID | None = None
    chunk_id: str | None = None


@dataclass(frozen=True)
class OutputDecision:
    allowed: bool
    text: str  # PII-masked text; empty when blocked
    rail: Rail | None = None


@dataclass(frozen=True)
class EventFilter:
    rail: str | None = None
    user_id: uuid.UUID | None = None
    since: datetime | None = None
    until: datetime | None = None


class SecurityEventOut(BaseModel):
    id: uuid.UUID
    rail: Rail
    verdict: Verdict
    reason: str
    user_id: uuid.UUID | None
    conversation_id: uuid.UUID | None
    refs: dict[str, Any]
    excerpt: str | None
    created_at: datetime


class SecurityEventPage(BaseModel):
    items: list[SecurityEventOut]
    next_cursor: str | None
