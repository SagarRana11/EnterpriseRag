"""FR-TRC-09, FR-TRC-10, AC-TRC-04: with content on, every span carries input, output and a
plain-English purpose; with it off, names only. Recording fake Langfuse client (external port)."""

import asyncio
import re
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.core import tracing
from app.core.ai.llm import ChatMessage, LLMUnavailable, OllamaLLM
from app.core.trace_about import about
from app.core.tracing import shutdown_tracing
from app.modules.agent.schemas import TurnInput
from app.modules.agent.service import AgentService
from app.modules.conversation.memory import MemoryMessage, refresh_summary
from app.modules.conversation.schemas import Role
from app.modules.evaluation import synth
from app.modules.evaluation.experiment import LangfuseSink
from app.modules.evaluation.judge import Judge
from app.modules.ingestion.pipeline import process_version
from app.modules.retrieval.schemas import SearchFilters
from app.modules.retrieval.service import SearchUnavailable
from tests.unit import test_guardrails_service as guard
from tests.unit import test_retrieval_search as search
from tests.unit.agent_fakes import FakeSearch, make_hit
from tests.unit.ai_fakes import FakeLLM
from tests.unit.auth_fakes import sync
from tests.unit.chunking_fakes import FakeEmbedder
from tests.unit.retrieval_fakes import SCOPE, FakeIndexSearch
from tests.unit.settings_fakes import make_settings
from tests.unit.test_chunking_indexer import LONG, T, _ContextLLM
from tests.unit.test_chunking_indexer import Env as IndexEnv
from tests.unit.test_content_tracing import RecordingClient, _enable
from tests.unit.test_evaluation_drafts import _chunk, _reply
from tests.unit.test_ingestion_pipeline import Env as IngestEnv


@pytest.fixture
def client() -> Iterator[RecordingClient]:
    yield RecordingClient()
    shutdown_tracing()


def _assert_complete(spans: list[dict[str, Any]]) -> None:
    assert spans
    for s in spans:
        assert s.get("input") is not None, f"{s['name']} has no input"
        assert s.get("output") is not None, f"{s['name']} has no output"
        assert s["metadata"]["about"], f"{s['name']} has no purpose"


@sync
async def test_ac_trc_04_retrieval_spans_complete(client: RecordingClient) -> None:
    _enable(client, content=True)
    svc, _ = search._svc()
    filters = SearchFilters(scope=SCOPE)
    await svc.search(search.TENANT, search.QUERY, filters)
    single = list(client.spans)
    assert {s["name"] for s in single} == {
        f"retrieval.{n}" for n in ("search", "encode", "hybrid", "rerank", "mmr")
    }
    _assert_complete(single)
    hybrid = client.by_name("retrieval.hybrid")
    assert hybrid["output"]["hits"][0]["snippet"] == "cafeteria menu"
    client.spans.clear()
    await svc.search_many(search.TENANT, search.QUERY, ["leave days"], ["hyde text"], filters)
    _assert_complete(client.spans)
    encode = client.by_name("retrieval.encode")
    assert encode["input"] == {"queries": [search.QUERY, "leave days"], "hyde": ["hyde text"]}


@sync
async def test_ac_trc_04_guardrail_spans_complete(client: RecordingClient) -> None:
    _enable(client, content=True)
    h = guard.Harness()
    await h.svc.check_input(guard.CTX, "How much leave?")
    await h.svc.check_output(guard.CTX, "You get 24 days.")
    assert len(client.spans) == 5
    _assert_complete(client.spans)
    injection = client.by_name("guardrail.input_injection")
    assert injection["input"] == {"texts": ["How much leave?"]}
    assert injection["output"]["verdict"] == "pass"
    assert injection["output"]["checks"] == [{"hit": False, "score": 0.01, "rule": None}]


@sync
async def test_ac_trc_04_failed_rail_shows_its_verdict(client: RecordingClient) -> None:
    _enable(client, content=True)
    h = guard.Harness()
    h.toxicity.fail = True
    await h.svc.check_output(guard.CTX, "fine")
    assert client.by_name("guardrail.output_toxicity")["output"] == {
        "verdict": "error",
        "error": "RuntimeError",
    }


@sync
async def test_ac_trc_04_ingest_and_index_spans_complete(client: RecordingClient) -> None:
    _enable(client, content=True)
    ingest = IngestEnv()
    _, vid = await ingest.upload()
    await process_version(ingest.deps, vid)
    index, doc = IndexEnv(), uuid.uuid4()
    index.deps.llm = _ContextLLM()  # type: ignore[assignment]
    index.reader.put(T, doc, LONG)
    assert await index.index(doc) == "indexed"
    _assert_complete(client.spans)
    ctx = client.by_name("chunk.context")
    assert len(ctx["output"]["contexts"]) == ctx["output"]["chunks"]


