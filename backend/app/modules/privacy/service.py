"""PII policies and review (spec 023). `PrivacyService` implements ingestion's `ReviewGate` and
holds what users, the worker and the dashboard do with a review."""

import asyncio
import logging
import uuid
from collections import OrderedDict
from collections.abc import (
    AsyncIterator,
    Awaitable,
    Callable,
    Collection,
    Iterable,
    Mapping,
    Sequence,
)
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.encryption import DecryptionError
from app.core.guardrails.pii import DetectedTexts, mask
from app.core.jobs import RetryLater, backoff_s
from app.modules.access.service import AccessService
from app.modules.auth.schemas import CurrentUser
from app.modules.ingestion.schemas import (
    ActiveVersion,
    ParsedDocument,
    ReleasedText,
    ReviewBrief,
    ReviewVersion,
)
from app.modules.ingestion.service import NotReleasable, UnknownCategory
from app.modules.privacy import policy_store
from app.modules.privacy.classify import LabelLLM, by_llm, by_rules, locate
from app.modules.privacy.models import AuditRow, Review, ReviewCount, ReviewRequest
from app.modules.privacy.policy import ENTITIES, NO_PARTIAL, PolicySet
from app.modules.privacy.repository import PrivacyRepository, SqlPrivacyRepository
from app.modules.privacy.result import (
    Correction,
    Result,
    ReviewCopy,
    Rules,
    behind,
    compute,
    ids_of,
    ranges,
)
from app.modules.privacy.reviews import (
    OPEN_STATES,
    WAITING,
    WrongState,
    close_deleted,
    move,
    require_waiting,
)
from app.modules.privacy.schemas import (
    Action,
    BulkItem,
    BulkResult,
    CorrectionIn,
    DecisionIn,
    EarlierException,
    GroupsPage,
    Label,
    MarkIn,
    PartsPage,
    RequestIn,
    RequestKind,
    RequestState,
    ReviewDetail,
    ReviewState,
    ReviewSummary,
    Rule,
    general_category_id,
)
from app.modules.privacy.views import (
    InvalidChange as InvalidChange,
)
from app.modules.privacy.views import (
    correction_out,
    group_out,
    part_out,
    released_text,
    request_out,
    selection,
    targets_of,
)

log = logging.getLogger(__name__)

EVALUATE_JOB = "pii_evaluate"
RELEASE_JOB = "pii_release"
MAX_ATTEMPTS = 4
BACKOFF_S = 10
COMMIT_WAIT_S = 5
# Longer than one ingest job: a first evaluation runs inside it.
STALE_EVALUATING = timedelta(minutes=25)
STALE_RELEASING = timedelta(minutes=5)
SWEEP_BATCH = 100
RELEASED_BATCH = 1000
VIEW_AGAIN = timedelta(minutes=10)
_CACHED = 3
ERR_EVALUATE = "The check for personal data failed. Start it again."
ERR_RELEASE = "The approved text could not be written yet. It is tried again."


class NotFoundError(LookupError):
    pass


class Denied(Exception):  # noqa: N818  # answered as 403
    pass


class ConflictError(Exception):
    pass


class Versions(Protocol):
    """Port implemented by `ingestion.service.ReviewedVersions`."""

    async def many(
        self, tenant_id: uuid.UUID, version_ids: Sequence[uuid.UUID]
    ) -> dict[uuid.UUID, ReviewVersion]: ...
    async def active(self, tenant_id: uuid.UUID) -> list[ActiveVersion]: ...
    async def save_copy(self, v: ReviewVersion, data: bytes) -> None: ...
    async def load_copy(self, v: ReviewVersion) -> bytes | None: ...
    async def delete_copy(
        self, tenant_id: uuid.UUID, document_id: uuid.UUID, version: int
    ) -> None: ...
    async def waiting(self, updated_before: datetime, limit: int) -> list[ReviewVersion]: ...
    async def same_file(self, v: ReviewVersion) -> ReviewVersion | None:
        """The newest earlier version that was released from the very same original."""

    async def parse(self, v: ReviewVersion) -> ParsedDocument: ...
    async def alias_code(self, tenant_id: uuid.UUID, document_id: uuid.UUID) -> str: ...
    async def set_category(
        self, tenant_id: uuid.UUID, document_id: uuid.UUID, category_id: uuid.UUID
    ) -> None: ...
    async def release(self, v: ReviewVersion, text: ReleasedText) -> bool: ...
    async def reject(self, version_id: uuid.UUID) -> bool: ...
    async def fail(self, version_id: uuid.UUID) -> None: ...
    async def reopen(self, version_id: uuid.UUID) -> bool:
        """Undoes `fail`. False: the version failed for another reason or is not waiting."""

    async def new_version(
        self, tenant_id: uuid.UUID, document_id: uuid.UUID, user_id: uuid.UUID
    ) -> tuple[ReviewVersion, ReviewVersion] | None: ...


class Detector(Protocol):
    async def detect_texts(self, texts: Sequence[str]) -> DetectedTexts: ...


class People(Protocol):
    """Port implemented by `auth.service.UserDirectory`."""

    async def active_users(self, tenant_id: uuid.UUID) -> list[CurrentUser]: ...
    async def emails(
        self, tenant_id: uuid.UUID, user_ids: Collection[uuid.UUID]
    ) -> dict[uuid.UUID, str]: ...


class Jobs(Protocol):
    async def send(self, job: str, review_id: uuid.UUID, revision: int) -> None:
        """Never raises: a lost job is found by the sweep."""


class ArqJobs:
    def __init__(self, get_queue: Callable[[], Awaitable[Any]]) -> None:
        self._get_queue = get_queue

    async def send(self, job: str, review_id: uuid.UUID, revision: int) -> None:
        try:
            queue = await self._get_queue()
            # With the revision: Arq drops a job id that is still running, and a review can be
            # evaluated again while the last run is finishing.
            await queue.enqueue_job(job, str(review_id), _job_id=f"{job}:{review_id}:{revision}")
        except Exception as exc:  # noqa: BLE001
            log.warning(
                "pii_enqueue_failed",
                extra={"review_id": str(review_id), "error": type(exc).__name__},
            )


RepoFactory = Callable[[], AbstractAsyncContextManager[PrivacyRepository]]


def sql_repo_factory(sessions: async_sessionmaker[AsyncSession]) -> RepoFactory:
    @asynccontextmanager
    async def open_repo() -> AsyncIterator[PrivacyRepository]:
        async with sessions() as session:
            yield SqlPrivacyRepository(session)

    return open_repo


