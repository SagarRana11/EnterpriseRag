"""Reranker port contract (C-TST-4, FR-RET-04, AC-RET-03), run against `FakeReranker` and the
Cohere adapter. The Cohere one runs under `verify-integration` and only with COHERE_API_KEY (paid
API). Error mapping of the adapter is checked over an httpx mock transport (external port only)."""

import httpx
import pytest
from pydantic import SecretStr

from app.core.ai.rerank import CohereReranker, Reranker, RerankUnavailable
from app.core.config import load_settings
from tests.unit.ai_fakes import FakeReranker
from tests.unit.auth_fakes import sync
from tests.unit.settings_fakes import make_settings as _settings


def _fake() -> Reranker:
    return FakeReranker()


def _real() -> Reranker:
    settings = load_settings()
    if settings.cohere_api_key is None:
        pytest.skip("COHERE_API_KEY not set")
    # Contract, not latency (D-0084 timeout is tuned for search p95).
    return CohereReranker(settings.model_copy(update={"rerank_timeout_s": 5.0}))


ADAPTERS = [
    pytest.param(_fake, id="fake"),
    pytest.param(_real, id="real", marks=pytest.mark.integration),
]

TEXTS = [
    "The cafeteria menu changes every Monday.",
    "Employees get 24 days of annual leave per year.",
    "Parking permits are issued by facilities.",
]


@pytest.fixture(params=ADAPTERS)
def reranker(request: pytest.FixtureRequest) -> Reranker:
    result: Reranker = request.param()
    return result


@sync
async def test_ac_ret_03_relevant_text_first(reranker: Reranker) -> None:
    out = await reranker.rerank("how many days of annual leave do employees get", TEXTS, top_n=3)
    assert [r.index for r in out][0] == 1
    assert sorted(r.index for r in out) == [0, 1, 2]
    assert [r.score for r in out] == sorted((r.score for r in out), reverse=True)


@sync
async def test_ac_ret_03_top_n_limits(reranker: Reranker) -> None:
    out = await reranker.rerank("annual leave", TEXTS, top_n=2)
    assert len(out) == 2


@sync
async def test_ac_ret_03_empty_texts(reranker: Reranker) -> None:
    assert await reranker.rerank("annual leave", [], top_n=5) == []


SLEPT: list[float] = []


async def _no_sleep(s: float) -> None:
    SLEPT.append(s)


def _cohere(
    handler: httpx.MockTransport | None, key: str | None = "k", budget: float = 0.3
) -> CohereReranker:
    settings = _settings(
        cohere_api_key=SecretStr(key) if key is not None else None, rerank_retry_budget_s=budget
    )
    return CohereReranker(settings, transport=handler, sleep=_no_sleep)


@sync
async def test_fr_ret_04_cohere_maps_results_and_sends_model() -> None:
    seen: dict[str, object] = {}

    def handle(req: httpx.Request) -> httpx.Response:
        seen["auth"] = req.headers["authorization"]
        seen["body"] = req.read()
        return httpx.Response(
            200,
            json={
                "results": [
                    {"index": 2, "relevance_score": 0.9},
                    {"index": 0, "relevance_score": 0.1},
                ]
            },
        )

    out = await _cohere(httpx.MockTransport(handle)).rerank("q", ["a", "b", "c"], top_n=2)
    assert [(r.index, r.score) for r in out] == [(2, 0.9), (0, 0.1)]
    assert seen["auth"] == "Bearer k"
    assert b'"model":"rerank-v3.5"' in seen["body"]  # type: ignore[operator]


@pytest.mark.parametrize(
    "handle",
    [
        lambda req: httpx.Response(500, json={"message": "boom"}),
        lambda req: httpx.Response(200, json={"unexpected": True}),
        lambda req: httpx.Response(200, json={"results": [{"index": 9, "relevance_score": 1}]}),
    ],
    ids=["http-error", "bad-shape", "index-out-of-range"],
)
@sync
async def test_fr_ret_04_cohere_errors_are_safe(handle: object) -> None:
    rr = _cohere(httpx.MockTransport(handle))  # type: ignore[arg-type]
    with pytest.raises(RerankUnavailable) as exc:
        await rr.rerank("secret query text", ["a", "b"], top_n=2)
    assert "secret" not in str(exc.value)


