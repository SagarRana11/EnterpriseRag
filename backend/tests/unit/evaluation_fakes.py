"""In-memory fakes for the evaluation module's repository (MD-4: test adapter of its port)."""

import uuid
from datetime import UTC, datetime

from app.modules.evaluation.models import (
    Draft,
    EvalResult,
    EvalRun,
    Feedback,
    GoldenItem,
    GoldenSet,
    OnlineScore,
)


class FakeEvalRepo:
    def __init__(self) -> None:
        self.golden: list[GoldenSet] = []
        self.golden_items: dict[uuid.UUID, list[GoldenItem]] = {}
        self.runs_by_id: dict[uuid.UUID, EvalRun] = {}
        self.run_results: dict[uuid.UUID, list[EvalResult]] = {}
        self.commits = 0
        self.feedbacks: list[Feedback] = []
        self.draft_rows: list[Draft] = []
        self.online: dict[uuid.UUID, OnlineScore] = {}
        self.marks: dict[str, datetime] = {}

    async def latest_version(self, tenant_id: uuid.UUID, name: str) -> int | None:
        vs = [s.version for s in self.golden if s.tenant_id == tenant_id and s.name == name]
        return max(vs) if vs else None

    async def find_set(
        self, tenant_id: uuid.UUID, name: str, version: int | None
    ) -> GoldenSet | None:
        found = [s for s in self.golden if s.tenant_id == tenant_id and s.name == name]
        if version:
            found = [s for s in found if s.version == version]
        return max(found, key=lambda s: s.version) if found else None

    async def get_set(self, tenant_id: uuid.UUID, set_id: uuid.UUID) -> GoldenSet | None:
        return next((s for s in self.golden if s.tenant_id == tenant_id and s.id == set_id), None)

    async def add_set(self, golden: GoldenSet, items: list[GoldenItem]) -> None:
        golden.id = golden.id or uuid.uuid4()
        golden.created_at = golden.created_at or datetime.now(UTC)
        for item in items:
            item.id = item.id or uuid.uuid4()
            item.set_id = golden.id
        self.golden.append(golden)
        self.golden_items[golden.id] = items

    async def sets(self, tenant_id: uuid.UUID) -> list[tuple[GoldenSet, int]]:
        return [
            (s, len(self.golden_items[s.id]))
            for s in sorted(self.golden, key=lambda s: (s.name, s.version))
            if s.tenant_id == tenant_id
        ]

    async def items(self, set_id: uuid.UUID) -> list[GoldenItem]:
        return list(self.golden_items.get(set_id, []))

    async def add_run(self, run: EvalRun) -> None:
        run.id = run.id or uuid.uuid4()
        run.created_at = run.created_at or datetime.now(UTC)
        self.runs_by_id[run.id] = run
        self.run_results.setdefault(run.id, [])

    async def get_run(self, tenant_id: uuid.UUID, run_id: uuid.UUID) -> EvalRun | None:
        run = self.runs_by_id.get(run_id)
        return run if run is not None and run.tenant_id == tenant_id else None

    async def runs(self, tenant_id: uuid.UUID, limit: int) -> list[tuple[EvalRun, GoldenSet]]:
        sets = {s.id: s for s in self.golden}
        rows = [r for r in self.runs_by_id.values() if r.tenant_id == tenant_id]
        rows.sort(key=lambda r: r.created_at, reverse=True)
        return [(r, sets[r.golden_set_id]) for r in rows[:limit]]

    async def unfinished_runs(self, before: datetime) -> list[EvalRun]:
        return [
            r
            for r in self.runs_by_id.values()
            if r.status in ("pending", "running") and r.created_at < before
        ]

    async def results(self, run_id: uuid.UUID) -> list[EvalResult]:
        return list(self.run_results.get(run_id, []))

    async def add_result(self, result: EvalResult) -> None:
        rows = self.run_results.setdefault(result.run_id, [])
        if any(r.item_id == result.item_id for r in rows):  # the unique constraint
            raise ValueError("duplicate result")
        result.id = result.id or uuid.uuid4()
        rows.append(result)

    async def forget_messages(self, message_ids: list[uuid.UUID]) -> int:
        raise NotImplementedError  # retention is tested on real Postgres (spec 020)

    async def commit(self) -> None:
        self.commits += 1

    async def feedback(self, user_id: uuid.UUID, message_id: uuid.UUID) -> Feedback | None:
        return next(
            (f for f in self.feedbacks if f.user_id == user_id and f.message_id == message_id), None
        )

    async def message_feedback(self, message_id: uuid.UUID) -> list[Feedback]:
        return [f for f in self.feedbacks if f.message_id == message_id]

    async def recent_feedback(
        self, tenant_id: uuid.UUID, rating: int, limit: int
    ) -> list[Feedback]:
        rows = [f for f in self.feedbacks if f.tenant_id == tenant_id and f.rating == rating]
        return rows[::-1][:limit]

    async def promoted(self, tenant_id: uuid.UUID, message_ids: list[uuid.UUID]) -> set[str]:
        refs = {str(m) for m in message_ids}
        return {
            d.source_ref
            for d in self.draft_rows
            if d.tenant_id == tenant_id and d.source == "feedback" and d.source_ref in refs
        }

    async def add(self, row: Feedback | Draft | OnlineScore) -> None:
        now = datetime.now(UTC)
        if isinstance(row, Feedback):
            row.id, row.updated_at = row.id or uuid.uuid4(), row.updated_at or now
            self.feedbacks.append(row)
        elif isinstance(row, Draft):
            row.id, row.created_at = row.id or uuid.uuid4(), row.created_at or now
            self.draft_rows.append(row)
        else:
            if row.message_id in self.online:
                raise ValueError("duplicate online score")
            row.created_at = row.created_at or now
            self.online[row.message_id] = row

    async def drafts(
        self, tenant_id: uuid.UUID, status: str | None, department_ids: list[uuid.UUID] | None
    ) -> list[Draft]:
        return [
            d
            for d in self.draft_rows
            if d.tenant_id == tenant_id
            and (status is None or d.status == status)
            and (department_ids is None or d.department_id in department_ids)
        ]

    async def get_draft(self, tenant_id: uuid.UUID, draft_id: uuid.UUID) -> Draft | None:
        return next(
            (d for d in self.draft_rows if d.tenant_id == tenant_id and d.id == draft_id), None
        )

    async def online_scored(self, message_ids: list[uuid.UUID]) -> set[uuid.UUID]:
        return {m for m in message_ids if m in self.online}

    async def online_means(self, since: datetime) -> dict[str, float | None]:
        rows = [r for r in self.online.values() if r.created_at >= since]

        def avg(vals: list[float | None]) -> float | None:
            got = [v for v in vals if v is not None]
            return sum(got) / len(got) if got else None

        return {
            "faithfulness": avg([r.faithfulness for r in rows]),
            "citation_validity": avg([r.citation_validity for r in rows]),
        }

    async def get_mark(self, name: str) -> datetime | None:
        return self.marks.get(name)

    async def set_mark(self, name: str, mark: datetime) -> None:
        self.marks[name] = mark
