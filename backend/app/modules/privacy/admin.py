"""What organisation admins do: policies, categories, the overview, the audit log and existing
documents (FR-PII-04, FR-PII-05, FR-PII-21, FR-PII-25 to FR-PII-27)."""

import base64
import binascii
import uuid
from collections import Counter
from collections.abc import Collection, Sequence
from datetime import datetime
from typing import Any

from sqlalchemy.exc import IntegrityError

from app.modules.access.service import AccessService
from app.modules.auth.schemas import CurrentUser
from app.modules.ingestion.schemas import ActiveVersion
from app.modules.privacy import policy_store
from app.modules.privacy.models import AuditRow, Category, Policy, Review
from app.modules.privacy.policy import (
    InvalidPolicy,
    PolicySet,
    changed_types,
    check_rules,
    newly_locked,
)
from app.modules.privacy.repository import PrivacyRepository
from app.modules.privacy.reviews import OPEN_STATES, WAITING, move
from app.modules.privacy.schemas import (
    AuditEntry,
    AuditPage,
    CategoryOut,
    CategoryPatch,
    Level,
    OutdatedDocument,
    Overview,
    PolicyIn,
    PolicyOut,
    PolicyView,
    ReEvaluateResult,
    RequestKind,
    RequestState,
    ReviewState,
    TypeCount,
    general_category_id,
)
from app.modules.privacy.service import (
    EVALUATE_JOB,
    ConflictError,
    Denied,
    InvalidChange,
    Jobs,
    NotFoundError,
    Options,
    PrivacyService,
    RepoFactory,
    Versions,
)


