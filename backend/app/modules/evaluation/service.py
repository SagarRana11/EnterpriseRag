"""Public service interface of the evaluation module (spec 017)."""

import json
import logging
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from app.modules.access.schemas import DepartmentRole, Scope
from app.modules.access.service import AccessService
from app.modules.auth.schemas import CurrentUser
from app.modules.conversation.service import ConversationService
from app.modules.evaluation import report
from app.modules.evaluation.models import Draft, EvalRun, Feedback, GoldenItem, GoldenSet
from app.modules.evaluation.repository import EvaluationRepository
from app.modules.evaluation.schemas import (
    UNANSWERABLE,
    DraftDecision,
    DraftEdit,
    DraftOut,
    DraftStatus,
    FeedbackDetail,
    FeedbackOut,
    FeedbackQueueItem,
    GoldenEvidence,
    GoldenItemIn,
    GoldenSetOut,
    MetricValue,
    ResultOut,
    RunListItem,
    RunOut,
    RunStatus,
)

log = logging.getLogger(__name__)

DEFAULT_GOLDEN = Path(__file__).parent / "seeds" / "fintech-risk-golden.jsonl"
DEFAULT_GOLDEN_NAME = "fintech-risk-golden"


class GoldenImportError(ValueError):
    """FR-EVL-01 edge case: the whole import is rejected, naming the first bad line."""

    def __init__(self, line: int, message: str) -> None:
        super().__init__(f"line {line}: {message}")
        self.line = line


class GoldenSetNotFound(LookupError):
    pass


def item_problem(item: GoldenItemIn) -> str | None:
    """An unanswerable item has no answer and no evidence; every other item has both."""
    if item.type == UNANSWERABLE and (item.answer or item.evidence):
        return "unanswerable item must have no answer and no evidence"
    if item.type != UNANSWERABLE and (not item.answer or not item.evidence):
        return "answerable item needs an answer and evidence"
    return None


def parse_golden_jsonl(text: str) -> list[GoldenItemIn]:
    """Lines `{id, type, question, answer, evidence[]}`; blank lines skipped. An unanswerable
    item has no answer and no evidence; every other item has both (FR-EVL-07, FR-EVL-08)."""
    items: list[GoldenItemIn] = []
    seen: set[str] = set()
    for n, raw in enumerate(text.splitlines(), start=1):
        if not raw.strip():
            continue
        try:
            item = GoldenItemIn.model_validate(json.loads(raw))
        except json.JSONDecodeError as exc:
            raise GoldenImportError(n, f"invalid JSON ({exc.msg})") from None
        except ValidationError as exc:
            first = exc.errors()[0]
            where = ".".join(str(p) for p in first["loc"]) or "line"
            raise GoldenImportError(n, f"{where}: {first['msg']}") from None
        if item.id in seen:
            raise GoldenImportError(n, f"duplicate id {item.id}")
        if problem := item_problem(item):
            raise GoldenImportError(n, problem)
        seen.add(item.id)
        items.append(item)
    if not items:
        raise GoldenImportError(0, "no items")
    return items


async def import_golden_set(
    repo: EvaluationRepository,
    tenant_id: uuid.UUID,
    name: str,
    items: list[GoldenItemIn],
    created_by: uuid.UUID | None,
) -> GoldenSetOut:
    """FR-EVL-01: each import of a name is the next version; earlier versions stay."""
    version = (await repo.latest_version(tenant_id, name) or 0) + 1
    golden = GoldenSet(tenant_id=tenant_id, name=name, version=version, created_by=created_by)
    rows = [
        GoldenItem(
            position=i,
            item_key=it.id,
            type=it.type,
            question=it.question,
            answer=it.answer,
            evidence=[e.model_dump(by_alias=True) for e in it.evidence],
        )
        for i, it in enumerate(items)
    ]
    await repo.add_set(golden, rows)
    await repo.commit()
    log.info("golden_set_imported", extra={"set": name, "version": version, "items": len(rows)})
    return GoldenSetOut(
        id=golden.id, name=name, version=version, items=len(rows), created_at=golden.created_at
    )


