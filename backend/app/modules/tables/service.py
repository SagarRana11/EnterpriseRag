"""Public service interface of the tables module (NFR-TSQ-04). `TableQueryService.answer` is the
agent's table evidence source."""

import logging
import re
import time
import uuid
from collections.abc import Awaitable, Callable, Sequence
from datetime import date
from decimal import Decimal
from typing import Any, Protocol

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core import tracing
from app.core.ai.llm import LLM, ChatMessage, LLMBadOutput
from app.core.jobs import index_queue
from app.modules.access.schemas import Scope
from app.modules.retrieval.schemas import Citation, Hit, StageScores
from app.modules.tables import telemetry
from app.modules.tables.planning import (
    PLAN_SYSTEM,
    CheckedPlan,
    PlanRejected,
    TablePlan,
    check_plan,
    describe_tables,
    summary,
)
from app.modules.tables.repository import SqlTablesRepository
from app.modules.tables.schemas import QueryResult, TableInfo

log = logging.getLogger(__name__)

TABLES_JOB = "index_tables"
_WORD = re.compile(r"[^\W_]{2,}")
_MAX_WORDS = 40
_PLAN_TOKENS = 400


class Queue(Protocol):
    async def enqueue_job(
        self,
        function: str,
        *args: Any,
        _job_id: str | None = None,
        _queue_name: str | None = None,
    ) -> Any: ...


class ArqTablesNotifier:
    """`ingestion.service.IndexNotifier` for tables. Every event runs the same job, which reads
    the document as it is now. New id per event: with a fixed one Arq would drop an event that
    arrives while the job runs."""

    def __init__(self, get_queue: Callable[[], Awaitable[Queue]]) -> None:
        self._get_queue = get_queue

    async def _send(self, tenant_id: uuid.UUID, document_id: uuid.UUID) -> None:
        queue = await self._get_queue()
        job_id = f"tables:{document_id}:{uuid.uuid4().hex}"
        await queue.enqueue_job(
            TABLES_JOB,
            str(tenant_id),
            str(document_id),
            _job_id=job_id,
            _queue_name=index_queue(queue),
        )

    async def document_activated(self, tenant_id: uuid.UUID, document_id: uuid.UUID) -> None:
        await self._send(tenant_id, document_id)

    async def document_deleted(self, tenant_id: uuid.UUID, document_id: uuid.UUID) -> None:
        await self._send(tenant_id, document_id)

    async def document_retagged(self, tenant_id: uuid.UUID, document_id: uuid.UUID) -> None:
        await self._send(tenant_id, document_id)


class CurrentDocuments(Protocol):
    """`ingestion.service.IngestionReader.is_current`."""

    async def is_current(
        self, tenant_id: uuid.UUID, document_id: uuid.UUID, version_id: uuid.UUID, scope: Scope
    ) -> bool: ...


