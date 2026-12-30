"""In-memory world of the privacy module: repository, versions, people and jobs (spec 023)."""

import asyncio
import uuid
from collections.abc import AsyncIterator, Collection, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy.exc import IntegrityError

from app.core.guardrails.pii import PresidioTextRedactor
from app.modules.access.models import Membership
from app.modules.auth.schemas import CurrentUser
from app.modules.ingestion.schemas import (
    ActiveVersion,
    ParsedDocument,
    ParsedElement,
    ReleasedText,
    ReviewVersion,
)
from app.modules.ingestion.service import NotReleasable
from app.modules.privacy.admin import PrivacyAdmin
from app.modules.privacy.models import (
    AuditRow,
    Category,
    Policy,
    Review,
    ReviewCount,
    ReviewRequest,
)
from app.modules.privacy.repository import PrivacyRepository, Row
from app.modules.privacy.schemas import Level, ReviewState
from app.modules.privacy.service import Options, PrivacyService
from tests.unit.access_fakes import TENANT, AccessWorld, user
from tests.unit.name_fakes import ListedNames

NAMES = ("Asha Rao", "Ravi Kumar", "Meena Iyer")
HR = uuid.UUID(int=0xD1)
PAY = uuid.UUID(int=0xD2)


def _clone(row: Any) -> Any:
    return type(row)(**{c.key: getattr(row, c.key) for c in row.__mapper__.column_attrs})


class Tables:
    def __init__(self) -> None:
        self.rows: dict[tuple[str, uuid.UUID], Any] = {}


