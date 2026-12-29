"""Langfuse experiment push (FR-EVL-13): each finished run becomes an experiment run on a
dataset named after the golden set, with per-item scores. A failure never fails the run."""

import asyncio
import logging
from typing import Any, Protocol

from pydantic import BaseModel

from app.core.config import Settings

log = logging.getLogger(__name__)
# The SDK default (5 s) times out on a busy self-hosted Langfuse during a 59-item push.
PUSH_TIMEOUT_S = 30
# FR-TRC-10: shown beside the score in Langfuse.
FAITHFULNESS_ABOUT = (
    "How much of the answer is supported by its sources, graded by the judge model. "
    "1 = every claim is supported, 0 = none."
)
VALIDITY_ABOUT = (
    "Share of the answer's citation markers that point to a stored source with text. "
    "Without markers: 1 when the answer has a source, else 0."
)


class ExperimentRow(BaseModel):
    item_key: str
    question: str
    expected: str | None
    answer: str | None
    outcome: str | None
    scores: dict[str, float]
    comments: dict[str, str]


class ExperimentSink(Protocol):
    async def push(self, dataset: str, run_name: str, rows: list[ExperimentRow]) -> None: ...


class NullSink:
    async def push(self, dataset: str, run_name: str, rows: list[ExperimentRow]) -> None:
        return None


class LangfuseSink:
    """Upserts one dataset item per golden item (stable id), then replays the stored answers
    and scores through `run_experiment`; nothing is re-generated."""

    def __init__(self, settings: Settings, client: Any = None) -> None:
        self._settings = settings
        self._client = client

    def _lf(self) -> Any:
        if self._client is None:
            from langfuse import Langfuse

            key = self._settings.langfuse_secret_key
            self._client = Langfuse(
                public_key=self._settings.langfuse_public_key,
                secret_key=key.get_secret_value() if key else None,
                host=self._settings.langfuse_host,
                timeout=PUSH_TIMEOUT_S,
            )
        return self._client

    def _push(self, dataset: str, run_name: str, rows: list[ExperimentRow]) -> None:
        from langfuse import Evaluation

        lf = self._lf()
        try:
            lf.create_dataset(name=dataset)
        except Exception:  # noqa: BLE001, S110  # already exists
            pass
        by_key = {r.item_key: r for r in rows}
        items = [
            lf.create_dataset_item(
                dataset_name=dataset,
                id=f"{dataset}:{r.item_key}",
                input={"question": r.question},
                expected_output=r.expected,
                metadata={"item_key": r.item_key},
            )
            for r in rows
        ]

        def task(*, item: Any, **_: Any) -> Any:
            row = by_key[item.metadata["item_key"]]
            return {"answer": row.answer, "outcome": row.outcome}

        def scores(*, metadata: Any, **_: Any) -> list[Any]:
            row = by_key[(metadata or {})["item_key"]]
            return [
                Evaluation(name=k, value=v, comment=row.comments.get(k))
                for k, v in row.scores.items()
            ]

        lf.run_experiment(
            name=dataset,
            run_name=run_name,
            data=items,
            task=task,
            evaluators=[scores],
            max_concurrency=4,
        )
        lf.flush()

    async def push(self, dataset: str, run_name: str, rows: list[ExperimentRow]) -> None:
        await asyncio.to_thread(self._push, dataset, run_name, rows)

    def score_trace(self, trace_id: str, faithfulness: float | None, validity: float) -> None:
        """FR-EVL-15: online scores on the turn's trace; a failure is logged only."""
        try:
            lf = self._lf()
            if faithfulness is not None:
                lf.create_score(
                    name="online_faithfulness",
                    value=faithfulness,
                    trace_id=trace_id,
                    comment=FAITHFULNESS_ABOUT,
                )
            lf.create_score(
                name="online_citation_validity",
                value=validity,
                trace_id=trace_id,
                comment=VALIDITY_ABOUT,
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("eval_trace_score_failed", extra={"cause": type(exc).__name__})


def build_sink(settings: Settings) -> ExperimentSink:
    if settings.langfuse_public_key and settings.langfuse_secret_key:
        return LangfuseSink(settings)
    return NullSink()


async def push_safely(
    sink: ExperimentSink, dataset: str, run_name: str, rows: list[ExperimentRow]
) -> bool:
    """FR-EVL-13: a Langfuse failure is logged and never fails the run."""
    try:
        await sink.push(dataset, run_name, rows)
    except Exception as exc:  # noqa: BLE001
        log.warning("eval_experiment_push_failed", extra={"cause": type(exc).__name__})
        return False
    return True
