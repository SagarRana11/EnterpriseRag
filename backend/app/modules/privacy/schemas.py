"""Public types of the privacy module (spec 023). Other modules import only this file and
`service`."""

import enum
import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints


class Action(enum.StrEnum):
    # FR-PII-01, from open to strict.
    KEEP = "keep"
    PARTIAL = "partial"
    ALIAS = "alias"
    TAG = "tag"

    @property
    def strictness(self) -> int:
        return list(Action).index(self)


class Label(enum.StrEnum):
    # FR-PII-09
    EMPLOYEE = "employee"
    CUSTOMER = "customer"
    BUSINESS_CONTACT = "business_contact"
    PUBLIC_FIGURE = "public_figure"
    SAMPLE_DATA = "sample_data"
    UNKNOWN = "unknown"


class Level(enum.StrEnum):
    PLATFORM = "platform"
    ORGANISATION = "organisation"
    CATEGORY = "category"
    # Inside one review only: an accepted exception, or a mark by a person.
    EXCEPTION = "exception"
    MARK = "mark"


class Rule(BaseModel):
    model_config = ConfigDict(frozen=True)

    entity: str = Field(max_length=64)
    label: Label | None = None  # None: any label
    action: Action


class PolicyIn(BaseModel):
    rules: list[Rule] = Field(max_length=500)
    # Platform only: the weakest action allowed per locked type. None keeps the locks.
    locks: dict[str, Action] | None = None
    # The version the editor started from; another one in between gives 409.
    base_version: int = Field(ge=0)


class PolicyOut(BaseModel):
    level: Level
    category_id: uuid.UUID | None
    version: int  # 0: never saved, no rules of its own
    rules: list[Rule]
    locks: dict[str, Action]
    created_by: uuid.UUID | None
    created_at: datetime | None


class EntityInfo(BaseModel):
    entity: str
    partial: bool
    locked: Action | None


class PolicyView(BaseModel):
    """Everything the policy editor needs (FR-PII-25)."""

    policy: PolicyOut
    entities: list[EntityInfo]
    # D-0217: kept values are sent to these when they are configured.
    cloud_providers: list[str]


CategoryName = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=2, max_length=60, pattern=r"^[^\x00-\x1f<>]+$"
    ),
]


class CategoryIn(BaseModel):
    name: CategoryName


class CategoryPatch(BaseModel):
    name: CategoryName | None = None
    enabled: bool | None = None


class CategoryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    enabled: bool
    general: bool


def general_category_id(tenant_id: uuid.UUID) -> uuid.UUID:
    """FR-PII-05: the category without rules has a fixed id, like the system departments."""
    return uuid.uuid5(tenant_id, "pii-category:general")


class PrivacySettings(BaseModel):
    """FR-PII-35: whether an upload needs a category."""

    review_enabled: bool


# --- Reviews --------------------------------------------------------------------------------------


class ReviewState(enum.StrEnum):
    # FR-PII-13
    EVALUATING = "evaluating"
    ADMIN_DECISION = "admin_decision"
    UPLOADER_REVIEW = "uploader_review"
    RELEASING = "releasing"
    RELEASED = "released"
    REJECTED = "rejected"


class RequestKind(enum.StrEnum):
    # FR-PII-17
    EXCEPTION = "exception"
    MANUAL_REVIEW = "manual_review"
    LOCKED_CORRECTION = "locked_correction"
    UNCERTAIN = "uncertain"


class RequestState(enum.StrEnum):
    OPEN = "open"
    ACCEPTED = "accepted"
    DENIED = "denied"
    WITHDRAWN = "withdrawn"


class RequestOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    kind: RequestKind
    state: RequestState
    entity: str | None
    label: Label | None
    action: Action | None
    reason: str | None
    requested_by: uuid.UUID | None
    requested_at: datetime
    decided_by: uuid.UUID | None
    decided_at: datetime | None
    decision_reason: str | None
    self_decided: bool


class ReviewSummary(BaseModel):
    id: uuid.UUID
    document_id: uuid.UUID
    version_id: uuid.UUID
    version: int
    title: str
    department_ids: list[uuid.UUID]
    category_id: uuid.UUID
    state: ReviewState
    revision: int
    owner_id: uuid.UUID
    owner_email: str | None  # FR-PII-33
    viewed: bool  # FR-PII-36: the caller opened the text
    detections: int
    uncertain: int
    open_requests: int
    waiting_since: datetime | None
    overdue: bool
    created_at: datetime
    # What the caller may do now, so the page needs no rules of its own.
    can_edit: bool
    can_decide: bool
    can_approve: bool


class CorrectionOut(BaseModel):
    id: uuid.UUID
    kind: Literal["wrong", "label", "mark"]
    target: dict[str, Any]
    entity: str | None
    label: Label | None
    user_id: uuid.UUID
    pending: bool  # FR-PII-16: waits for an admin
    created_at: datetime


