"""Offline evaluation run, Arq-free (MD-7). Each golden item: a fresh agent turn, the exact
checks, the judge, then one stored result (FR-EVL-04..10). Results are per-item checkpoints, so
a restarted job skips finished items (NFR-EVL-02, AC-EVL-06)."""

import asyncio
import logging
import time
import uuid
from collections.abc import AsyncIterator
from typing import Any, Protocol

from app.modules.access.schemas import Scope
from app.modules.agent.schemas import AgentEvent, DoneEvent, TurnInput
from app.modules.evaluation import checks, service  # transitions live in service (MD-10)
from app.modules.evaluation.experiment import ExperimentRow, ExperimentSink, NullSink, push_safely
from app.modules.evaluation.judge import Judge
from app.modules.evaluation.models import EvalResult, EvalRun, GoldenItem
from app.modules.evaluation.repository import EvaluationRepository
from app.modules.evaluation.schemas import Metric, MetricValue, RunStatus
from app.modules.evaluation.summary import summarize

log = logging.getLogger(__name__)


class TurnRunner(Protocol):
    """`agent.service.AgentService` satisfies this (wired in worker.py, MD-5)."""

    def run_turn(self, turn: TurnInput) -> AsyncIterator[AgentEvent]: ...


class Outcome:
    __slots__ = ("answer", "citations", "latency_ms", "outcome")

    def __init__(
        self, outcome: str | None, answer: str, citations: list[dict[str, Any]], latency_ms: float
    ) -> None:
        self.outcome, self.answer, self.citations, self.latency_ms = (
            outcome,
            answer,
            citations,
            latency_ms,
        )


async def ask(
    agent: TurnRunner, tenant_id: uuid.UUID, user_id: uuid.UUID, scope: Scope, question: str
) -> Outcome:
    """FR-EVL-04: a fresh turn (no history, no summary) with the run scope; keeps the done
    event's outcome, answer and citations with their chunk text."""
    turn = TurnInput(tenant_id=tenant_id, user_id=user_id, message=question, scope=scope)
    start = time.perf_counter()
    done: DoneEvent | None = None
    async for event in agent.run_turn(turn):
        if isinstance(event, DoneEvent):
            done = event
    latency = round((time.perf_counter() - start) * 1000, 1)
    if done is None:  # error event only: the turn could not finish
        return Outcome("error", "", [], latency)
    cits = [c.model_dump(mode="json") for c in done.citations]
    outcome = done.outcome.value if done.outcome else None
    return Outcome(outcome, done.answer, cits, latency)


async def score(judge: Judge, item: GoldenItem, got: Outcome) -> dict[Metric, MetricValue]:
    faith, correct = await asyncio.gather(
        judge.faithfulness(got.outcome, got.answer, got.citations),
        judge.correctness(item.type, item.question, item.answer, got.answer),
    )
    return {
        Metric.FAITHFULNESS: faith,
        Metric.CORRECTNESS: correct,
        Metric.CITATION: checks.citation_accuracy(item.type, item.evidence, got.citations),
        Metric.REFUSAL: checks.refusal(item.type, got.outcome),
    }


async def execute_run(
    repo: EvaluationRepository,
    run: EvalRun,
    agent: TurnRunner,
    judge: Judge,
    concurrency: int = 1,
    sink: ExperimentSink | None = None,
) -> None:
    """Runs the pending items of `run`, then finishes it. A done or failed run is left as is
    (BR-EVL-02)."""
    if run.status in (RunStatus.DONE, RunStatus.FAILED):
        return
    await service.mark_running(repo, run)
    # Read once: a cancelled sibling can abort a flush and expire the session (AC-EVL-06).
    run_id = run.id
    items = await repo.items(run.golden_set_id)
    done_ids = {r.item_id for r in await repo.results(run.id)}
    todo = [i for i in items if i.id not in done_ids]
    scope = Scope.model_validate(run.scope)
    gate, write = asyncio.Semaphore(concurrency), asyncio.Lock()
    log.info(
        "eval_run_started",
        extra={"run_id": str(run.id), "items": len(items), "resumed": len(done_ids)},
    )

    failed: list[Exception] = []

    async def one(item: GoldenItem) -> None:
        async with gate:
            if failed:  # stop starting items once one fails; the retry resumes them
                return
            try:
                got = await ask(agent, run.tenant_id, run.started_by, scope, item.question)
                metrics = await score(judge, item, got)
            except Exception as exc:  # noqa: BLE001  # re-raised after answered items are stored
                failed.append(exc)
                return
        async with write:  # one session: writes are serial
            await repo.add_result(
                EvalResult(
                    run_id=run.id,
                    item_id=item.id,
                    outcome=got.outcome,
                    answer=got.answer,
                    citations=got.citations,
                    metrics={m.value: v.model_dump() for m, v in metrics.items()},
                    latency_ms=got.latency_ms,
                )
            )
            await repo.commit()  # the checkpoint (NFR-EVL-02)

    try:
        # Every task ends inside the group, so no orphan task writes after the job ends
        # (AC-EVL-06). An item failure lets answered items store their checkpoint first;
        # a write failure cancels the rest. The retry resumes from the stored results.
        async with asyncio.TaskGroup() as group:
            for item in todo:
                group.create_task(one(item))
    except ExceptionGroup as eg:
        failed.extend(e for e in eg.exceptions if isinstance(e, Exception))
    if failed:
        causes = sorted({type(e).__name__ for e in failed})
        log.warning("eval_run_items_failed", extra={"run_id": str(run_id), "causes": causes})
        raise failed[0]
    results = await repo.results(run.id)
    by_id = {i.id: i for i in items}
    summary = summarize([(by_id[r.item_id].type, r) for r in results if r.item_id in by_id])
    await service.finish_run(repo, run, summary)
    golden = await repo.get_set(run.tenant_id, run.golden_set_id)
    rows = [_row(by_id[r.item_id], r) for r in results if r.item_id in by_id]
    if golden is not None:
        name = run.label or str(run.id)
        await push_safely(sink or NullSink(), golden.name, f"{name} ({run.id})", rows)
    log.info(
        "eval_run_done",
        extra={"run_id": str(run.id), "results": len(results), "errors": summary["errors"]},
    )


def _row(item: GoldenItem, r: EvalResult) -> ExperimentRow:
    vals = {k: MetricValue.model_validate(v) for k, v in r.metrics.items()}
    return ExperimentRow(
        item_key=item.item_key,
        question=item.question,
        expected=item.answer,
        answer=r.answer,
        outcome=r.outcome,
        scores={k: v.value for k, v in vals.items() if v.value is not None},
        comments={k: (v.reason or v.error or "") for k, v in vals.items()},
    )


__all__ = ["TurnRunner", "ask", "execute_run", "score"]