@dataclass(frozen=True)
class Options:
    enabled: bool = False
    overdue_days: int = 7
    llm_max_calls: int = 20
    min_confidence: float = 0.7
    llm_trusted: bool = False
    cloud: tuple[str, ...] = ()

    @classmethod
    def of(cls, s: Settings) -> "Options":
        cloud: list[str] = [s.llm_provider] if s.llm_provider != "local" else []
        if s.cohere_api_key is not None:
            cloud.append("cohere")
        if s.embed_provider != "local" and s.embed_provider not in cloud:
            cloud.append(s.embed_provider)
        return cls(
            enabled=s.pii_review_enabled,
            overdue_days=s.pii_review_overdue_days,
            llm_max_calls=s.pii_llm_max_calls,
            min_confidence=s.pii_label_min_confidence,
            llm_trusted=s.pii_llm_trusted,
            cloud=tuple(cloud),
        )


@dataclass(frozen=True)
class Caller:
    owner: bool
    decider: bool
    takeover: bool  # FR-PII-24: may approve in place of the uploader

    @property
    def sees(self) -> bool:
        return self.owner or self.decider

    @property
    def approves(self) -> bool:
        return self.owner or self.takeover


@dataclass
class Open:
    """One review, locked, with who is asking."""

    repo: PrivacyRepository
    review: Review
    version: ReviewVersion
    caller: Caller


def _now() -> datetime:
    return datetime.now(UTC)