async def seed_golden(
    repo: EvaluationRepository,
    tenant_id: uuid.UUID,
    path: Path = DEFAULT_GOLDEN,
    name: str = DEFAULT_GOLDEN_NAME,
) -> bool:
    """FR-EVL-02: import the bundled fintech-eval set as v1 when the name does not exist yet."""
    if await repo.latest_version(tenant_id, name) is not None:
        return False
    await import_golden_set(repo, tenant_id, name, parse_golden_jsonl(path.read_text()), None)
    return True


async def list_golden_sets(repo: EvaluationRepository, tenant_id: uuid.UUID) -> list[GoldenSetOut]:
    return [
        GoldenSetOut(id=s.id, name=s.name, version=s.version, items=n, created_at=s.created_at)
        for s, n in await repo.sets(tenant_id)
    ]


# --- Runs (FR-EVL-03, FR-EVL-10; MD-10: the only writers of run status) -------------------


class RunNotFound(LookupError):
    pass


async def start_run(
    repo: EvaluationRepository,
    tenant_id: uuid.UUID,
    started_by: uuid.UUID,
    golden: str,
    version: int | None,
    scope: Scope,
    label: str,
) -> EvalRun:
    """FR-EVL-03: the scope was resolved (and audited, BR-EVL-03) by access.service at start;
    it is stored so a resumed job searches the same departments."""
    found = await repo.find_set(tenant_id, golden, version)
    if found is None:
        raise GoldenSetNotFound(f"{golden} v{version or 'latest'}")
    run = EvalRun(
        tenant_id=tenant_id,
        golden_set_id=found.id,
        label=label,
        scope=scope.model_dump(mode="json"),
        status=RunStatus.PENDING,
        started_by=started_by,
    )
    await repo.add_run(run)
    await repo.commit()
    return run


async def mark_running(repo: EvaluationRepository, run: EvalRun) -> None:
    if run.status == RunStatus.PENDING:
        run.status = RunStatus.RUNNING
        await repo.commit()


async def finish_run(repo: EvaluationRepository, run: EvalRun, summary: dict[str, Any]) -> None:
    run.status, run.summary, run.finished_at = RunStatus.DONE, summary, datetime.now(UTC)
    await repo.commit()


async def fail_run(repo: EvaluationRepository, run: EvalRun, error: str) -> None:
    if run.status in (RunStatus.DONE, RunStatus.FAILED):
        return
    run.status, run.error, run.finished_at = RunStatus.FAILED, error[:500], datetime.now(UTC)
    await repo.commit()


def run_out(run: EvalRun) -> RunOut:
    return RunOut(
        id=run.id,
        golden_set_id=run.golden_set_id,
        label=run.label,
        status=RunStatus(run.status),
        error=run.error,
        summary=run.summary,
        created_at=run.created_at,
        finished_at=run.finished_at,
    )


async def get_run(repo: EvaluationRepository, tenant_id: uuid.UUID, run_id: uuid.UUID) -> EvalRun:
    run = await repo.get_run(tenant_id, run_id)
    if run is None:
        raise RunNotFound(str(run_id))
    return run


async def list_runs(
    repo: EvaluationRepository, tenant_id: uuid.UUID, limit: int = 100
) -> list[RunListItem]:
    """FR-EVL-21: newest first."""
    return [
        RunListItem(**run_out(r).model_dump(), golden_set=g.name, golden_version=g.version)
        for r, g in await repo.runs(tenant_id, limit)
    ]