@sync
async def test_ac_trc_04_names_only_with_content_off(client: RecordingClient) -> None:
    _enable(client, content=False)
    svc, _ = search._svc()
    await svc.search(search.TENANT, search.QUERY, SearchFilters(scope=SCOPE))
    h = guard.Harness()
    await h.svc.check_input(guard.CTX, "How much leave?")
    await h.svc.check_output(guard.CTX, "You get 24 days.")
    assert client.spans and all(set(s) == {"name"} for s in client.spans)


def test_fr_trc_10_purpose_keeps_caller_metadata(client: RecordingClient) -> None:
    _enable(client, content=True)
    with tracing.step("chunk", metadata={"chunk_tokens": 512}):
        pass
    meta = client.by_name("chunk")["metadata"]
    assert meta["chunk_tokens"] == 512 and meta["about"] == about("chunk")


def test_fr_trc_10_every_span_name_in_the_code_has_a_purpose() -> None:
    app = Path(tracing.__file__).parents[1]
    names: set[str] = set()
    for path in app.rglob("*.py"):
        source = path.read_text()
        names |= set(re.findall(r"tracing\.step\(\s*\"([\w.]+)\"", source))
        names |= {f"retrieval.{n}" for n in re.findall(r"telemetry\.stage\(\"(\w+)\"", source)}
        names |= {
            f"guardrail.{n.lower()}" for n in re.findall(r"telemetry\.measure\(Rail\.(\w+)", source)
        }
    graph = (app / "modules/agent/graph.py").read_text()
    llm = (app / "core/ai/llm.py").read_text()
    names |= set(re.findall(r"_generation\(\s*\"(llm\.\w+)\"", llm))
    names |= {f"agent.{n}" for n in re.findall(r"_spanned\(\s*\"(\w+)\"", graph)}
    assert len(names) > 20
    assert not [n for n in sorted(names) if about(n) is None]


@pytest.mark.parametrize(
    ("exc", "result"),
    [
        (TimeoutError("slow"), {"error": "TimeoutError: slow"}),
        (asyncio.CancelledError(), {"stopped": "CancelledError"}),
        (GeneratorExit(), {"stopped": "GeneratorExit"}),
    ],
)
def test_fr_trc_09_unfinished_step_says_why(
    client: RecordingClient, exc: BaseException, result: dict[str, str]
) -> None:
    _enable(client, content=True)
    with pytest.raises(type(exc)), tracing.step("graph.answer"):
        raise exc
    assert client.by_name("graph.answer")["output"] == result


def test_fr_trc_09_error_keeps_output_already_recorded(client: RecordingClient) -> None:
    _enable(client, content=True)
    with pytest.raises(ValueError), tracing.step("chunk") as span:
        span.update(output="done")
        raise ValueError
    assert client.by_name("chunk")["output"] == "done"


def test_fr_trc_09_no_error_text_with_content_off(client: RecordingClient) -> None:
    _enable(client, content=False)
    with pytest.raises(ValueError), tracing.step("chunk"):
        raise ValueError("secret")
    assert client.spans == [{"name": "chunk", "level": "ERROR", "status_message": "ValueError"}]


class Unprintable(Exception):
    def __str__(self) -> str:
        raise TypeError


def test_fr_trc_08_unprintable_error_reaches_the_caller(client: RecordingClient) -> None:
    _enable(client, content=True)
    with pytest.raises(Unprintable), tracing.step("chunk"):
        raise Unprintable


@pytest.mark.parametrize("span_kind", ["langfuse", "otel"])
def test_fr_trc_02_exception_text_never_leaves_with_content_off(span_kind: str) -> None:
    """On the real SDK: it records exceptions by itself, which a fake client would not show."""
    from langfuse import Langfuse
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    from app.core.telemetry import quiet_span

    exporter, provider = InMemorySpanExporter(), TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    lf = Langfuse(
        public_key=f"pk-{uuid.uuid4()}",
        secret_key="sk",  # noqa: S106
        host="http://127.0.0.1:9",
        tracer_provider=provider,
        span_exporter=InMemorySpanExporter(),
    )
    _enable(lf, content=False)  # type: ignore[arg-type]
    span: Any = (
        tracing.step("tables.answer")
        if span_kind == "langfuse"
        else quiet_span(provider.get_tracer("t"), "retrieval.search")
    )
    try:
        with pytest.raises(ValueError, match="SECRET"), span:
            raise ValueError("SECRET question words")
    finally:
        shutdown_tracing()
    (done,) = exporter.get_finished_spans()
    assert "SECRET" not in done.to_json() and "ValueError" in done.to_json()