class PrivacyAdmin:
    def __init__(
        self,
        repos: RepoFactory,
        versions: Versions,
        access: AccessService,
        jobs: Jobs,
        reviews: PrivacyService,
        options: Options,
    ) -> None:
        self._repos = repos
        self._versions = versions
        self._access = access
        self._jobs = jobs
        self._reviews = reviews
        self._o = options

    def _require(self, user: CurrentUser, *, platform: bool = False) -> None:
        if not self._access.can_manage_policies(user, platform=platform):
            raise Denied("organisation admins only")

    def _log(
        self,
        repo: PrivacyRepository,
        user: CurrentUser,
        kind: str,
        document_id: uuid.UUID | None = None,
        **refs: Any,
    ) -> None:
        repo.add(
            AuditRow(
                id=uuid.uuid4(),
                tenant_id=user.tenant_id,
                at=self._reviews.now(),
                user_id=user.id,
                kind=kind,
                document_id=document_id,
                refs=refs,
            )
        )

    # --- Categories ---------------------------------------------------------------------------
    async def categories(self, user: CurrentUser) -> list[CategoryOut]:
        async with self._repos() as repo:
            found = await policy_store.categories(repo, user.tenant_id)
        return [CategoryOut.model_validate(c) for c in found]

    async def add_category(self, user: CurrentUser, name: str) -> CategoryOut:
        self._require(user)
        async with self._repos() as repo:
            await policy_store.categories(repo, user.tenant_id)
            row = Category(
                id=uuid.uuid4(), tenant_id=user.tenant_id, name=name, enabled=True, general=False
            )
            repo.add(row)
            self._log(repo, user, "category_added", category_id=str(row.id))
            await self._save_name(repo)
            return CategoryOut.model_validate(row)

    @staticmethod
    async def _save_name(repo: PrivacyRepository) -> None:
        try:
            await repo.commit()
        except IntegrityError:
            await repo.rollback()
            raise ConflictError("a category with this name exists") from None

    async def change_category(
        self, user: CurrentUser, category_id: uuid.UUID, body: CategoryPatch
    ) -> CategoryOut:
        self._require(user)
        async with self._repos() as repo:
            row = await self._category(repo, user.tenant_id, category_id)
            if row.general:
                raise InvalidChange("General stays as it is")
            if body.name is not None:
                row.name = body.name
            if body.enabled is not None:
                row.enabled = body.enabled
            self._log(
                repo,
                user,
                "category_changed",
                category_id=str(row.id),
                renamed=body.name is not None,
                enabled=row.enabled,
            )
            await self._save_name(repo)
            return CategoryOut.model_validate(row)

    async def _category(
        self, repo: PrivacyRepository, tenant_id: uuid.UUID, category_id: uuid.UUID | None
    ) -> Category:
        for row in await policy_store.categories(repo, tenant_id):
            if row.id == category_id:
                return row
        raise NotFoundError(str(category_id))

    # --- Policies -----------------------------------------------------------------------------
    async def _checked(
        self,
        repo: PrivacyRepository,
        user: CurrentUser,
        level: Level,
        category_id: uuid.UUID | None,
    ) -> None:
        if level not in policy_store.LEVELS:
            raise NotFoundError(level.value)
        if (level == Level.CATEGORY) != (category_id is not None):
            raise InvalidChange("a category policy names its category, the others do not")
        if category_id is not None:
            await self._category(repo, user.tenant_id, category_id)

    async def policy(
        self,
        user: CurrentUser,
        level: Level,
        category_id: uuid.UUID | None = None,
        version: int | None = None,
    ) -> PolicyView:
        self._require(user)
        async with self._repos() as repo:
            await self._checked(repo, user, level, category_id)
            scope = policy_store.scope_of(level, user.tenant_id, category_id)
            row = None if version == 0 else await repo.policy(*scope, version=version)
            if version and row is None:
                raise NotFoundError(f"version {version}")
            platform = await repo.policy(
                *policy_store.scope_of(Level.PLATFORM, user.tenant_id, None)
            )
        _, locks = policy_store.rules_of(platform, Level.PLATFORM)
        return PolicyView(
            policy=policy_store.policy_out(row, level, category_id),
            entities=policy_store.entity_infos(locks),
            cloud_providers=list(self._o.cloud),
        )

    async def policy_versions(
        self, user: CurrentUser, level: Level, category_id: uuid.UUID | None = None
    ) -> list[PolicyOut]:
        self._require(user)
        async with self._repos() as repo:
            await self._checked(repo, user, level, category_id)
            rows = await repo.policies(*policy_store.scope_of(level, user.tenant_id, category_id))
        return [
            *(policy_store.policy_out(r, level, category_id) for r in rows),
            policy_store.policy_out(None, level, category_id),
        ]

    async def save_policy(
        self, user: CurrentUser, level: Level, category_id: uuid.UUID | None, body: PolicyIn
    ) -> PolicyOut:
        """FR-PII-04, FR-PII-21. The new version and the reviews it sends back to evaluation are
        one transaction, so no review can be approved under the old policy in between."""
        self._require(user, platform=level == Level.PLATFORM)
        again: list[tuple[uuid.UUID, int]] = []
        async with self._repos() as repo:
            await self._checked(repo, user, level, category_id)
            if category_id is not None and category_id == general_category_id(user.tenant_id):
                raise InvalidChange("General has no rules")
            scope = policy_store.scope_of(level, user.tenant_id, category_id)
            await repo.lock_policy(scope[0], level)
            current = await repo.policy(*scope)
            version = current.version if current else 0
            if version != body.base_version:
                raise ConflictError(f"version {version} was saved meanwhile")
            platform = await repo.policy(
                *policy_store.scope_of(Level.PLATFORM, user.tenant_id, None)
            )
            _, locks = policy_store.rules_of(platform, Level.PLATFORM)
            if level == Level.PLATFORM:
                locks = locks if body.locks is None else body.locks
            elif body.locks is not None:
                raise InvalidChange("only the platform locks types")
            try:
                check_rules(body.rules, locks, platform=level == Level.PLATFORM)
            except InvalidPolicy as exc:
                raise InvalidChange(str(exc)) from None
            row = Policy(
                id=uuid.uuid4(),
                tenant_id=scope[0],
                level=level.value,
                category_id=scope[2],
                version=version + 1,
                rules=[r.model_dump(mode="json") for r in body.rules],
                locks={e: a.value for e, a in locks.items()} if level == Level.PLATFORM else {},
                created_by=user.id,
                created_at=self._reviews.now(),
            )
            repo.add(row)
            self._log(
                repo,
                user,
                "policy_saved",
                level=level.value,
                category_id=str(category_id) if category_id else None,
                version=row.version,
            )
            compare = _Compare(repo)
            for known in sorted(
                await repo.reviews(scope[0], sorted(OPEN_STATES)), key=lambda r: r.id
            ):
                if category_id is not None and known.category_id != category_id:
                    continue
                review = await repo.review(known.id, lock=True)
                # One that is being evaluated looks at the versions again before it finishes.
                if (
                    review is not None
                    and ReviewState(review.state) in WAITING
                    and (
                        await compare.changed(review, review.category_id)
                        or await compare.newly_locked(review, review.category_id)
                    )
                ):
                    move(review, ReviewState.EVALUATING, self._reviews.now())
                    review.revision += 1
                    review.attempts, review.error = 0, None
                    again.append((review.id, review.revision))
            await repo.commit()
            out = policy_store.policy_out(row, level, category_id)
        for review_id, revision in again:
            await self._jobs.send(EVALUATE_JOB, review_id, revision)
        return out

    # --- Existing documents -------------------------------------------------------------------
    async def _outdated(self, tenant_id: uuid.UUID) -> list[OutdatedDocument]:
        """FR-PII-26"""
        active = await self._versions.active(tenant_id)
        out = []
        async with self._repos() as repo:
            reviews = {
                r.version_id: r for r in await repo.reviews(tenant_id, [ReviewState.RELEASED])
            }
            compare = _Compare(repo)
            # Those where a person opened something, which a lock saved since would not allow.
            opened = {
                r.review_id
                for r in await repo.requests([r.id for r in reviews.values()])
                if r.kind == RequestKind.EXCEPTION and r.state == RequestState.ACCEPTED
            }
            opened |= {
                r.id for r in reviews.values() if any(c["kind"] != "mark" for c in r.corrections)
            }
            for v in active:
                review = reviews.get(v.version_id)
                category_id = v.category_id or general_category_id(tenant_id)
                changed: set[str] = set()
                if review is not None and v.reviewed:
                    changed = await compare.changed(review, category_id)
                    if review.id in opened:
                        changed = changed | await compare.newly_locked(review, category_id)
                    if not changed:
                        continue
                out.append(
                    OutdatedDocument(
                        document_id=v.document_id,
                        title=v.title,
                        category_id=category_id,
                        department_ids=v.department_ids,
                        reason="policy_changed" if changed else "never_reviewed",
                        changed_types=sorted(changed),
                    )
                )
        return out

    async def outdated(self, user: CurrentUser) -> list[OutdatedDocument]:
        self._require(user)
        return await self._outdated(user.tenant_id)

    async def re_evaluate(
        self, user: CurrentUser, document_ids: Sequence[uuid.UUID]
    ) -> list[ReEvaluateResult]:
        """FR-PII-27"""
        if not self._o.enabled:
            raise ConflictError("PII_REVIEW_ENABLED is off")
        active: dict[uuid.UUID, ActiveVersion] = {
            v.document_id: v for v in await self._versions.active(user.tenant_id)
        }
        out = []
        for document_id in dict.fromkeys(document_ids):
            v = active.get(document_id)
            if v is None or not await self._access.can_manage_document(user, v.department_ids):
                out.append(ReEvaluateResult(document_id=document_id, result="not_found"))
                continue
            made = await self._versions.new_version(user.tenant_id, document_id, user.id)
            if made is None:
                out.append(ReEvaluateResult(document_id=document_id, result="already_waiting"))
                continue
            await self._reviews.start_again(*made)
            async with self._repos() as repo:
                self._log(
                    repo, user, "re_evaluated", document_id, version_id=str(made[1].version_id)
                )
                await repo.commit()
            out.append(ReEvaluateResult(document_id=document_id, result="started"))
        return out

    # --- Overview and audit log (FR-PII-25) ---------------------------------------------------
    async def overview(self, user: CurrentUser) -> Overview:
        self._require(user)
        async with self._repos() as repo:
            newest: dict[uuid.UUID, Review] = {}
            every = await repo.reviews(
                user.tenant_id, [s for s in ReviewState if s != ReviewState.REJECTED]
            )
            for r in every:
                # A re-evaluated document is counted once, with its newest review.
                if r.document_id not in newest or newest[r.document_id].version < r.version:
                    newest[r.document_id] = r
            versions = await self._versions.many(
                user.tenant_id, [r.version_id for r in newest.values()]
            )
            live = {r.id: r for r in newest.values() if r.version_id in versions}
            counts = await repo.counts(list(live))
        types: Counter[str] = Counter()
        wrong: Counter[str] = Counter()
        categories: Counter[str] = Counter()
        departments: Counter[str] = Counter()
        marks = 0
        for c in counts:
            review = live[c.review_id]
            types[c.entity] += c.count
            if c.wrong:
                wrong[c.entity] += c.count
                continue
            marks += c.count if c.marked else 0
            categories[str(review.category_id)] += c.count
            for d in versions[review.version_id].department_ids:
                departments[str(d)] += c.count
        total = sum(types.values())
        waiting = [r for r in live.values() if ReviewState(r.state) in WAITING]
        return Overview(
            by_type=[
                TypeCount(entity=e, count=n - wrong[e], wrong=wrong[e])
                for e, n in sorted(types.items())
            ],
            by_category=dict(categories),
            by_department=dict(departments),
            detections=total - sum(wrong.values()),
            wrong_share=round(sum(wrong.values()) / total, 4) if total else 0.0,
            missed_marks=marks,
            waiting=len(waiting),
            overdue=sum(self._reviews.overdue(r) for r in waiting),
            outdated=len(await self._outdated(user.tenant_id)),
        )

    async def audit(
        self,
        user: CurrentUser,
        cursor: str | None,
        limit: int,
        kinds: Collection[str] | None = None,
        document_id: uuid.UUID | None = None,
        user_id: uuid.UUID | None = None,
    ) -> AuditPage:
        self._require(user)
        after = _parse_cursor(cursor) if cursor else None
        async with self._repos() as repo:
            rows = await repo.audit(user.tenant_id, after, limit + 1, kinds, document_id, user_id)
        page = rows[:limit]
        return AuditPage(
            entries=[AuditEntry.model_validate(r) for r in page],
            next_cursor=_cursor(page[-1]) if len(rows) > limit else None,
        )