async def run_results(
    repo: EvaluationRepository, tenant_id: uuid.UUID, run_id: uuid.UUID
) -> list[ResultOut]:
    run = await get_run(repo, tenant_id, run_id)
    items = {i.id: i for i in await repo.items(run.golden_set_id)}
    out = []
    for r in await repo.results(run.id):
        item = items[r.item_id]
        out.append(
            ResultOut(
                item_key=item.item_key,
                type=item.type,
                question=item.question,
                outcome=r.outcome,
                answer=r.answer,
                citations=r.citations,
                metrics={k: MetricValue.model_validate(v) for k, v in r.metrics.items()},
                latency_ms=r.latency_ms,
            )
        )
    return out


async def run_report(
    repo: EvaluationRepository,
    tenant_id: uuid.UUID,
    run_id: uuid.UUID,
    baseline_id: uuid.UUID | None,
    max_drop: float,
    judge_trusted: bool,
) -> dict[str, Any]:
    """FR-EVL-11: summary, by-type table, failed items; with a baseline, deltas and gate."""
    run = run_out(await get_run(repo, tenant_id, run_id))
    base = run_out(await get_run(repo, tenant_id, baseline_id)) if baseline_id else None
    results = await run_results(repo, tenant_id, run_id)
    return report.build(run, results, base, max_drop, judge_trusted)


# --- Feedback and promotion (FR-EVL-18, FR-EVL-19) ------------------------------------------


class DraftNotFound(LookupError):
    pass


class NotPromotable(ValueError):
    """FR-EVL-19: only a thumbs-down assistant message becomes a draft."""


_RATING = {"up": 1, "down": -1}


def _feedback_out(message_id: uuid.UUID, row: Feedback | None) -> FeedbackOut:
    if row is None:
        return FeedbackOut(message_id=message_id, rating=None, updated_at=None)
    return FeedbackOut(
        message_id=message_id, rating="up" if row.rating > 0 else "down", updated_at=row.updated_at
    )


async def set_feedback(
    repo: EvaluationRepository,
    user: CurrentUser,
    conversation_id: uuid.UUID,
    message_id: uuid.UUID,
    rating: str,
) -> FeedbackOut:
    """FR-EVL-18: the caller checked ownership through conversation.service; one row per user
    and message, changed in place."""
    row = await repo.feedback(user.id, message_id)
    if row is None:
        row = Feedback(
            tenant_id=user.tenant_id,
            user_id=user.id,
            conversation_id=conversation_id,
            message_id=message_id,
            rating=_RATING[rating],
        )
        await repo.add(row)
    else:
        row.rating, row.updated_at = _RATING[rating], datetime.now(UTC)
    await repo.commit()
    log.info("eval_feedback_set", extra={"message_id": str(message_id), "rating": rating})
    return _feedback_out(message_id, row)


async def get_feedback(
    repo: EvaluationRepository, user: CurrentUser, message_id: uuid.UUID
) -> FeedbackOut:
    return _feedback_out(message_id, await repo.feedback(user.id, message_id))


def draft_out(d: Draft) -> DraftOut:
    return DraftOut(
        id=d.id,
        department_id=d.department_id,
        source=d.source,  # type: ignore[arg-type]
        source_ref=d.source_ref,
        type=d.type,
        question=d.question,
        answer=d.answer,
        evidence=d.evidence,
        status=DraftStatus(d.status),
        golden_set_id=d.golden_set_id,
        created_at=d.created_at,
    )