class FakePrivacyRepo:
    """Works on copies; `commit` writes them back, so an uncommitted change is lost as in SQL."""

    def __init__(self, tables: Tables) -> None:
        self._t = tables
        self._mine: dict[tuple[str, uuid.UUID], Any] = {}
        self._gone: set[tuple[str, uuid.UUID]] = set()

    def _all(self, kind: type) -> list[Any]:
        for key, row in self._t.rows.items():
            if key[0] == kind.__name__ and key not in self._mine and key not in self._gone:
                self._mine[key] = _clone(row)
        return [r for (name, _), r in self._mine.items() if name == kind.__name__]

    def add(self, *rows: Row) -> None:
        for row in rows:
            row.id = row.id or uuid.uuid4()
            for name in ("created_at", "updated_at", "at", "requested_at"):
                if hasattr(row, name) and getattr(row, name) is None:
                    setattr(row, name, datetime.now(UTC))
            self._mine[type(row).__name__, row.id] = row

    async def commit(self) -> None:
        for r in self._all(Category):
            for o in self._all(Category):
                same = r.tenant_id == o.tenant_id and r.name.lower() == o.name.lower()
                if r is not o and same:
                    raise IntegrityError("name", {}, Exception())
        for key, row in self._mine.items():
            self._t.rows[key] = _clone(row)
        for key in self._gone:
            self._t.rows.pop(key, None)
        self._gone = set()

    async def rollback(self) -> None:
        self._mine, self._gone = {}, set()

    async def seed_categories(self, rows: Sequence[dict[str, Any]]) -> None:
        for r in rows:
            self.add(Category(**r))

    async def categories(self, tenant_id: uuid.UUID) -> list[Category]:
        rows = [c for c in self._all(Category) if c.tenant_id == tenant_id]
        return sorted(rows, key=lambda c: c.name)

    async def lock_policy(self, tenant_id: uuid.UUID | None, level: Level) -> None: ...

    async def share_policies(self, tenant_id: uuid.UUID) -> None: ...

    async def policies(
        self, tenant_id: uuid.UUID | None, level: Level, category_id: uuid.UUID | None
    ) -> list[Policy]:
        rows = [
            p
            for p in self._all(Policy)
            if (p.tenant_id, p.level, p.category_id) == (tenant_id, level.value, category_id)
        ]
        return sorted(rows, key=lambda p: -p.version)

    async def policy(
        self,
        tenant_id: uuid.UUID | None,
        level: Level,
        category_id: uuid.UUID | None,
        version: int | None = None,
    ) -> Policy | None:
        rows = await self.policies(tenant_id, level, category_id)
        return next((p for p in rows if version is None or p.version == version), None)

    async def review(
        self, review_id: uuid.UUID, tenant_id: uuid.UUID | None = None, lock: bool = False
    ) -> Review | None:
        for r in self._all(Review):
            if r.id == review_id and tenant_id in (None, r.tenant_id):
                return r  # type: ignore[no-any-return]
        return None

    async def review_of(self, version_id: uuid.UUID) -> Review | None:
        return next((r for r in self._all(Review) if r.version_id == version_id), None)

    async def reviews(
        self,
        tenant_id: uuid.UUID | None,
        states: Collection[ReviewState] | None = None,
        version_ids: Collection[uuid.UUID] | None = None,
        document_ids: Collection[uuid.UUID] | None = None,
    ) -> list[Review]:
        return [
            r
            for r in self._all(Review)
            if tenant_id in (None, r.tenant_id)
            and (states is None or r.state in [s.value for s in states])
            and (version_ids is None or r.version_id in version_ids)
            and (document_ids is None or r.document_id in document_ids)
        ]

    async def requests(self, review_ids: Collection[uuid.UUID]) -> list[ReviewRequest]:
        return [r for r in self._all(ReviewRequest) if r.review_id in review_ids]

    async def request(self, request_id: uuid.UUID, review_id: uuid.UUID) -> ReviewRequest | None:
        rows = await self.requests([review_id])
        return next((r for r in rows if r.id == request_id), None)

    async def replace_counts(self, review_id: uuid.UUID, rows: Sequence[ReviewCount]) -> None:
        for c in self._all(ReviewCount):
            if c.review_id == review_id:
                self._gone.add(("ReviewCount", c.id))
                del self._mine["ReviewCount", c.id]
        self.add(*rows)

    async def counts(self, review_ids: Collection[uuid.UUID]) -> list[ReviewCount]:
        return [c for c in self._all(ReviewCount) if c.review_id in review_ids]

    async def viewed_since(self, review_id: uuid.UUID, user_id: uuid.UUID, since: datetime) -> bool:
        return any(
            (a.review_id, a.user_id, a.kind) == (review_id, user_id, "viewed") and a.at >= since
            for a in self._all(AuditRow)
        )

    async def viewed(self, review_ids: Collection[uuid.UUID], user_id: uuid.UUID) -> set[uuid.UUID]:
        return {
            a.review_id
            for a in self._all(AuditRow)
            if a.kind == "viewed" and a.user_id == user_id and a.review_id in review_ids
        }

    async def audit(
        self,
        tenant_id: uuid.UUID,
        after: tuple[datetime, uuid.UUID] | None,
        limit: int,
        kinds: Collection[str] | None,
        document_id: uuid.UUID | None,
        user_id: uuid.UUID | None,
    ) -> list[AuditRow]:
        rows = [
            a
            for a in self._all(AuditRow)
            if a.tenant_id == tenant_id
            and (not kinds or a.kind in kinds)
            and document_id in (None, a.document_id)
            and user_id in (None, a.user_id)
            and (after is None or (a.at, a.id) < after)
        ]
        return sorted(rows, key=lambda a: (a.at, a.id), reverse=True)[:limit]

    async def stale(self, state: ReviewState, updated_before: datetime, limit: int) -> list[Review]:
        return [r for r in self._all(Review) if r.state == state and r.updated_at < updated_before]

    async def uncleared(self, limit: int) -> list[Review]:
        return [r for r in self._all(Review) if r.state == "rejected" and not r.cleared]

    async def released_after(self, after: uuid.UUID | None, limit: int) -> list[Review]:
        rows = [r for r in self._all(Review) if r.state == "released" and not r.cleared]
        rows.sort(key=lambda r: r.id)
        return [r for r in rows if after is None or r.id > after][:limit]