class TableQueryService:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        documents: CurrentDocuments,
        llm: LLM,
        candidates: int,
        max_rows: int,
        timeout_ms: int,
    ) -> None:
        self._sessions = sessions
        self._documents = documents
        self._llm = llm
        self._candidates = candidates
        self._max_rows = max_rows
        self._timeout_ms = timeout_ms

    async def available(self, tenant_id: uuid.UUID, scope: Scope) -> bool:
        return bool(scope.entries)

    async def answer(self, tenant_id: uuid.UUID, question: str, scope: Scope) -> list[Hit]:
        """FR-TSQ-09..12: at most one piece of evidence, or none when no table fits. Raises on
        a database or LLM failure; the agent then answers from chunks (BR-TSQ-03)."""
        start = time.perf_counter()
        outcome = "failed"
        try:
            with tracing.step("tables.answer") as span:
                span.record(input=lambda: {"question": question})
                hits, outcome = await self._answer(tenant_id, question, scope)
                span.record(output=lambda: {"outcome": outcome, "text": [h.text for h in hits]})
            return hits
        finally:
            telemetry.QUESTIONS.labels(outcome).inc()
            telemetry.QUESTION_SECONDS.observe(time.perf_counter() - start)

    async def _answer(
        self, tenant_id: uuid.UUID, question: str, scope: Scope
    ) -> tuple[list[Hit], str]:
        words = list(dict.fromkeys(_WORD.findall(question.lower())))[:_MAX_WORDS]
        async with self._sessions() as session:
            found = await SqlTablesRepository(session).candidates(
                tenant_id, words, scope, self._candidates
            )
        tables = [t for t in found if await self._visible(tenant_id, t, scope)]
        if not tables:
            return [], "no_candidates"
        try:
            plan = await self._plan(question, tables)
        except (PlanRejected, LLMBadOutput):
            return [], "rejected"
        if plan is None:
            return [], "no_table"
        async with self._sessions() as session:
            try:
                result = await SqlTablesRepository(session).run(plan, self._timeout_ms)
            finally:
                await session.rollback()
        # BR-TSQ-01: the plan call can take seconds; the document may have moved meanwhile.
        if result is None or not await self._visible(tenant_id, plan.table, scope):
            return [], "stale"
        return [_evidence(plan, result, scope)], "answered"

    async def _visible(self, tenant_id: uuid.UUID, table: TableInfo, scope: Scope) -> bool:
        return await self._documents.is_current(
            tenant_id, table.document_id, table.version_id, scope
        )

    async def _plan(self, question: str, tables: Sequence[TableInfo]) -> CheckedPlan | None:
        messages = [
            ChatMessage("system", PLAN_SYSTEM + describe_tables(tables)),
            ChatMessage("user", f"Question: {question}"),
        ]
        raw = await self._llm.complete_json(messages, TablePlan, max_tokens=_PLAN_TOKENS)
        try:
            return check_plan(raw, tables, self._max_rows, question)
        except PlanRejected as exc:  # FR-TSQ-11: one repair try
            messages += [
                ChatMessage("assistant", raw.model_dump_json()),
                ChatMessage("user", f"That query is not valid: {exc} Return a corrected one."),
            ]
        raw = await self._llm.complete_json(messages, TablePlan, max_tokens=_PLAN_TOKENS)
        return check_plan(raw, tables, self._max_rows, question)


def _evidence(plan: CheckedPlan, result: QueryResult, scope: Scope) -> Hit:
    t = plan.table
    name = t.caption or " > ".join(t.section) or t.title
    units = {c.name: c.unit for c in t.columns if c.unit}
    lines = [
        f"Result of a database query over every row of the table: {name}",
        summary(plan),
        f"Rows matched: {result.matched} of {t.row_count}.",
    ]
    if units:
        lines.append("Units: " + ", ".join(f"{n} in {u}" for n, u in units.items()) + ".")
    if result.matched == 0:
        lines.append("No row matches these conditions, so there is no value to report.")
    else:
        lines += ["", *_markdown(result)]
        if result.total > len(result.rows):
            lines.append(f"Showing {len(result.rows)} of {result.total} result rows.")
    return Hit(
        text="\n".join(lines),
        citation=Citation(
            document_id=t.document_id,
            department_id=next((d for d in scope.department_ids if d in t.department_ids), None),
            title=t.title,
            filename=t.filename,
            version=t.version,
            section=t.section,
            page_start=t.page,
            page_end=t.page,
        ),
        # Not ranked against passages: the agent puts evidence first.
        scores=StageScores(rrf=1.0),
    )


def _markdown(result: QueryResult) -> list[str]:
    def row(cells: Sequence[Any]) -> str:
        return "| " + " | ".join(_show(c) for c in cells) + " |"

    return [
        row(result.headers),
        "|" + "---|" * len(result.headers),
        *(row(r) for r in result.rows),
    ]


def _show(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, Decimal):
        # avg() returns 16+ digits; "f" avoids 4.1E+2.
        text = format(round(value, 4), "f")
        return text.rstrip("0").rstrip(".") if "." in text else text
    if isinstance(value, date):
        return value.isoformat()
    return str(value).replace("|", "\\|")
