"""NFR-GRD-03: guardrail metrics carry rail and verdict labels; an exception counts as error."""

import pytest

from app.core.metrics import REGISTRY
from app.modules.guardrails import telemetry


def _count(rail: str, verdict: str) -> float:
    v = REGISTRY.get_sample_value("guardrail_checks_total", {"rail": rail, "verdict": verdict})
    return v or 0.0


def test_nfr_grd_03_measure_counts_verdict_and_latency() -> None:
    before = _count("utest", "block")
    with telemetry.measure("utest") as m:
        m.verdict = "block"
    assert _count("utest", "block") == before + 1
    assert REGISTRY.get_sample_value("guardrail_check_seconds_count", {"rail": "utest"})


def test_nfr_grd_03_exception_counts_error() -> None:
    before = _count("utest2", "error")
    with pytest.raises(RuntimeError), telemetry.measure("utest2"):
        raise RuntimeError("boom")
    assert _count("utest2", "error") == before + 1


def test_nfr_grd_03_cancelled_check_not_counted_as_error() -> None:
    import asyncio

    async def go() -> None:
        with telemetry.measure("utest3"):
            await asyncio.sleep(10)

    async def main() -> None:
        task = asyncio.create_task(go())
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(main())
    assert _count("utest3", "cancelled") == 1 and _count("utest3", "error") == 0