class FakeVersions:
    """Ingestion's side: versions, their files, and what was released."""

    def __init__(self) -> None:
        self.versions: dict[uuid.UUID, ReviewVersion] = {}
        self.parsed: dict[uuid.UUID, ParsedDocument] = {}
        self.copies: dict[tuple[uuid.UUID, int], bytes] = {}
        self.released: dict[uuid.UUID, ReleasedText] = {}
        self.active_ids: dict[uuid.UUID, uuid.UUID] = {}
        self.unreviewed: set[uuid.UUID] = set()
        self.gave_up: set[uuid.UUID] = set()
        self.parses = 0
        self.switches: dict[str, int] = {}  # method -> how many calls still fail

    def _maybe_fail(self, name: str) -> None:
        if self.switches.get(name, 0) > 0:
            self.switches[name] -= 1
            raise OSError(name)

    def _set(self, version_id: uuid.UUID, **kw: Any) -> None:
        self.versions[version_id] = self.versions[version_id].model_copy(update=kw)

    async def many(
        self, tenant_id: uuid.UUID, version_ids: Sequence[uuid.UUID]
    ) -> dict[uuid.UUID, ReviewVersion]:
        return {
            i: v
            for i in version_ids
            if (v := self.versions.get(i)) is not None and v.tenant_id == tenant_id
        }

    async def active(self, tenant_id: uuid.UUID) -> list[ActiveVersion]:
        return [
            ActiveVersion(**self.versions[i].model_dump(), reviewed=i not in self.unreviewed)
            for i in self.active_ids.values()
            if i in self.versions
        ]

    async def save_copy(self, v: ReviewVersion, data: bytes) -> None:
        self._maybe_fail("save_copy")
        self.copies[v.document_id, v.version] = data

    async def load_copy(self, v: ReviewVersion) -> bytes | None:
        self._maybe_fail("load_copy")
        return self.copies.get((v.document_id, v.version))

    async def delete_copy(self, tenant_id: uuid.UUID, document_id: uuid.UUID, version: int) -> None:
        self._maybe_fail("delete_copy")
        self.copies.pop((document_id, version), None)

    async def waiting(self, updated_before: datetime, limit: int) -> list[ReviewVersion]:
        return [v for v in self.versions.values() if v.status == "awaiting_review"]

    async def same_file(self, v: ReviewVersion) -> ReviewVersion | None:
        earlier = [
            x
            for x in self.versions.values()
            if x.document_id == v.document_id and x.version < v.version and x.status == "ready"
        ]
        return max(earlier, key=lambda x: x.version, default=None)

    async def parse(self, v: ReviewVersion) -> ParsedDocument:
        self.parses += 1
        self._maybe_fail("parse")
        return self.parsed[v.document_id]

    async def alias_code(self, tenant_id: uuid.UUID, document_id: uuid.UUID) -> str:
        return "A7F3"

    async def set_category(
        self, tenant_id: uuid.UUID, document_id: uuid.UUID, category_id: uuid.UUID
    ) -> None:
        for v in list(self.versions.values()):
            if v.document_id == document_id:
                self._set(v.version_id, category_id=category_id)

    async def release(self, v: ReviewVersion, text: ReleasedText) -> bool:
        self._maybe_fail("release")
        now = self.versions.get(v.version_id)
        if now is None:
            return False
        if now.status not in ("awaiting_review", "ready"):
            raise NotReleasable(now.status)
        if now.status == "awaiting_review":
            self.released[v.version_id] = text
            self.active_ids[v.document_id] = v.version_id
            self._set(v.version_id, status="ready", title=text.title, filename=text.filename)
        self._maybe_fail("after_release")
        return True

    async def reject(self, version_id: uuid.UUID) -> bool:
        if self.versions[version_id].status == "processing":
            return False
        self._set(version_id, status="rejected")
        return True

    async def fail(self, version_id: uuid.UUID) -> None:
        self._set(version_id, status="failed")
        self.gave_up.add(version_id)

    async def reopen(self, version_id: uuid.UUID) -> bool:
        if version_id in self.gave_up and self.versions[version_id].status == "failed":
            self._set(version_id, status="awaiting_review")
        return self.versions[version_id].status == "awaiting_review"

    async def new_version(
        self, tenant_id: uuid.UUID, document_id: uuid.UUID, user_id: uuid.UUID
    ) -> tuple[ReviewVersion, ReviewVersion] | None:
        source = self.versions[self.active_ids[document_id]]
        latest = max(
            (v for v in self.versions.values() if v.document_id == document_id),
            key=lambda v: v.version,
        )
        if latest.status not in ("ready", "failed", "rejected"):
            return None
        new = source.model_copy(
            update={
                "version_id": uuid.uuid4(),
                "version": latest.version + 1,
                "status": "awaiting_review",
                "uploaded_by": user_id,
            }
        )
        self.versions[new.version_id] = new
        return source, new


@dataclass
class FakeJobs:
    sent: list[tuple[str, uuid.UUID, int]] = field(default_factory=list)

    async def send(self, job: str, review_id: uuid.UUID, revision: int) -> None:
        self.sent.append((job, review_id, revision))


class FakePeople:
    def __init__(self, *users: CurrentUser) -> None:
        self.users = list(users)
        self.closed: list[CurrentUser] = []

    async def active_users(self, tenant_id: uuid.UUID) -> list[CurrentUser]:
        return [u for u in self.users if u.tenant_id == tenant_id]

    async def emails(
        self, tenant_id: uuid.UUID, user_ids: Collection[uuid.UUID]
    ) -> dict[uuid.UUID, str]:
        everyone = [*self.users, *self.closed]
        return {u.id: u.email for u in everyone if u.tenant_id == tenant_id and u.id in user_ids}


def text(*parts: str, page: int = 1) -> ParsedDocument:
    return ParsedDocument(
        page_count=1,
        elements=[ParsedElement(kind="text", text=p, page=page, section=[]) for p in parts],
    )