@sync
async def test_ac_trc_04_failed_search_keeps_its_input(client: RecordingClient) -> None:
    _enable(client, content=True)
    index = FakeIndexSearch([])
    index.fail = True
    svc, _ = search._svc(index=index)
    with pytest.raises(SearchUnavailable):
        await svc.search(search.TENANT, search.QUERY, SearchFilters(scope=SCOPE))
    _assert_complete(client.spans)
    assert "error" in client.by_name("retrieval.search")["output"]


@sync
async def test_ac_trc_04_failed_answer_says_why(client: RecordingClient) -> None:
    _enable(client, content=True)

    class Down(FakeLLM):
        async def stream(self, *_: Any, **__: Any) -> Any:
            raise LLMUnavailable
            yield ""

    llm = Down(json_replies=['{"intent": "knowledge"}'])
    svc = AgentService(llm, FakeSearch([make_hit("24 days")]))
    async for _ in svc.run_turn(TurnInput(tenant_id=T, message="How much leave?")):
        pass
    _assert_complete(client.spans)
    assert client.by_name("agent.answer")["output"]["error"] == "llm_unavailable"


@sync
async def test_ac_trc_04_failed_stream_says_why(client: RecordingClient) -> None:
    _enable(client, content=True)
    transport = httpx.MockTransport(lambda _: httpx.Response(500))
    llm = OllamaLLM(make_settings(), http_client=httpx.AsyncClient(transport=transport))
    with pytest.raises(LLMUnavailable):
        async for _ in llm.stream([ChatMessage("user", "hi")]):
            pass
    gen = client.by_name("llm.stream")
    assert "LLMUnavailable" in gen["output"]["error"] and gen["status_message"]


@sync
async def test_ac_trc_04_judge_and_summary_spans_complete(client: RecordingClient) -> None:
    _enable(client, content=True)
    judge = Judge(FakeLLM(json_replies=['{"score": 0.5, "reason": "half"}']), 5)
    await judge.correctness("fact", "q", "golden", "answer")
    messages = [MemoryMessage(role=Role.USER, content="word " * 50, seq=i) for i in range(4)]
    assert await refresh_summary(FakeLLM(replies=["short"]), messages, None, 0, 1, 1)
    _assert_complete(client.spans)
    assert {s["name"] for s in client.spans} == {"eval.judge", "memory.summary"}


@sync
async def test_ac_trc_04_failed_search_leg_says_why(client: RecordingClient) -> None:
    _enable(client, content=True)
    embedder = FakeEmbedder(dim=2)
    embedder.fail = True
    svc, _ = search._svc(embedder=embedder)
    filters = SearchFilters(scope=SCOPE)
    result = await svc.search_many(search.TENANT, search.QUERY, [], ["hyde text"], filters)
    assert result.hits  # keywords alone still answer
    query_leg, hyde_leg = client.by_name("retrieval.encode")["output"]["legs"]
    assert query_leg["error"] is None and hyde_leg["error"] == "EmbeddingUnavailable"


def test_fr_trc_09_stopped_step_keeps_partial_output(client: RecordingClient) -> None:
    _enable(client, content=True)
    with pytest.raises(GeneratorExit), tracing.step("llm.stream") as span:
        span.update(output="You get")
        raise GeneratorExit
    gen = client.by_name("llm.stream")
    assert gen["output"] == "You get" and gen["status_message"] == "stopped: GeneratorExit"


@sync
async def test_ac_trc_04_draft_spans_complete(client: RecordingClient) -> None:
    _enable(client, content=True)
    llm = FakeLLM(json_replies=[_reply("How often?", "Every 12 months", "every 12 months")])
    tenant, dept, who = (uuid.uuid4() for _ in range(3))
    await synth.generate(llm, [_chunk(1)], {"fact": 1}, tenant, dept, who, seed=1)
    _assert_complete(client.spans)
    assert client.by_name("eval.draft")


def test_fr_trc_10_online_scores_explain_themselves() -> None:
    class Scores:
        def __init__(self) -> None:
            self.sent: list[dict[str, Any]] = []

        def create_score(self, **score: Any) -> None:
            self.sent.append(score)

    scores = Scores()
    LangfuseSink(make_settings(), client=scores).score_trace("t", 0.5, 1.0)
    assert [s["name"] for s in scores.sent] == ["online_faithfulness", "online_citation_validity"]
    assert all(s["comment"] for s in scores.sent)