@sync
async def test_fr_ret_04_cohere_timeout_is_unavailable() -> None:
    def handle(req: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=req)

    with pytest.raises(RerankUnavailable):
        await _cohere(httpx.MockTransport(handle)).rerank("q", ["a"], top_n=1)


@sync
async def test_fr_ret_04_no_key_is_unavailable() -> None:
    with pytest.raises(RerankUnavailable):
        await _cohere(None, key=None).rerank("q", ["a"], top_n=1)


@sync
async def test_nfr_ret_04_failure_log_has_cause_not_query(caplog: pytest.LogCaptureFixture) -> None:
    def handle(req: httpx.Request) -> httpx.Response:
        return httpx.Response(429, json={"message": "echo: secret query text"})

    caplog.set_level("DEBUG", logger="app.core.ai.rerank")
    with pytest.raises(RerankUnavailable):
        await _cohere(httpx.MockTransport(handle)).rerank("secret query text", ["a"], top_n=1)
    assert "cause=HTTPStatusError status=429" in caplog.text
    assert "secret" not in caplog.text


@sync
async def test_nfr_ret_04_timeout_log_names_timeout(caplog: pytest.LogCaptureFixture) -> None:
    def handle(req: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=req)

    caplog.set_level("DEBUG", logger="app.core.ai.rerank")
    with pytest.raises(RerankUnavailable):
        await _cohere(httpx.MockTransport(handle)).rerank("q", ["a"], top_n=1)
    assert "cause=ReadTimeout status=None" in caplog.text


OK = {"results": [{"index": 0, "relevance_score": 0.5}]}


@sync
async def test_ac_ck2_01_429_within_budget_retried_once(caplog: pytest.LogCaptureFixture) -> None:
    calls: list[int] = []

    def handle(req: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(429, headers={"retry-after": "0.25"})
        return httpx.Response(200, json=OK)

    SLEPT.clear()
    caplog.set_level("INFO", logger="app.core.ai.rerank")
    out = await _cohere(httpx.MockTransport(handle)).rerank("q", ["a"], top_n=1)
    assert [r.index for r in out] == [0] and len(calls) == 2 and SLEPT == [0.25]
    assert "rerank retry cause=rate_limited" in caplog.text


@sync
async def test_ac_ck2_01_429_over_budget_degrades_without_wait(
    caplog: pytest.LogCaptureFixture,
) -> None:
    calls: list[int] = []

    def handle(req: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(429, headers={"retry-after": "60"})

    SLEPT.clear()
    caplog.set_level("INFO", logger="app.core.ai.rerank")
    with pytest.raises(RerankUnavailable):
        await _cohere(httpx.MockTransport(handle)).rerank("q", ["a"], top_n=1)
    assert len(calls) == 1 and SLEPT == []
    assert "cause=HTTPStatusError status=429" in caplog.text


@sync
async def test_ac_ck2_01_second_429_degrades() -> None:
    calls: list[int] = []

    def handle(req: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(429)

    with pytest.raises(RerankUnavailable):
        await _cohere(httpx.MockTransport(handle)).rerank("q", ["a"], top_n=1)
    assert len(calls) == 2  # missing Retry-After: one 0.2 s retry, then degrade


@sync
async def test_fr_ck2_01_timeout_cause_logged_at_info(caplog: pytest.LogCaptureFixture) -> None:
    def handle(req: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=req)

    caplog.set_level("INFO", logger="app.core.ai.rerank")
    with pytest.raises(RerankUnavailable):
        await _cohere(httpx.MockTransport(handle)).rerank("q", ["a"], top_n=1)
    assert "rerank failed cause=ReadTimeout" in caplog.text
