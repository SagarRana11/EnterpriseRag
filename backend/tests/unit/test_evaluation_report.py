"""FR-EVL-11, FR-EVL-12, FR-EVL-13, NFR-EVL-03, AC-EVL-05: report, gate, Langfuse push."""

import uuid
from datetime import UTC, datetime
from typing import Any

import pytest

from app.modules.evaluation import experiment, report
from app.modules.evaluation.experiment import ExperimentRow
from app.modules.evaluation.judge import Judge
from app.modules.evaluation.runner import execute_run
from app.modules.evaluation.schemas import MetricValue, ResultOut, RunOut, RunStatus
from tests.unit.auth_fakes import sync
from tests.unit.evaluation_fakes import FakeEvalRepo
from tests.unit.test_evaluation_runner import ConstJudge, FakeAgent, _script, _setup


def _summary(**means: float) -> dict[str, Any]:
    base = {"faithfulness": 0.8, "correctness": 0.7, "citation_accuracy": 0.9, "refusal": 1.0}
    return {"means": base | means, "answered_unanswerable": 0, "items": 59}


def test_ac_evl_05_gate_passes_within_drop_and_reports_deltas() -> None:
    g = report.gate(_summary(citation_accuracy=0.86), _summary(), 0.05, judge_trusted=True)
    assert g["passed"] and g["deltas"]["citation_accuracy"] == -0.04


def test_ac_evl_05_gate_fails_on_drop_over_threshold() -> None:
    g = report.gate(_summary(correctness=0.64), _summary(), 0.05, judge_trusted=True)
    assert not g["passed"] and g["reasons"] == ["correctness dropped 0.060 (> 0.05)"]


def test_ac_evl_05_gate_fails_on_one_answered_unanswerable_without_baseline() -> None:
    s = _summary() | {"answered_unanswerable": 1}
    g = report.gate(s, None, 0.05, judge_trusted=False)
    assert not g["passed"] and g["deltas"] is None
    assert g["reasons"] == ["1 unanswerable item(s) answered"]


def test_nfr_evl_03_untrusted_judge_drops_report_but_do_not_fail() -> None:
    g = report.gate(_summary(faithfulness=0.5), _summary(), 0.05, judge_trusted=False)
    assert g["passed"] and g["deltas"]["faithfulness"] == -0.3
    assert g["gated_metrics"] == ["citation_accuracy", "refusal"]


def _run(summary: dict[str, Any] | None, label: str = "r") -> RunOut:
    now = datetime.now(UTC)
    return RunOut(
        id=uuid.uuid4(),
        golden_set_id=uuid.uuid4(),
        label=label,
        status=RunStatus.DONE,
        error=None,
        summary=summary,
        created_at=now,
        finished_at=now,
    )


def test_fr_evl_11_report_lists_failed_items_and_markdown_table() -> None:
    summary = _summary(correctness=0.6) | {
        "by_type": {
            "fact": {
                "items": 2,
                "faithfulness": 1.0,
                "correctness": 0.5,
                "citation_accuracy": 1.0,
                "refusal": 1.0,
            }
        },
        "errors": 1,
        "latency_ms": {"p50": 900.0, "p95": 2000.0},
    }
    results = [
        ResultOut(
            item_key="Q1",
            type="fact",
            question="q",
            outcome="answered",
            answer="a",
            citations=[],
            latency_ms=1.0,
            metrics={
                "correctness": MetricValue(value=0.2, reason="wrong amount"),
                "faithfulness": MetricValue(error="TimeoutError"),
                "refusal": MetricValue(value=1.0),
            },
        ),
        ResultOut(
            item_key="Q2",
            type="fact",
            question="q",
            outcome="answered",
            answer="a",
            citations=[],
            latency_ms=1.0,
            metrics={"refusal": MetricValue(value=1.0)},
        ),
    ]
    out = report.build(_run(summary, "nightly"), results, _run(_summary()), 0.05, True)
    assert out["failed_items"] == [
        {
            "id": "Q1",
            "type": "fact",
            "outcome": "answered",
            "metrics": {"correctness": "wrong amount", "faithfulness": "error: TimeoutError"},
        }
    ]
    md = report.markdown(out)
    assert "# Answer evaluation: nightly" in md
    assert "| correctness | 0.600 | -0.100 |" in md
    assert "| fact | 2 | 1.000 | 0.500 | 1.000 | 1.000 |" in md
    assert "Gate: **FAIL**" in md and "- Q1 (fact, answered): correctness: wrong amount" in md