class PrivacyService:
    def __init__(
        self,
        repos: RepoFactory,
        versions: Versions,
        detector: Detector,
        access: AccessService,
        people: People,
        jobs: Jobs,
        options: Options,
        llm: LabelLLM | None = None,
        clock: Callable[[], datetime] = _now,
    ) -> None:
        self._repos = repos
        self._versions = versions
        self._detector = detector
        self._access = access
        self._people = people
        self._jobs = jobs
        self._o = options
        self._llm = llm
        self._clock = clock
        self._copies: OrderedDict[tuple[uuid.UUID, int], ReviewCopy] = OrderedDict()
        self._results: OrderedDict[tuple[uuid.UUID, int, int], Result] = OrderedDict()
        self._loading = asyncio.Lock()
        self._swept: uuid.UUID | None = None

    def now(self) -> datetime:
        return self._clock()

    # --- ReviewGate (called by ingestion) -----------------------------------------------------
    @property
    def enabled(self) -> bool:
        return self._o.enabled

    async def open(self, version: ReviewVersion, parsed: ParsedDocument) -> None:
        review_id = await self._ensure(version)
        if review_id is None:
            return  # a run before this one got further
        copy = ReviewCopy(title=version.title, filename=version.filename, parsed=parsed)
        await self._save(version, copy)
        await self._evaluate(review_id, copy)

    async def hold(self, version: ReviewVersion, parsed: ParsedDocument) -> None:
        await self._save(
            version, ReviewCopy(title=version.title, filename=version.filename, parsed=parsed)
        )

    async def resume(self, version: ReviewVersion) -> None:
        review_id = await self._ensure(version)
        if review_id is not None:
            await self._jobs.send(EVALUATE_JOB, review_id, 0)

    async def drop(self, versions: Sequence[ReviewVersion]) -> None:
        async with self._repos() as repo:
            for review in await repo.reviews(None, version_ids=[v.version_id for v in versions]):
                locked = await repo.review(review.id, lock=True)
                if locked is not None:
                    close_deleted(locked, self._clock())
            await repo.commit()
        for v in versions:
            await self._delete_copy(v.tenant_id, v.document_id, v.version, v.version_id)

    async def briefs(
        self, tenant_id: uuid.UUID, version_ids: Sequence[uuid.UUID]
    ) -> dict[uuid.UUID, ReviewBrief]:
        async with self._repos() as repo:
            found = await repo.reviews(tenant_id, version_ids=version_ids)
        return {r.version_id: ReviewBrief(review_id=r.id, state=r.state) for r in found}

    async def check_category(
        self, tenant_id: uuid.UUID, category_id: uuid.UUID | None
    ) -> uuid.UUID | None:
        if category_id is None:
            return None
        async with self._repos() as repo:
            known = {c.id: c for c in await policy_store.categories(repo, tenant_id)}
        if category_id not in known or not known[category_id].enabled:
            raise UnknownCategory("unknown or disabled category")
        return category_id

    async def start_again(self, before: ReviewVersion, new: ReviewVersion) -> None:
        """FR-PII-27: the text of the earlier review is used again, with its marks; without one
        the worker parses the original."""
        copy = await self._read_copy(before)
        marks: list[dict[str, Any]] = []
        if copy is not None:
            await self._save(
                new, ReviewCopy(title=copy.title, filename=copy.filename, parsed=copy.parsed)
            )
            async with self._repos() as repo:
                review = await repo.review_of(before.version_id)
            if review is not None:
                marks = [
                    c.model_dump(mode="json") for c in corrections_of(review) if c.kind == "mark"
                ]
        review_id = await self._ensure(new, marks)
        if review_id is not None:
            await self._jobs.send(EVALUATE_JOB, review_id, 0)

    async def _ensure(
        self, v: ReviewVersion, marks: Sequence[dict[str, Any]] = ()
    ) -> uuid.UUID | None:
        """The review to evaluate; None when it is past that."""
        async with self._repos() as repo:
            review = await repo.review_of(v.version_id)
            if review is None:
                review = Review(
                    id=uuid.uuid4(),
                    tenant_id=v.tenant_id,
                    document_id=v.document_id,
                    version_id=v.version_id,
                    version=v.version,
                    owner_id=v.uploaded_by,
                    category_id=v.category_id or general_category_id(v.tenant_id),
                    state=ReviewState.EVALUATING.value,
                    revision=0,
                    evaluation=0,
                    attempts=0,
                    policies={},
                    entities=[],
                    corrections=list(marks),
                    settled=False,
                    detections=0,
                    uncertain=0,
                    cleared=False,
                )
                repo.add(review)
                try:
                    await repo.commit()
                except IntegrityError:
                    await repo.rollback()
                    review = await repo.review_of(v.version_id)
                    if review is None:
                        raise
            if review.state != ReviewState.EVALUATING:
                return None
            if review.attempts or review.error:
                review.attempts, review.error = 0, None
                await repo.commit()
            return review.id

    # --- Evaluation ---------------------------------------------------------------------------
    async def evaluate(self, review_id: uuid.UUID) -> str:
        """The worker job. A failure is tried again, then the version fails like a failed parse
        (FR-ING-12) and can be retried."""
        try:
            return await self._evaluate(review_id, in_ingest=False)
        except RetryLater:
            raise
        except Exception as exc:
            attempts = await self._failed(review_id, ERR_EVALUATE)
            log.warning(
                "pii_evaluate_failed",
                extra={
                    "review_id": str(review_id),
                    "attempt": str(attempts),
                    "error": type(exc).__name__,
                },
            )
            if attempts is None:
                return "gone"
            if attempts < MAX_ATTEMPTS:
                raise RetryLater(backoff_s(attempts, BACKOFF_S)) from None
            async with self._repos() as repo:
                review = await repo.review(review_id)
            if review is not None and review.state == ReviewState.EVALUATING:
                await self._versions.fail(review.version_id)
            return "failed"

    async def _failed(self, review_id: uuid.UUID, error: str) -> int | None:
        async with self._repos() as repo:
            review = await repo.review(review_id, lock=True)
            if review is None:
                return None
            review.attempts += 1
            review.error = error
            attempts = review.attempts
            await repo.commit()
        return attempts

    async def _evaluate(
        self, review_id: uuid.UUID, copy: ReviewCopy | None = None, in_ingest: bool = True
    ) -> str:
        async with self._repos() as repo:
            review = await repo.review(review_id)
        if review is None or review.state != ReviewState.EVALUATING:
            return "skipped"
        v = await self._version(review)
        if v is None:
            await self._close(review_id)
            return "gone"
        if not in_ingest and v.status == "quarantined":
            raise RetryLater(COMMIT_WAIT_S)  # FR-PII-12: the manager's release is not saved yet
        if not in_ingest and v.status != "awaiting_review":
            return "skipped"  # the ingest job, or its retry, evaluates it
        if copy is None:
            copy = await self._read_copy(v)
        if copy is None:  # none yet, or unreadable: from the original
            copy = ReviewCopy(
                title=v.title, filename=v.filename, parsed=await self._versions.parse(v)
            )
        if copy.detections is None:
            detected = await self._detector.detect_texts(list(copy.texts.values()))
            copy.detections = await asyncio.to_thread(locate, copy, detected)
        alias_code = await self._versions.alias_code(v.tenant_id, v.document_id)
        category_id = review.category_id
        for _ in range(MAX_ATTEMPTS):
            async with self._repos() as repo:
                policy, pins = await policy_store.load(repo, v.tenant_id, category_id)
                names = {c.id: c.name for c in await policy_store.categories(repo, v.tenant_id)}
                rules = self._rules(policy, await repo.requests([review_id]))
            await self._label(copy, category_id, names.get(category_id, ""), rules)
            await self._save(v, copy)
            async with self._repos() as repo:
                await repo.share_policies(v.tenant_id)
                review = await repo.review(review_id, lock=True)
                if review is None or review.state != ReviewState.EVALUATING:
                    return "skipped"
                _, latest = await policy_store.load(repo, v.tenant_id, review.category_id)
                if latest != pins or review.category_id != category_id:
                    category_id = review.category_id  # before the rollback expires the row
                    await repo.rollback()  # someone saved a policy meanwhile
                    continue
                review.policies = pins
                review.alias_code = alias_code
                review.evaluation += 1
                review.attempts, review.error = 0, None
                review.settled = False
                requests = await repo.requests([review.id])
                self._lapse(repo, review, requests, policy)
                requests = [
                    *requests,
                    *self._hold_corrections(repo, review, copy, policy, requests),
                ]
                result = await self._compute(copy, review, policy, requests)
                self._write(repo, review, result, requests)
                await repo.replace_counts(review.id, self._counts(review, result))
                self._log(repo, None, "evaluated", review, detections=review.detections)
                await repo.commit()
                self._remember(review, result)
                return review.state
        raise RuntimeError("the policy kept changing")

    async def _label(
        self, copy: ReviewCopy, category_id: uuid.UUID, category: str, rules: Rules
    ) -> None:
        found = copy.detections or []
        # An answer of the LLM is kept as long as the question is the same.
        keep = copy.category_id == str(category_id)
        ruled = await asyncio.to_thread(by_rules, copy, category, found)
        found = [
            old if keep and old.via == "llm" else new for old, new in zip(found, ruled, strict=True)
        ]
        copy.category_id = str(category_id)
        if self._llm is not None:
            found = await by_llm(self._llm, copy, category, found, rules, self._o.llm_max_calls)
        copy.detections = found

    def _lapse(
        self,
        repo: PrivacyRepository,
        review: Review,
        requests: Sequence[ReviewRequest],
        policy: PolicySet,
    ) -> None:
        """FR-PII-21: the type was locked since the exception was asked for."""
        for r in requests:
            if (
                r.kind == RequestKind.EXCEPTION
                and r.state in (RequestState.OPEN, RequestState.ACCEPTED)
                and r.entity
                and r.action
                and not policy.allows(r.entity, Action(r.action))
            ):
                r.state = RequestState.WITHDRAWN.value
                r.decided_at = self._clock()
                r.decision_reason = "the type is locked now"
                self._log(
                    repo, None, "exception_lapsed", review, request=str(r.id), entity=r.entity
                )

    def _hold_corrections(
        self,
        repo: PrivacyRepository,
        review: Review,
        copy: ReviewCopy,
        policy: PolicySet,
        requests: Sequence[ReviewRequest],
    ) -> list[ReviewRequest]:
        """BR-PII-02, D-0223: a correction made before its type was locked waits for an admin, as
        it would if it were made now. Only an answer about the lock itself stays: an accepted
        "uncertain" said nothing about the certain values in the same correction."""
        rules = self._rules(policy, requests)
        corrections = corrections_of(review)
        new = []
        for c in corrections:
            entity = None if c.request_id else rules.weakens_lock(copy.detections or [], c)
            if entity is None:
                continue
            row = self._request(
                review,
                RequestKind.LOCKED_CORRECTION,
                uuid.UUID(c.user_id),
                entity=entity,
                label=c.label.value if c.label else None,
            )
            repo.add(row)
            c.pending, c.request_id = True, str(row.id)
            self._log(
                repo, None, "correction_requested", review, correction=c.id, entities=[entity]
            )
            new.append(row)
        if new:
            review.corrections = [c.model_dump(mode="json") for c in corrections]
        return new

    # --- The result of a revision -------------------------------------------------------------
    def _rules(
        self, policy: PolicySet, requests: Iterable[ReviewRequest], settled: bool = False
    ) -> Rules:
        return Rules(
            policy=policy,
            exceptions=[
                Rule(entity=r.entity, label=Label(r.label), action=Action(r.action))
                for r in requests
                if r.kind == RequestKind.EXCEPTION
                and r.state == RequestState.ACCEPTED
                and r.entity
                and r.label
                and r.action
            ],
            min_confidence=self._o.min_confidence,
            llm_trusted=self._o.llm_trusted,
            settled=settled,
        )

    async def _compute(
        self,
        copy: ReviewCopy,
        review: Review,
        policy: PolicySet,
        requests: Sequence[ReviewRequest],
    ) -> Result:
        rules = self._rules(policy, requests, review.settled)
        return await asyncio.to_thread(
            compute, copy, rules, corrections_of(review), review.alias_code or ""
        )

    def _counts(self, review: Review, result: Result) -> list[ReviewCount]:
        return [
            ReviewCount(
                tenant_id=review.tenant_id,
                review_id=review.id,
                entity=entity,
                label=label.value,
                action=action.value,
                level=level.value,
                uncertain=uncertain,
                wrong=wrong,
                marked=marked,
                count=count,
            )
            for (entity, label, action, level, uncertain, wrong, marked), count in (
                result.counts().items()
            )
        ]

    def _write(
        self,
        repo: PrivacyRepository,
        review: Review,
        result: Result,
        requests: Sequence[ReviewRequest],
        new: Sequence[ReviewRequest] = (),
    ) -> None:
        """A new revision, the request for its uncertain detections, and the state that follows."""
        review.revision += 1
        review.detections = sum(not i.wrong for i in result.items)
        review.uncertain = result.uncertain
        # Wrong ones too: taking the correction back must find the policy of today.
        review.entities = sorted({i.entity for i in result.items})
        everything = [*requests, *new]
        asked = [
            r
            for r in everything
            if r.kind == RequestKind.UNCERTAIN and r.state == RequestState.OPEN
        ]
        if review.uncertain and not asked:
            row = self._request(review, RequestKind.UNCERTAIN, None)
            repo.add(row)
            everything.append(row)
        for r in asked if not review.uncertain else []:
            r.state = RequestState.WITHDRAWN.value
            r.decided_at = self._clock()
        self._follow(review, everything)

    def _follow(self, review: Review, requests: Iterable[ReviewRequest]) -> None:
        """FR-PII-17: an admin decides first, the uploader approves last."""
        waits = any(r.state == RequestState.OPEN for r in requests)
        to = ReviewState.ADMIN_DECISION if waits else ReviewState.UPLOADER_REVIEW
        if review.state != to:
            move(review, to, self._clock())

    def _request(
        self, review: Review, kind: RequestKind, user_id: uuid.UUID | None, **kw: Any
    ) -> ReviewRequest:
        return ReviewRequest(
            id=uuid.uuid4(),
            tenant_id=review.tenant_id,
            review_id=review.id,
            kind=kind.value,
            state=RequestState.OPEN.value,
            requested_by=user_id,
            requested_at=self._clock(),
            self_decided=False,
            **kw,
        )

    async def _read_copy(self, v: ReviewVersion) -> ReviewCopy | None:
        try:
            raw = await self._versions.load_copy(v)
            return (
                None
                if raw is None
                else await asyncio.to_thread(ReviewCopy.model_validate_json, raw)
            )
        except (DecryptionError, ValidationError) as exc:
            log.error(
                "review_copy_unreadable",
                extra={"version_id": str(v.version_id), "error": type(exc).__name__},
            )
            return None

    async def _save(self, v: ReviewVersion, copy: ReviewCopy) -> None:
        data = await asyncio.to_thread(lambda: copy.model_dump_json().encode())
        await self._versions.save_copy(v, data)

    async def _copy(self, review: Review, v: ReviewVersion) -> ReviewCopy:
        key = (review.id, review.evaluation)
        if key not in self._copies:
            async with self._loading:
                if key not in self._copies:
                    copy = await self._read_copy(v)
                    if copy is None:
                        raise ConflictError("The review copy cannot be read. Evaluate it again.")
                    _put(self._copies, key, copy)
        self._copies.move_to_end(key)
        return self._copies[key]

    def _remember(self, review: Review, result: Result) -> None:
        """Only after the commit: a revision that was rolled back must not be shown."""
        _put(self._copies, (review.id, review.evaluation), result.copy)
        _put(self._results, (review.id, review.evaluation, review.revision), result)

    async def _result(
        self, repo: PrivacyRepository, review: Review, v: ReviewVersion
    ) -> tuple[Result, PolicySet, list[ReviewRequest]]:
        policy, _ = await policy_store.load(
            repo, review.tenant_id, review.category_id, review.policies
        )
        requests = await repo.requests([review.id])
        key = (review.id, review.evaluation, review.revision)
        result = self._results.get(key)
        if result is None:
            result = await self._compute(await self._copy(review, v), review, policy, requests)
            _put(self._results, key, result)
        self._results.move_to_end(key)
        return result, policy, requests

    # --- Who may do what ----------------------------------------------------------------------
    async def _version(self, review: Review) -> ReviewVersion | None:
        found = await self._versions.many(review.tenant_id, [review.version_id])
        return found.get(review.version_id)

    def overdue(self, review: Review) -> bool:
        return (
            review.waiting_since is not None
            and self._clock() - review.waiting_since >= timedelta(days=self._o.overdue_days)
        )

    async def _caller(
        self,
        user: CurrentUser,
        review: Review,
        v: ReviewVersion,
        active: Sequence[CurrentUser] | None = None,
    ) -> Caller:
        departments = v.department_ids
        owner = review.owner_id == user.id and await self._access.can_review_own(user, departments)
        decider = await self._access.can_manage_document(user, departments)
        takeover = False
        if decider and not owner:
            takeover = self.overdue(review)
            if not takeover:
                if active is None:
                    active = await self._people.active_users(review.tenant_id)
                uploader = next((u for u in active if u.id == review.owner_id), None)
                takeover = uploader is None or not await self._access.can_review_own(
                    uploader, departments
                )
        return Caller(owner=owner, decider=decider, takeover=takeover)

    @asynccontextmanager
    async def _locked(self, user: CurrentUser, review_id: uuid.UUID) -> AsyncIterator[Open]:
        async with self._repos() as repo:
            review = await repo.review(review_id, user.tenant_id, lock=True)
            v = await self._version(review) if review is not None else None
            if review is None or v is None:
                raise NotFoundError(str(review_id))
            caller = await self._caller(user, review, v)
            if not caller.sees:
                raise NotFoundError(str(review_id))
            yield Open(repo, review, v, caller)

    @staticmethod
    def _same_revision(review: Review, revision: int) -> None:
        if review.revision != revision:
            raise ConflictError(f"the review is at revision {review.revision} now")

    def _log(
        self,
        repo: PrivacyRepository,
        user_id: uuid.UUID | None,
        kind: str,
        review: Review,
        **refs: Any,
    ) -> None:
        repo.add(
            AuditRow(
                id=uuid.uuid4(),
                tenant_id=review.tenant_id,
                at=self._clock(),
                user_id=user_id,
                kind=kind,
                review_id=review.id,
                document_id=review.document_id,
                refs={
                    "version_id": str(review.version_id),
                    "revision": review.revision,
                    "policies": dict(review.policies),
                    **refs,
                },
            )
        )

    # --- Reading a review ---------------------------------------------------------------------
    async def queue(
        self,
        user: CurrentUser,
        states: Sequence[ReviewState] | None = None,
        mine: bool = False,
        overdue: bool = False,
    ) -> list[ReviewSummary]:
        async with self._repos() as repo:
            rows = await repo.reviews(user.tenant_id, states or sorted(OPEN_STATES))
            requests = await repo.requests([r.id for r in rows])
            viewed = await repo.viewed([r.id for r in rows], user.id)
        versions = await self._versions.many(user.tenant_id, [r.version_id for r in rows])
        active = await self._people.active_users(user.tenant_id)
        emails = await self._people.emails(user.tenant_id, {r.owner_id for r in rows})
        out = []
        for review in rows:
            v = versions.get(review.version_id)
            if v is None or (mine and review.owner_id != user.id):
                continue
            if overdue and not self.overdue(review):
                continue
            caller = await self._caller(user, review, v, active)
            if caller.sees:
                mine_requests = [r for r in requests if r.review_id == review.id]
                out.append(self._summary(review, v, caller, mine_requests, emails, viewed))
        return out

    def _summary(
        self,
        review: Review,
        v: ReviewVersion,
        caller: Caller,
        requests: Sequence[ReviewRequest],
        emails: Mapping[uuid.UUID, str],
        viewed: Collection[uuid.UUID],
    ) -> ReviewSummary:
        state = ReviewState(review.state)
        return ReviewSummary(
            id=review.id,
            document_id=review.document_id,
            version_id=review.version_id,
            version=review.version,
            title=v.title,
            department_ids=v.department_ids,
            category_id=review.category_id,
            state=state,
            revision=review.revision,
            owner_id=review.owner_id,
            owner_email=emails.get(review.owner_id),
            viewed=review.id in viewed,
            detections=review.detections,
            uncertain=review.uncertain,
            open_requests=sum(r.state == RequestState.OPEN for r in requests),
            waiting_since=review.waiting_since,
            overdue=self.overdue(review),
            created_at=review.created_at,
            can_edit=state in WAITING,
            can_decide=state == ReviewState.ADMIN_DECISION and caller.decider,
            can_approve=state == ReviewState.UPLOADER_REVIEW and caller.approves,
        )

    async def detail(self, user: CurrentUser, review_id: uuid.UUID) -> ReviewDetail:
        async with self._repos() as repo:
            review, v, caller = await self._visible(repo, user, review_id)
            requests = await repo.requests([review.id])
            earlier = await self._earlier(repo, review)
            viewed = await repo.viewed([review.id], user.id)
            policy, _ = await policy_store.load(
                repo, review.tenant_id, review.category_id, review.policies or None
            )
        corrections = [correction_out(c) for c in corrections_of(review)]
        named = {review.owner_id, *(c.user_id for c in corrections)}
        named |= {x for r in requests for x in (r.requested_by, r.decided_by) if x is not None}
        emails = await self._people.emails(review.tenant_id, named)
        return ReviewDetail(
            **self._summary(review, v, caller, requests, emails, viewed).model_dump(),
            filename=v.filename,
            policy_versions=dict(review.policies),
            requests=[request_out(r) for r in requests],
            corrections=corrections,
            earlier_exceptions=earlier,
            types=policy_store.entity_infos(policy.locks),
            people=emails,
            error=review.error,
        )

    async def _earlier(self, repo: PrivacyRepository, review: Review) -> list[EarlierException]:
        """FR-PII-27: accepted exceptions of the version released before this one."""
        before = [
            r
            for r in await repo.reviews(
                review.tenant_id, [ReviewState.RELEASED], document_ids=[review.document_id]
            )
            if r.version < review.version
        ]
        if not before:
            return []
        last = max(before, key=lambda r: r.version)
        return [
            EarlierException(
                entity=r.entity,
                label=Label(r.label) if r.label else None,
                action=Action(r.action),
                reason=r.reason,
            )
            for r in await repo.requests([last.id])
            if r.kind == RequestKind.EXCEPTION
            and r.state == RequestState.ACCEPTED
            and r.entity
            and r.action
        ]

    async def _visible(
        self, repo: PrivacyRepository, user: CurrentUser, review_id: uuid.UUID
    ) -> tuple[Review, ReviewVersion, Caller]:
        review = await repo.review(review_id, user.tenant_id)
        v = await self._version(review) if review is not None else None
        if review is None or v is None:
            raise NotFoundError(str(review_id))
        caller = await self._caller(user, review, v)
        if not caller.sees:
            raise NotFoundError(str(review_id))
        return review, v, caller

    async def _shown(self, user: CurrentUser, review_id: uuid.UUID) -> tuple[Review, Result]:
        """BR-PII-07: the review copy. Every view is logged, once per ten minutes of paging."""
        async with self._repos() as repo:
            review, v, caller = await self._visible(repo, user, review_id)
            state = ReviewState(review.state)
            if state == ReviewState.EVALUATING:
                raise WrongState("the review is still being evaluated")
            if state == ReviewState.REJECTED:
                raise NotFoundError(str(review_id))
            if state == ReviewState.RELEASED and not caller.decider:
                raise Denied("the review is closed")
            result, _, _ = await self._result(repo, review, v)
            since = self._clock() - VIEW_AGAIN
            if not await repo.viewed_since(review.id, user.id, since):
                self._log(repo, user.id, "viewed", review)
                await repo.commit()
        return review, result

    async def parts(
        self, user: CurrentUser, review_id: uuid.UUID, offset: int, limit: int
    ) -> PartsPage:
        review, result = await self._shown(user, review_id)
        pieces = await asyncio.to_thread(lambda: result.pieces)
        page = pieces[offset : offset + limit]
        made = await asyncio.to_thread(behind, result, corrections_of(review))
        return PartsPage(
            revision=review.revision,
            parts=[part_out(result, at, a, b, made) for at, a, b in page],
            total=len(pieces),
            next_offset=offset + limit if offset + limit < len(pieces) else None,
        )

    async def groups(
        self,
        user: CurrentUser,
        review_id: uuid.UUID,
        offset: int,
        limit: int,
        *,
        entity: str | None = None,
        label: Label | None = None,
        action: Action | None = None,
        uncertain: bool | None = None,
    ) -> GroupsPage:
        review, result = await self._shown(user, review_id)
        found = [
            g
            for g in result.groups
            if (entity is None or g.items[0].entity == entity)
            and (label is None or g.items[0].label == label)
            and (action is None or g.items[0].action == action)
            and (uncertain is None or g.items[0].uncertain == uncertain)
        ]
        made = await asyncio.to_thread(behind, result, corrections_of(review))
        found.sort(key=lambda g: (not g.items[0].uncertain, g.number))
        return GroupsPage(
            revision=review.revision,
            groups=[group_out(g.number, g.items, made) for g in found[offset : offset + limit]],
            total=len(found),
            next_offset=offset + limit if offset + limit < len(found) else None,
        )

    # --- Changes by a reviewer ----------------------------------------------------------------
    async def _changed(
        self,
        o: Open,
        user: CurrentUser,
        policy: PolicySet,
        requests: Sequence[ReviewRequest],
        corrections: Sequence[Correction],
        kind: str,
        new: Sequence[ReviewRequest] = (),
        **refs: Any,
    ) -> int:
        """Stores the corrections and the result they give as the next revision."""
        o.review.corrections = [c.model_dump(mode="json") for c in corrections]
        copy = await self._copy(o.review, o.version)
        result = await self._compute(copy, o.review, policy, requests)
        self._write(o.repo, o.review, result, requests, new)
        await o.repo.replace_counts(o.review.id, self._counts(o.review, result))
        self._log(o.repo, user.id, kind, o.review, **refs)
        await o.repo.commit()
        self._remember(o.review, result)
        return o.review.revision

    async def correct(self, user: CurrentUser, review_id: uuid.UUID, body: CorrectionIn) -> int:
        """FR-PII-15, FR-PII-16"""
        targets = [body.group is not None, body.detection is not None, body.unit is not None]
        if sum(targets) != 1 or body.wrong == (body.label is not None):
            raise InvalidChange("name one target, and either wrong or a label")
        async with self._locked(user, review_id) as o:
            require_waiting(o.review)
            self._same_revision(o.review, body.revision)
            result, policy, requests = await self._result(o.repo, o.review, o.version)
            items = targets_of(result, body)
            if not items:
                raise InvalidChange("nothing there to correct")
            found = result.copy.detections or []
            correction = Correction(
                id=str(uuid.uuid4()),
                kind="wrong" if body.wrong else "label",
                ids=[] if body.unit is not None else ranges(i.id for i in items),
                unit=body.unit,
                label=body.label,
                user_id=str(user.id),
                created_at=self._clock().isoformat(),
            )
            corrections = corrections_of(o.review)
            entities = sorted({i.entity for i in items})
            refs: dict[str, Any] = {
                "correction": correction.id,
                "what": correction.kind,
                "label": body.label.value if body.label else None,
                "entities": entities,
                "count": len(items),
            }
            rules = self._rules(policy, requests)
            locked = rules.weakens_lock(found, correction)
            if locked is not None:
                request = self._request(
                    o.review,
                    RequestKind.LOCKED_CORRECTION,
                    user.id,
                    entity=locked,
                    label=body.label.value if body.label else None,
                )
                o.repo.add(request)
                correction.pending, correction.request_id = True, str(request.id)
                o.review.corrections = [
                    c.model_dump(mode="json") for c in [*corrections, correction]
                ]
                self._follow(o.review, [*requests, request])
                self._log(o.repo, user.id, "correction_requested", o.review, **refs)
                await o.repo.commit()
                return o.review.revision
            if any(rules.unsure(found[i.id]) for i in items):
                # D-0218: also after an admin accepted the first answer.
                o.review.settled = False
                if o.caller.owner:
                    for r in requests:
                        if r.kind == RequestKind.UNCERTAIN and r.state == RequestState.OPEN:
                            r.requested_by = user.id
                    if not any(
                        r.kind == RequestKind.UNCERTAIN and r.state == RequestState.OPEN
                        for r in requests
                    ):
                        request = self._request(o.review, RequestKind.UNCERTAIN, user.id)
                        o.repo.add(request)
                        requests = [*requests, request]
            return await self._changed(
                o, user, policy, requests, [*corrections, correction], "corrected", **refs
            )

    async def mark(self, user: CurrentUser, review_id: uuid.UUID, body: MarkIn) -> int:
        """FR-PII-32"""
        if body.entity not in ENTITIES:
            raise InvalidChange("unknown type")
        async with self._locked(user, review_id) as o:
            require_waiting(o.review)
            self._same_revision(o.review, body.revision)
            result, policy, requests = await self._result(o.repo, o.review, o.version)
            start, end = selection(result.copy.texts.get(body.at), body)
            # Saving a policy evaluates the reviews it changes, so for the types found so far
            # today's versions say the same; a type marked for the first time needs them.
            policy, o.review.policies = await policy_store.load(
                o.repo, o.review.tenant_id, o.review.category_id
            )
            correction = Correction(
                id=str(uuid.uuid4()),
                kind="mark",
                at=body.at,
                start=start,
                end=end,
                entity=body.entity,
                user_id=str(user.id),
                created_at=self._clock().isoformat(),
            )
            return await self._changed(
                o,
                user,
                policy,
                requests,
                [*corrections_of(o.review), correction],
                "marked",
                correction=correction.id,
                entities=[body.entity],
            )

    async def undo(self, user: CurrentUser, review_id: uuid.UUID, correction_id: uuid.UUID) -> int:
        """Whoever made a correction or mark can take it back before the approval."""
        async with self._locked(user, review_id) as o:
            require_waiting(o.review)
            corrections = corrections_of(o.review)
            mine = next((c for c in corrections if c.id == str(correction_id)), None)
            if mine is None:
                raise NotFoundError(str(correction_id))
            if mine.user_id != str(user.id):
                raise Denied("made by someone else")
            _, policy, requests = await self._result(o.repo, o.review, o.version)
            for r in requests:
                if str(r.id) == mine.request_id and r.state == RequestState.OPEN:
                    r.state = RequestState.WITHDRAWN.value
                    r.decided_at = self._clock()
            rest = [c for c in corrections if c is not mine]
            return await self._changed(
                o, user, policy, requests, rest, "undone", correction=mine.id, what=mine.kind
            )

    async def change_category(
        self, user: CurrentUser, review_id: uuid.UUID, revision: int, category_id: uuid.UUID
    ) -> int:
        async with self._repos() as repo:
            await self._visible(repo, user, review_id)
        try:
            await self.check_category(user.tenant_id, category_id)
        except UnknownCategory as exc:
            raise InvalidChange(str(exc)) from None
        async with self._locked(user, review_id) as o:
            require_waiting(o.review)
            self._same_revision(o.review, revision)
            before = o.review.category_id
            if before == category_id:
                return o.review.revision
            await self._versions.set_category(user.tenant_id, o.review.document_id, category_id)
            o.review.category_id = category_id
            self._again(o.review)
            self._log(
                o.repo,
                user.id,
                "category_changed",
                o.review,
                category_from=str(before),
                category_to=str(category_id),
            )
            await o.repo.commit()
        await self._jobs.send(EVALUATE_JOB, o.review.id, o.review.revision)
        return o.review.revision

    def _again(self, review: Review) -> None:
        move(review, ReviewState.EVALUATING, self._clock())
        review.revision += 1  # an approval of the old result must not fit any more
        review.attempts, review.error = 0, None

    async def evaluate_again(self, user: CurrentUser, review_id: uuid.UUID) -> int:
        """For a review copy that cannot be read, or an evaluation that gave up."""
        async with self._locked(user, review_id) as o:
            if o.review.state == ReviewState.EVALUATING:
                if o.review.attempts < MAX_ATTEMPTS:
                    raise WrongState("the review is being evaluated")
                if not await self._versions.reopen(o.review.version_id):
                    raise WrongState("the document itself failed; try it again there")
                o.review.attempts, o.review.error = 0, None
                o.review.revision += 1
            else:
                self._again(o.review)
            self._log(o.repo, user.id, "evaluated_again", o.review)
            await o.repo.commit()
        await self._jobs.send(EVALUATE_JOB, o.review.id, o.review.revision)
        return o.review.revision

    # --- Requests and decisions (FR-PII-17) ---------------------------------------------------
    async def _masked(self, text: str | None) -> str | None:
        """NFR-PII-04: people write names into reasons."""
        if not text:
            return None
        detected = await self._detector.detect_texts([text])
        return mask(text, detected.detections[0])

    async def request(self, user: CurrentUser, review_id: uuid.UUID, body: RequestIn) -> uuid.UUID:
        reason = await self._masked(body.reason)
        kind = RequestKind(body.kind)
        async with self._locked(user, review_id) as o:
            require_waiting(o.review)
            policy, _ = await policy_store.load(
                o.repo, o.review.tenant_id, o.review.category_id, o.review.policies
            )
            fields: dict[str, Any] = {}
            if kind == RequestKind.EXCEPTION:
                if body.entity not in ENTITIES or body.label is None or body.action is None:
                    raise InvalidChange("an exception names a type, a label and an action")
                if not policy.allows(body.entity, body.action):
                    raise InvalidChange(f"{body.entity} is locked")
                if body.action == Action.PARTIAL and body.entity in NO_PARTIAL:
                    raise InvalidChange(f"{body.entity} has no partial form")
                fields = {
                    "entity": body.entity,
                    "label": body.label.value,
                    "action": body.action.value,
                }
            requests = await o.repo.requests([o.review.id])
            row = self._request(o.review, kind, user.id, reason=reason, **fields)
            o.repo.add(row)
            self._follow(o.review, [*requests, row])
            self._log(
                o.repo, user.id, "requested", o.review, request=str(row.id), what=kind, **fields
            )
            await o.repo.commit()
            return row.id

    async def withdraw(
        self, user: CurrentUser, review_id: uuid.UUID, request_id: uuid.UUID
    ) -> None:
        async with self._locked(user, review_id) as o:
            require_waiting(o.review)
            row = await o.repo.request(request_id, review_id)
            if row is None:
                raise NotFoundError(str(request_id))
            if row.requested_by != user.id or row.kind not in ("exception", "manual_review"):
                raise Denied("only your own request")
            if row.state != RequestState.OPEN:
                raise ConflictError("already decided")
            row.state = RequestState.WITHDRAWN.value
            row.decided_at = self._clock()
            self._follow(o.review, await o.repo.requests([o.review.id]))
            self._log(o.repo, user.id, "withdrawn", o.review, request=str(row.id))
            await o.repo.commit()

    async def _alone(self, user: CurrentUser, v: ReviewVersion) -> bool:
        """BR-PII-04: nobody else could decide."""
        for other in await self._people.active_users(user.tenant_id):
            if other.id != user.id and await self._access.can_manage_document(
                other, v.department_ids
            ):
                return False
        return True

    async def decide(
        self, user: CurrentUser, review_id: uuid.UUID, request_id: uuid.UUID, body: DecisionIn
    ) -> int:
        reason = await self._masked(body.reason)
        async with self._locked(user, review_id) as o:
            if not o.caller.decider:
                raise Denied("an admin of every department decides")
            require_waiting(o.review)
            row = await o.repo.request(request_id, review_id)
            if row is None:
                raise NotFoundError(str(request_id))
            if row.state != RequestState.OPEN:
                raise ConflictError("already decided")
            self._same_revision(o.review, body.revision)
            result, policy, requests = await self._result(o.repo, o.review, o.version)
            row = next(r for r in requests if r.id == request_id)
            if row.requested_by == user.id or (
                row.kind == RequestKind.UNCERTAIN
                and o.caller.approves
                and self._corrected_unsure(user, o.review, result, policy, requests)
            ):
                if not await self._alone(user, o.version):
                    raise Denied("somebody else has to decide your own request")
                row.self_decided = True
            row.state = (RequestState.ACCEPTED if body.accept else RequestState.DENIED).value
            row.decided_by = user.id
            row.decided_at = self._clock()
            row.decision_reason = reason
            corrections = self._decided(o.review, row, body.accept, result, policy, requests)
            return await self._changed(
                o,
                user,
                policy,
                requests,
                corrections,
                "decided",
                request=str(row.id),
                what=row.kind,
                entity=row.entity,
                accepted=body.accept,
                self_decided=row.self_decided,
            )

    def _corrected_unsure(
        self,
        user: CurrentUser,
        review: Review,
        result: Result,
        policy: PolicySet,
        requests: Sequence[ReviewRequest],
    ) -> bool:
        """BR-PII-04: accepting the uncertain detections would accept the user's own labels, also
        those given before the label mattered."""
        found, rules = result.copy.detections or [], self._rules(policy, requests)
        return any(
            rules.unsure(found[n])
            for c in corrections_of(review)
            if c.kind != "mark" and c.user_id == str(user.id)
            for n in ids_of(found, c)
        )

    def _decided(
        self,
        review: Review,
        row: ReviewRequest,
        accept: bool,
        result: Result,
        policy: PolicySet,
        requests: Sequence[ReviewRequest],
    ) -> list[Correction]:
        corrections = corrections_of(review)
        if row.kind == RequestKind.EXCEPTION and accept:
            review.settled = False  # labels that changed nothing before can open a value now
        if row.kind == RequestKind.LOCKED_CORRECTION:
            mine = [c for c in corrections if c.request_id == str(row.id)]
            if not accept:
                return [c for c in corrections if c not in mine]
            for c in mine:
                c.pending = False
        if row.kind == RequestKind.UNCERTAIN:
            review.settled = True
            found = result.copy.detections or []
            rules = self._rules(policy, requests)
            unsure = {n for n, d in enumerate(found) if rules.unsure(d)}
            if not accept:
                # What the uploader made of the uncertain ones does not hold; the strictest
                # action stays.
                return [
                    c for c in corrections if c.kind == "mark" or not unsure & set(ids_of(found, c))
                ]
        return corrections

    # --- Approve, reject, release -------------------------------------------------------------
    async def approve(self, user: CurrentUser, review_id: uuid.UUID, revision: int) -> None:
        """FR-PII-18"""
        async with self._locked(user, review_id) as o:
            if not o.caller.approves:
                raise Denied("the uploader approves")
            if o.review.state == ReviewState.ADMIN_DECISION:
                raise WrongState("an admin has to decide an open request first")
            self._same_revision(o.review, revision)
            if not o.caller.owner and not await self._alone(user, o.version):
                # BR-PII-04: who took over must not have labelled and accepted it as well.
                result, policy, requests = await self._result(o.repo, o.review, o.version)
                if any(
                    r.kind == RequestKind.UNCERTAIN
                    and r.state == RequestState.ACCEPTED
                    and r.decided_by == user.id
                    for r in requests
                ) and self._corrected_unsure(user, o.review, result, policy, requests):
                    raise Denied(
                        "somebody else has to approve what you labelled and accepted;"
                        " or take your label back"
                    )
            move(o.review, ReviewState.RELEASING, self._clock())
            o.review.approved_by = user.id
            o.review.attempts, o.review.error = 0, None
            self._log(o.repo, user.id, "approved", o.review, takeover=not o.caller.owner)
            await o.repo.commit()
        await self._jobs.send(RELEASE_JOB, o.review.id, o.review.revision)

    async def approve_many(self, user: CurrentUser, items: Sequence[BulkItem]) -> list[BulkResult]:
        """FR-PII-23: each one on its own; one that fails does not stop the others."""
        out = []
        for item in items:
            try:
                await self.approve(user, item.review_id, item.revision)
                out.append(BulkResult(review_id=item.review_id, result="approved"))
            except NotFoundError:
                out.append(BulkResult(review_id=item.review_id, result="not_found"))
            except Denied as exc:
                out.append(
                    BulkResult(review_id=item.review_id, result="forbidden", detail=str(exc))
                )
            except (WrongState, ConflictError) as exc:
                out.append(BulkResult(review_id=item.review_id, result="conflict", detail=str(exc)))
        return out

    async def reject(self, user: CurrentUser, review_id: uuid.UUID, reason: str | None) -> None:
        """FR-PII-20"""
        masked = await self._masked(reason)
        async with self._locked(user, review_id) as o:
            require_waiting(o.review)
            if not await self._versions.reject(o.review.version_id):
                raise ConflictError("the upload is still being finished; try again")
            move(o.review, ReviewState.REJECTED, self._clock())
            self._log(o.repo, user.id, "rejected", o.review, reason=masked)
            await o.repo.commit()
            v = o.version
        await self._delete_copy(v.tenant_id, v.document_id, v.version, v.version_id)

    async def release(self, review_id: uuid.UUID) -> str:
        """FR-PII-19, the worker job. Each step can be repeated, so a killed run loses nothing."""
        async with self._repos() as repo:
            review = await repo.review(review_id)
            if review is None or review.state != ReviewState.RELEASING:
                return "skipped"
            v = await self._version(review)
            # Rejected: a rejection died between the version and its review.
            if v is None or v.status == "rejected":
                await self._close(review_id)
                return "gone"
            try:
                result, _, _ = await self._result(repo, review, v)
                text = await asyncio.to_thread(released_text, result)
                there = await self._versions.release(v, text)
            except Exception as exc:
                wait = isinstance(exc, NotReleasable)
                attempts = await self._failed(review_id, ERR_RELEASE)
                log.warning(
                    "pii_release_failed",
                    extra={"review_id": str(review_id), "error": type(exc).__name__},
                )
                if attempts is not None and (wait or attempts <= MAX_ATTEMPTS):
                    raise RetryLater(backoff_s(min(attempts, MAX_ATTEMPTS), BACKOFF_S)) from None
                return "failed"  # the sweep goes on trying
        if not there:
            await self._close(review_id)
            return "gone"
        async with self._repos() as repo:
            review = await repo.review(review_id, lock=True)
            if review is not None and review.state == ReviewState.RELEASING:
                move(review, ReviewState.RELEASED, self._clock())
                review.error = None
                self._log(repo, review.approved_by, "released", review)
                await repo.commit()
        return "released"

    async def _close(self, review_id: uuid.UUID) -> None:
        """The document was deleted."""
        async with self._repos() as repo:
            review = await repo.review(review_id, lock=True)
            if review is None:
                return
            close_deleted(review, self._clock())
            await repo.commit()
        await self._delete_copy(
            review.tenant_id, review.document_id, review.version, review.version_id
        )

    async def _delete_copy(
        self, tenant_id: uuid.UUID, document_id: uuid.UUID, version: int, version_id: uuid.UUID
    ) -> bool:
        try:
            await self._versions.delete_copy(tenant_id, document_id, version)
        except Exception as exc:  # noqa: BLE001  # the sweep tries again
            log.warning(
                "review_copy_not_deleted",
                extra={"version_id": str(version_id), "error": type(exc).__name__},
            )
            return False
        async with self._repos() as repo:
            review = await repo.review_of(version_id)
            if review is not None:
                review.cleared = True
                for key in [k for k in self._copies if k[0] == review.id]:
                    self._copies.pop(key, None)
                for full in [k for k in self._results if k[0] == review.id]:
                    self._results.pop(full, None)
                await repo.commit()
        return True

    async def sweep(self) -> dict[str, int]:
        """Lost jobs, copies that were not deleted, and reviews of deleted documents."""
        now = self._clock()
        async with self._repos() as repo:
            evaluating = [
                (r.id, r.revision)
                for r in await repo.stale(
                    ReviewState.EVALUATING, now - STALE_EVALUATING, SWEEP_BATCH
                )
                if r.attempts < MAX_ATTEMPTS
            ]
            releasing = [
                (r.id, r.revision)
                for r in await repo.stale(ReviewState.RELEASING, now - STALE_RELEASING, SWEEP_BATCH)
            ]
            uncleared = [
                (r.tenant_id, r.document_id, r.version, r.version_id)
                for r in await repo.uncleared(SWEEP_BATCH)
            ]
            waiting = [
                (r.id, r.tenant_id, r.version_id)
                for r in await repo.reviews(None, sorted(OPEN_STATES))
            ]
            # BR-PII-07: a released copy goes with its document; one batch per run, in turn.
            released = await repo.released_after(self._swept, RELEASED_BATCH)
            self._swept = released[-1].id if len(released) == RELEASED_BATCH else None
            waiting += [(r.id, r.tenant_id, r.version_id) for r in released]
        for review_id, revision in evaluating:
            await self._jobs.send(EVALUATE_JOB, review_id, revision)
        for review_id, revision in releasing:
            await self._jobs.send(RELEASE_JOB, review_id, revision)
        cleared = 0
        for row in uncleared:
            cleared += await self._delete_copy(*row)
        closed = 0
        for tenant_id in {t for _, t, _ in waiting}:
            here = [(i, v) for i, t, v in waiting if t == tenant_id]
            live = await self._versions.many(tenant_id, [v for _, v in here])
            for review_id, version_id in here:
                if version_id not in live:
                    await self._close(review_id)
                    closed += 1
        opened = 0
        for v in await self._versions.waiting(now - STALE_RELEASING, SWEEP_BATCH):
            async with self._repos() as repo:
                known = await repo.review_of(v.version_id) is not None
            if not known:  # stopped between the version and its review
                before = await self._versions.same_file(v)
                if before is not None:  # a re-evaluation: its marks must not get lost
                    await self.start_again(before, v)
                else:
                    await self.resume(v)
                opened += 1
        return {
            "opened": opened,
            "evaluating": len(evaluating),
            "releasing": len(releasing),
            "cleared": cleared,
            "closed": closed,
        }


def _put[K, V](cache: OrderedDict[K, V], key: K, value: V) -> None:
    cache[key] = value
    cache.move_to_end(key)
    while len(cache) > _CACHED:
        cache.popitem(last=False)


def corrections_of(review: Review) -> list[Correction]:
    return [Correction.model_validate(c) for c in review.corrections]