def citation_evidence(citations: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Stored citations as golden evidence: the document title (or filename) as `doc`; the
    required strings are left for the reviewer to fill (FR-EVL-19)."""
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for c in citations:
        doc = str(c.get("title") or c.get("filename") or "").strip()
        if doc and doc not in seen:
            seen.add(doc)
            out.append({"doc": doc, "all": [], "grade": 3, "row": False})
    return out


async def promote_feedback(
    repo: EvaluationRepository,
    conversations: ConversationService,
    admin: CurrentUser,
    message_id: uuid.UUID,
) -> DraftOut:
    """FR-EVL-19: question = the user turn, proposed answer = the assistant answer, evidence =
    the stored citations; the draft then follows FR-EVL-17."""
    turns = await conversations.review_turns(admin.tenant_id, [message_id], limit=1)
    if not turns:
        raise DraftNotFound(str(message_id))
    turn = turns[0]
    if not any(f.rating < 0 for f in await repo.message_feedback(message_id)):
        raise NotPromotable("message has no thumbs-down")
    dept = next((c.get("department_id") for c in turn.citations if c.get("department_id")), None)
    draft = Draft(
        tenant_id=admin.tenant_id,
        department_id=uuid.UUID(str(dept)) if dept else None,
        source="feedback",
        source_ref=str(message_id),
        type="fact",
        question=turn.question,
        answer=turn.answer,
        evidence=citation_evidence(turn.citations),
        status=DraftStatus.PENDING,
        created_by=admin.id,
    )
    await repo.add(draft)
    await repo.commit()
    log.info(
        "eval_feedback_promoted", extra={"message_id": str(message_id), "draft": str(draft.id)}
    )
    return draft_out(draft)


def _queue_item(row: Feedback, promoted: set[str]) -> FeedbackQueueItem:
    return FeedbackQueueItem(
        **_feedback_out(row.message_id, row).model_dump(),
        conversation_id=row.conversation_id,
        promoted=str(row.message_id) in promoted,
    )


async def recent_thumbs_down(
    repo: EvaluationRepository, tenant_id: uuid.UUID, limit: int = 100
) -> list[FeedbackQueueItem]:
    rows = await repo.recent_feedback(tenant_id, -1, limit)
    promoted = await repo.promoted(tenant_id, [f.message_id for f in rows])
    return [_queue_item(f, promoted) for f in rows]


async def feedback_detail(
    repo: EvaluationRepository,
    conversations: ConversationService,
    admin: CurrentUser,
    message_id: uuid.UUID,
) -> FeedbackDetail:
    """FR-EVL-22: the question and answer of a thumbs-down message, so a reviewer reads it before
    promoting. Any other message is not found. The route audits the read (FR-ACC-18)."""
    turns = await conversations.review_turns(admin.tenant_id, [message_id], limit=1)
    down = next((f for f in await repo.message_feedback(message_id) if f.rating < 0), None)
    if not turns or down is None:
        raise DraftNotFound(str(message_id))
    item = _queue_item(down, await repo.promoted(admin.tenant_id, [message_id]))
    return FeedbackDetail(**item.model_dump(), question=turns[0].question, answer=turns[0].answer)


# --- Drafts (FR-EVL-16, FR-EVL-17; MD-10: the only writers of draft status) ----------------


class DraftForbidden(PermissionError):
    pass


class DraftInvalid(ValueError):
    pass


async def managed_departments(access: AccessService, user: CurrentUser) -> set[uuid.UUID] | None:
    """None = Super Admin (every department); else the departments the user is Dept Admin of."""
    me = await access.me(user)
    if me.super_admin:
        return None
    return {d.id for d in me.departments if d.role == DepartmentRole.DEPT_ADMIN.value}


def _may_manage(managed: set[uuid.UUID] | None, department_id: uuid.UUID | None) -> bool:
    return managed is None or (department_id is not None and department_id in managed)


async def check_synth_allowed(
    access: AccessService, user: CurrentUser, department_id: uuid.UUID
) -> None:
    if not _may_manage(await managed_departments(access, user), department_id):
        raise DraftForbidden("not an admin of this department")


async def store_drafts(repo: EvaluationRepository, drafts: list[Draft]) -> int:
    for d in drafts:
        await repo.add(d)
    await repo.commit()
    return len(drafts)


async def list_drafts(
    repo: EvaluationRepository, access: AccessService, user: CurrentUser, status: str | None
) -> list[DraftOut]:
    managed = await managed_departments(access, user)
    if managed is not None and not managed:
        raise DraftForbidden("drafts are for Super Admins and Dept Admins")
    rows = await repo.drafts(user.tenant_id, status, None if managed is None else list(managed))
    return [draft_out(d) for d in rows]


async def golden_set_names(
    repo: EvaluationRepository, access: AccessService, user: CurrentUser
) -> list[str]:
    """FR-EVL-23: names only, so a draft reviewer picks an existing set (FR-EVL-17) without
    reading golden items or runs."""
    managed = await managed_departments(access, user)
    if managed is not None and not managed:
        raise DraftForbidden("drafts are for Super Admins and Dept Admins")
    return sorted({s.name for s, _ in await repo.sets(user.tenant_id)})


def _edited(draft: Draft, edit: DraftEdit | None) -> GoldenItemIn:
    e = edit or DraftEdit()
    fields = e.model_fields_set
    item = GoldenItemIn(
        id=f"draft-{draft.id.hex[:12]}",
        type=e.type or draft.type,  # type: ignore[arg-type]
        question=e.question or draft.question,
        answer=e.answer if "answer" in fields else draft.answer,
        evidence=(
            [GoldenEvidence.model_validate(x) for x in draft.evidence]
            if e.evidence is None
            else e.evidence
        ),
    )
    if problem := item_problem(item):
        raise DraftInvalid(problem)
    return item


async def decide_draft(
    repo: EvaluationRepository,
    access: AccessService,
    user: CurrentUser,
    draft_id: uuid.UUID,
    decision: DraftDecision,
) -> DraftOut:
    """FR-EVL-17: approve (optionally edited) appends to a new version of the chosen golden set
    (FR-EVL-01); reject only marks the draft. A decided draft cannot be decided again."""
    draft = await repo.get_draft(user.tenant_id, draft_id)
    if draft is None:
        raise DraftNotFound(str(draft_id))
    if not _may_manage(await managed_departments(access, user), draft.department_id):
        raise DraftForbidden("not an admin of this draft's department")
    if draft.status != DraftStatus.PENDING:
        raise DraftInvalid(f"draft already {draft.status}")
    now = datetime.now(UTC)
    if decision.action == "reject":
        draft.status, draft.decided_by, draft.decided_at = DraftStatus.REJECTED, user.id, now
        await repo.commit()
        return draft_out(draft)
    if not decision.golden_set:
        raise DraftInvalid("golden_set is required to approve")
    item = _edited(draft, decision.edit)
    current = await repo.find_set(user.tenant_id, decision.golden_set, None)
    keep = (
        [
            GoldenItemIn(
                id=i.item_key,
                type=i.type,  # type: ignore[arg-type]
                question=i.question,
                answer=i.answer,
                evidence=[GoldenEvidence.model_validate(e) for e in i.evidence],
            )
            for i in await repo.items(current.id)
        ]
        if current
        else []
    )
    out = await import_golden_set(repo, user.tenant_id, decision.golden_set, [*keep, item], user.id)
    draft.status, draft.decided_by, draft.decided_at = DraftStatus.APPROVED, user.id, now
    draft.golden_set_id = out.id
    if decision.edit:
        draft.type, draft.question, draft.answer = item.type, item.question, item.answer
        draft.evidence = [e.model_dump(by_alias=True) for e in item.evidence]
    await repo.commit()
    log.info("eval_draft_approved", extra={"draft": str(draft.id), "version": out.version})
    return draft_out(draft)


# --- Retention (spec 020) ----------------------------------------------------------------------
async def forget_messages(repo: EvaluationRepository, message_ids: list[uuid.UUID]) -> int:
    """FR-OPS-02: ratings, online scores and undecided or rejected feedback drafts go with the
    messages they are about. An approved draft is a test question a Super Admin chose to keep."""
    if not message_ids:
        return 0
    n = 0
    for i in range(0, len(message_ids), 5000):  # a Postgres statement takes 32767 parameters
        n += await repo.forget_messages(message_ids[i : i + 5000])
    await repo.commit()
    return n