class _Compare:
    """Which types of a review its policies would treat differently now. Many documents share
    the same versions, so each set of versions is read once."""

    def __init__(self, repo: PrivacyRepository) -> None:
        self._repo = repo
        self._sets: dict[tuple[Any, ...], PolicySet] = {}

    async def _set(
        self, tenant_id: uuid.UUID, category_id: uuid.UUID, pins: dict[str, int] | None
    ) -> PolicySet:
        key = (tenant_id, category_id, tuple(sorted(pins.items())) if pins is not None else None)
        if key not in self._sets:
            self._sets[key], _ = await policy_store.load(self._repo, tenant_id, category_id, pins)
        return self._sets[key]

    async def changed(self, review: Review, category_id: uuid.UUID) -> set[str]:
        old = await self._set(review.tenant_id, review.category_id, review.policies)
        new = await self._set(review.tenant_id, category_id, None)
        return changed_types(old, new) & set(review.entities)

    async def newly_locked(self, review: Review, category_id: uuid.UUID) -> set[str]:
        old = await self._set(review.tenant_id, review.category_id, review.policies)
        new = await self._set(review.tenant_id, category_id, None)
        return newly_locked(old, new) & set(review.entities)


def _cursor(row: AuditRow) -> str:
    return base64.urlsafe_b64encode(f"{row.at.isoformat()}|{row.id}".encode()).decode()


def _parse_cursor(cursor: str) -> tuple[datetime, uuid.UUID]:
    try:
        at, _, row_id = base64.urlsafe_b64decode(cursor.encode()).decode().partition("|")
        return datetime.fromisoformat(at), uuid.UUID(row_id)
    except (ValueError, binascii.Error):
        raise InvalidChange("bad cursor") from None
