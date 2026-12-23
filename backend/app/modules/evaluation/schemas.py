"""Public request/response contracts of the evaluation module (spec 017)."""

import enum
import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

# MD-3: the one list of golden question types (fintech-eval format, FR-EVL-01).
QuestionType = Literal[
    "fact",
    "table",
    "exact_id",
    "paraphrase",
    "confusable",
    "unanswerable",
    "multi_hop",
    "version",
    "ocr",
    "figure",
]
QUESTION_TYPES: tuple[str, ...] = QuestionType.__args__  # type: ignore[attr-defined]
UNANSWERABLE = "unanswerable"


class GoldenEvidence(BaseModel):
    """Text that must be found: `doc` is the document code, `all` the strings it must contain,
    `grade` 3 = main evidence (fintech-eval format)."""

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    doc: str = Field(min_length=1)
    all_: list[str] = Field(default_factory=list, alias="all")
    grade: int = Field(default=3, ge=1, le=3)
    row: bool = False


class GoldenItemIn(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str = Field(min_length=1, max_length=64)
    type: QuestionType
    question: str = Field(min_length=1)
    answer: str | None = None
    evidence: list[GoldenEvidence] = Field(default_factory=list)


class GoldenItemOut(GoldenItemIn):
    item_id: uuid.UUID


class GoldenSetOut(BaseModel):
    id: uuid.UUID
    name: str
    version: int
    items: int
    created_at: datetime


class RunStatus(enum.StrEnum):  # MD-10: written only by the run transitions
    PENDING = "pending"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"


class Metric(enum.StrEnum):
    FAITHFULNESS = "faithfulness"
    CORRECTNESS = "correctness"
    CITATION = "citation_accuracy"
    REFUSAL = "refusal"


METRICS: tuple[Metric, ...] = tuple(Metric)
# FR-EVL-12: the exact metrics; the judge metrics gate only after NFR-EVL-03 holds.
EXACT_METRICS: frozenset[Metric] = frozenset({Metric.CITATION, Metric.REFUSAL})


class MetricValue(BaseModel):
    """`value` None with `error` set = the metric could not be computed (FR-EVL-09); None
    without error = not applicable to this item (FR-EVL-05..07 skips)."""

    value: float | None = None
    reason: str | None = None
    error: str | None = None


class RunCreate(BaseModel):
    golden_set: str = Field(min_length=1)
    version: int | None = None  # latest when omitted
    departments: list[uuid.UUID] | Literal["all"] | None = None
    label: str = Field(default="", max_length=200)


class RunOut(BaseModel):
    id: uuid.UUID
    golden_set_id: uuid.UUID
    label: str
    status: RunStatus
    error: str | None
    summary: dict[str, Any] | None
    created_at: datetime
    finished_at: datetime | None


class RunListItem(RunOut):
    """FR-EVL-21: a run with the golden set it used."""

    golden_set: str
    golden_version: int


class ResultOut(BaseModel):
    item_key: str
    type: str
    question: str
    outcome: str | None
    answer: str | None
    citations: list[dict[str, Any]]
    metrics: dict[str, MetricValue]
    latency_ms: float | None


class FeedbackIn(BaseModel):
    rating: Literal["up", "down"]


class FeedbackOut(BaseModel):
    message_id: uuid.UUID
    rating: Literal["up", "down"] | None
    updated_at: datetime | None


class FeedbackQueueItem(FeedbackOut):
    """FR-EVL-22: ids only; the text is read one message at a time, because it is audited."""

    conversation_id: uuid.UUID
    promoted: bool


class FeedbackDetail(FeedbackQueueItem):
    question: str
    answer: str


class DraftStatus(enum.StrEnum):  # MD-10: written only by the draft transitions
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


SYNTH_TYPES: tuple[str, ...] = ("fact", "paraphrase", "table", "unanswerable")  # FR-EVL-16


class DraftOut(BaseModel):
    id: uuid.UUID
    department_id: uuid.UUID | None
    source: Literal["synthetic", "feedback"]
    source_ref: str | None
    type: str
    question: str
    answer: str | None
    evidence: list[dict[str, Any]]
    status: DraftStatus
    golden_set_id: uuid.UUID | None
    created_at: datetime


class DraftEdit(BaseModel):
    type: QuestionType | None = None
    question: str | None = Field(default=None, min_length=1)
    answer: str | None = None
    evidence: list[GoldenEvidence] | None = None


class DraftDecision(BaseModel):
    """FR-EVL-17: approve (optionally edited) into a new version of `golden_set`, or reject."""

    action: Literal["approve", "reject"]
    golden_set: str | None = Field(default=None, min_length=1, max_length=120)
    edit: DraftEdit | None = None


SynthType = Literal["fact", "paraphrase", "table", "unanswerable"]


def _default_per_type() -> dict[SynthType, int]:
    return {"fact": 2, "paraphrase": 2, "table": 1, "unanswerable": 1}


class SynthRequest(BaseModel):
    department_id: uuid.UUID
    per_type: dict[SynthType, int] = Field(default_factory=_default_per_type)