class World:
    """HR and Payments; an uploader and an admin in HR, an organisation admin, an outsider."""

    def __init__(self, llm: Any = None, **options: Any) -> None:
        self.access = AccessWorld(TENANT)
        self.access.dept("HR", dept_id=HR)
        self.access.dept("Payments", dept_id=PAY)
        self.uploader, self.hr_admin, self.viewer = user(), user(), user()
        self.pay_admin = user()
        self.org_admin = user("admin")
        self.outsider = user()
        self.join(self.uploader, HR, "contributor")
        self.join(self.hr_admin, HR, "dept_admin")
        self.join(self.viewer, HR, "viewer")
        self.join(self.pay_admin, PAY, "dept_admin")
        self.people = FakePeople(
            self.uploader,
            self.hr_admin,
            self.viewer,
            self.pay_admin,
            self.org_admin,
            self.outsider,
        )
        self.tables = Tables()
        self.versions = FakeVersions()
        self.jobs = FakeJobs()
        self.now = datetime(2026, 12, 30, 9, tzinfo=UTC)
        o = Options(**{"enabled": True, **options})
        self.service = PrivacyService(
            repos=self.repos,
            versions=self.versions,
            detector=PresidioTextRedactor(ListedNames(*NAMES)),
            access=self.access.service,
            people=self.people,
            jobs=self.jobs,
            options=o,
            llm=llm,
            clock=lambda: self.now,
        )
        self.admin = PrivacyAdmin(
            repos=self.repos,
            versions=self.versions,
            access=self.access.service,
            jobs=self.jobs,
            reviews=self.service,
            options=o,
        )

    def join(self, who: CurrentUser, dept: uuid.UUID, role: str) -> None:
        row = Membership(
            id=uuid.uuid4(), tenant_id=TENANT, user_id=who.id, department_id=dept, role=role
        )
        self.access.repo.members_by_id[row.id] = row

    @asynccontextmanager
    async def repos(self) -> AsyncIterator[PrivacyRepository]:
        yield FakePrivacyRepo(self.tables)

    def later(self, **kw: float) -> None:
        self.now += timedelta(**kw)

    async def upload(
        self,
        parsed: ParsedDocument,
        title: str = "Doc",
        departments: Sequence[uuid.UUID] = (HR,),
        category_id: uuid.UUID | None = None,
        by: CurrentUser | None = None,
        filename: str = "doc.pdf",
    ) -> uuid.UUID:
        """As the ingest job does it; returns the review id."""
        v = ReviewVersion(
            tenant_id=TENANT,
            document_id=uuid.uuid4(),
            version_id=uuid.uuid4(),
            version=1,
            title=title,
            filename=filename,
            department_ids=list(departments),
            classification="internal",
            category_id=category_id,
            uploaded_by=(by or self.uploader).id,
            status="processing",
        )
        self.versions.versions[v.version_id] = v
        self.versions.parsed[v.document_id] = parsed
        await self.service.open(v, parsed)
        self.versions._set(v.version_id, status="awaiting_review")
        return self.review_of(v.version_id).id

    def review_of(self, version_id: uuid.UUID) -> Review:
        found: Review = next(r for r in self.all(Review) if r.version_id == version_id)
        return found

    def review(self, review_id: uuid.UUID) -> Review:
        row: Review = self.tables.rows["Review", review_id]
        return row

    def all(self, kind: type) -> list[Any]:
        return [r for (name, _), r in self.tables.rows.items() if name == kind.__name__]

    def open_requests(self, review_id: uuid.UUID, kind: str | None = None) -> list[ReviewRequest]:
        return [
            r
            for r in self.all(ReviewRequest)
            if r.review_id == review_id and r.state == "open" and kind in (None, r.kind)
        ]

    async def approve(self, review_id: uuid.UUID, by: CurrentUser | None = None) -> str:
        """Approve and release; returns the released text."""
        await self.service.approve(by or self.uploader, review_id, self.review(review_id).revision)
        assert await self.service.release(review_id) == "released"
        return self.released(review_id).parsed.text

    def released(self, review_id: uuid.UUID) -> ReleasedText:
        return self.versions.released[self.review(review_id).version_id]

    def stored(self) -> str:
        """Everything the privacy tables hold, for leak checks."""
        return repr(
            [
                {c.key: getattr(r, c.key) for c in r.__mapper__.column_attrs}
                for r in self.tables.rows.values()
            ]
        )


def run_together(*calls: Any) -> list[Any]:
    async def go() -> list[Any]:
        return await asyncio.gather(*calls, return_exceptions=True)

    return asyncio.run(go())