class RecordingSink:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.pushes: list[tuple[str, str, list[ExperimentRow]]] = []

    async def push(self, dataset: str, run_name: str, rows: list[ExperimentRow]) -> None:
        if self.fail:
            raise ConnectionError("langfuse down")
        self.pushes.append((dataset, run_name, rows))


@sync
async def test_fr_evl_13_finished_run_pushed_with_per_item_scores() -> None:
    repo = FakeEvalRepo()
    run, items = await _setup(repo)
    sink = RecordingSink()
    await execute_run(repo, run, FakeAgent(_script(items)), Judge(ConstJudge(), 5), sink=sink)
    ((dataset, name, rows),) = sink.pushes
    assert dataset == "fintech-risk-golden" and name == f"t ({run.id})"
    assert len(rows) == 59
    first = next(r for r in rows if r.outcome == "answered" and r.expected)
    assert first.scores["refusal"] == 1.0 and first.scores["correctness"] == 0.5


@sync
async def test_fr_evl_13_langfuse_failure_never_fails_run() -> None:
    repo = FakeEvalRepo()
    run, items = await _setup(repo)
    sink = RecordingSink(fail=True)
    await execute_run(repo, run, FakeAgent(_script(items)), Judge(ConstJudge(), 5), sink=sink)
    assert run.status == RunStatus.DONE


class FakeLangfuse:
    def __init__(self) -> None:
        self.items: list[dict[str, Any]] = []
        self.evaluations: list[Any] = []
        self.flushed = False

    def create_dataset(self, *, name: str) -> None:
        raise RuntimeError("exists")  # the sink tolerates an existing dataset

    def create_dataset_item(self, **kw: Any) -> Any:
        self.items.append(kw)
        return type("Item", (), {"metadata": kw["metadata"]})()

    def run_experiment(
        self, *, data: list[Any], task: Any, evaluators: list[Any], **kw: Any
    ) -> None:
        for item in data:
            output = task(item=item)
            assert output["outcome"] == "answered"
            for ev in evaluators:
                self.evaluations += ev(
                    input=None, output=output, expected_output=None, metadata=item.metadata
                )

    def flush(self) -> None:
        self.flushed = True


@sync
async def test_fr_evl_13_langfuse_sink_upserts_items_and_replays_scores() -> None:
    from app.core.config import Settings

    lf = FakeLangfuse()
    sink = experiment.LangfuseSink(Settings.model_construct(), client=lf)
    row = ExperimentRow(
        item_key="Q1",
        question="q",
        expected="g",
        answer="a",
        outcome="answered",
        scores={"refusal": 1.0},
        comments={"refusal": "ok"},
    )
    await sink.push("fintech-risk-golden", "run", [row])
    assert lf.items[0]["id"] == "fintech-risk-golden:Q1" and lf.flushed
    assert [(e.name, e.value, e.comment) for e in lf.evaluations] == [("refusal", 1.0, "ok")]


@pytest.mark.parametrize("keys", [(None, None), ("pk", None)])
def test_fr_evl_13_no_keys_means_null_sink(keys: tuple[str | None, str | None]) -> None:
    from app.core.config import Settings

    s = Settings.model_construct(langfuse_public_key=keys[0], langfuse_secret_key=keys[1])
    assert isinstance(experiment.build_sink(s), experiment.NullSink)


def test_fr_evl_13_langfuse_client_gets_push_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    import langfuse
    from pydantic import SecretStr

    from app.core.config import Settings

    seen: dict[str, Any] = {}
    monkeypatch.setattr(langfuse, "Langfuse", lambda **kw: seen.update(kw) or object())
    s = Settings.model_construct(
        langfuse_public_key="pk", langfuse_secret_key=SecretStr("sk"), langfuse_host="http://lf"
    )
    experiment.LangfuseSink(s)._lf()
    assert seen["timeout"] == experiment.PUSH_TIMEOUT_S