class EarlierException(BaseModel):
    """FR-PII-27: shown for a re-evaluated document, not applied."""

    entity: str
    label: Label | None
    action: Action
    reason: str | None


class ReviewDetail(ReviewSummary):
    filename: str
    policy_versions: dict[str, int]
    requests: list[RequestOut]
    corrections: list[CorrectionOut]
    earlier_exceptions: list[EarlierException]
    types: list[EntityInfo]  # for a mark and for an exception
    people: dict[uuid.UUID, str]  # FR-PII-33: emails of everyone named above
    error: str | None


class DetectionOut(BaseModel):
    id: int
    group: int
    unit: str | None
    entity: str
    start: int
    end: int
    value: str
    replacement: str | None  # None: the value stays
    label: Label
    confidence: float
    reason: str
    action: Action
    level: Level
    uncertain: bool
    wrong: bool
    marked: bool
    correction_id: uuid.UUID | None  # FR-PII-34


class PartOut(BaseModel):
    """The title, the file name, one element or a piece of a long one, with its detections.
    Positions count from the start of `text`; a mark needs `offset` added."""

    at: str
    offset: int
    kind: str
    page: int | None
    section: list[str]
    text: str
    sanitized: str
    detections: list[DetectionOut]


class PartsPage(BaseModel):
    revision: int
    parts: list[PartOut]
    total: int
    next_offset: int | None


class GroupOut(BaseModel):
    """FR-PII-14: equal values of one type and label."""

    group: int
    unit: str | None
    entity: str
    value: str
    replacement: str | None
    label: Label
    confidence: float
    reason: str
    action: Action
    level: Level
    uncertain: bool
    wrong: bool
    marked: bool
    correction_id: uuid.UUID | None  # FR-PII-34; None when its places have different ones
    count: int
    first_at: str


class GroupsPage(BaseModel):
    revision: int
    groups: list[GroupOut]
    total: int
    next_offset: int | None


class Revision(BaseModel):
    """The revision the review has after a change."""

    revision: int


class CorrectionIn(BaseModel):
    """FR-PII-15: exactly one target; `unit` is a whole table column."""

    revision: int
    group: int | None = None
    detection: int | None = None
    unit: str | None = Field(default=None, max_length=40)
    wrong: bool = False
    label: Label | None = None


class MarkIn(BaseModel):
    """FR-PII-32"""

    revision: int
    at: str = Field(max_length=20)
    start: int = Field(ge=0)
    end: int = Field(gt=0)
    entity: str = Field(max_length=64)


class CategoryChange(BaseModel):
    revision: int
    category_id: uuid.UUID


Reason = Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=1000)]


class RequestIn(BaseModel):
    """FR-PII-15: an exception names type and action; a manual review only needs the note."""

    kind: Literal["exception", "manual_review"]
    reason: Reason
    entity: str | None = Field(default=None, max_length=64)
    label: Label | None = None
    action: Action | None = None


class DecisionIn(BaseModel):
    accept: bool
    revision: int
    reason: str | None = Field(default=None, max_length=1000)


class ApproveIn(BaseModel):
    revision: int


class RejectIn(BaseModel):
    reason: str | None = Field(default=None, max_length=1000)


class BulkItem(BaseModel):
    review_id: uuid.UUID
    revision: int


class BulkApproveIn(BaseModel):
    items: list[BulkItem] = Field(min_length=1, max_length=100)


class BulkResult(BaseModel):
    review_id: uuid.UUID
    result: Literal["approved", "conflict", "forbidden", "not_found"]
    detail: str | None = None


# --- Dashboard ------------------------------------------------------------------------------------


class TypeCount(BaseModel):
    entity: str
    count: int
    wrong: int


class Overview(BaseModel):
    """FR-PII-25: numbers only, never values."""

    by_type: list[TypeCount]
    by_category: dict[str, int]
    by_department: dict[str, int]
    detections: int
    wrong_share: float
    missed_marks: int
    waiting: int
    overdue: int
    outdated: int


class AuditEntry(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    at: datetime
    user_id: uuid.UUID | None
    kind: str
    review_id: uuid.UUID | None
    document_id: uuid.UUID | None
    refs: dict[str, Any]


class AuditPage(BaseModel):
    entries: list[AuditEntry]
    next_cursor: str | None


class OutdatedDocument(BaseModel):
    document_id: uuid.UUID
    title: str
    category_id: uuid.UUID
    department_ids: list[uuid.UUID]
    reason: Literal["never_reviewed", "policy_changed"]
    changed_types: list[str]


class ReEvaluateIn(BaseModel):
    document_ids: list[uuid.UUID] = Field(min_length=1, max_length=100)


class ReEvaluateResult(BaseModel):
    document_id: uuid.UUID
    result: Literal["started", "already_waiting", "not_found"]
