"""FR-TRC-01..08, AC-TRC-01..03: content tracing of ingest and index runs on a recording fake
Langfuse client (an external port)."""

import uuid
from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager
from typing import Any

import pytest
from pydantic import ValidationError

from app.core import tracing
from app.core.tracing import configure_tracing, shutdown_tracing
from app.modules.ingestion.pipeline import process_version
from tests.unit.auth_fakes import sync
from tests.unit.settings_fakes import make_settings
from tests.unit.test_chunking_indexer import LONG, T
from tests.unit.test_chunking_indexer import Env as IndexEnv
from tests.unit.test_ingestion_pipeline import Env as IngestEnv


class _Obs:
    def __init__(self, record: dict[str, Any]) -> None:
        self.record = record

    def update(self, **content: Any) -> None:
        # Like the SDK: each metadata key is its own attribute, so an update adds to them.
        if "metadata" in content:
            content["metadata"] = {**self.record.get("metadata", {}), **content["metadata"]}
        self.record.update(content)


class RecordingClient:
    def __init__(self) -> None:
        self.spans: list[dict[str, Any]] = []

    def start_as_current_observation(
        self, *, name: str, **content: Any
    ) -> AbstractContextManager[object]:
        @contextmanager
        def span() -> Iterator[object]:
            record = {"name": name, **content}
            self.spans.append(record)
            yield _Obs(record)

        return span()

    def by_name(self, name: str) -> dict[str, Any]:
        return next(s for s in self.spans if s["name"] == name)

    def flush(self) -> None:
        pass

    def shutdown(self) -> None:
        pass


@pytest.fixture
def client() -> Iterator[RecordingClient]:
    yield RecordingClient()
    shutdown_tracing()


def _enable(client: RecordingClient, content: bool) -> None:
    settings = make_settings(
        langfuse_public_key="pk",
        langfuse_secret_key="sk",  # noqa: S106
        langfuse_trace_content=content,
    )
    assert configure_tracing(settings, factory=lambda s: client)


def test_ac_trc_01_content_flag_refused_in_prod() -> None:
    with pytest.raises(ValidationError, match="LANGFUSE_TRACE_CONTENT"):
        make_settings(app_env="prod", langfuse_trace_content=True)
    assert make_settings(app_env="local", langfuse_trace_content=True).langfuse_trace_content


INGEST_STEPS = ["ingest_version", "describe_figures", "injection_scan", "pii_redaction"]


@sync
async def test_ac_trc_02_ingest_run_records_content_when_enabled(client: RecordingClient) -> None:
    _enable(client, content=True)
    env = IngestEnv()
    _, vid = await env.upload()
    await process_version(env.deps, vid)
    assert [s["name"] for s in client.spans] == INGEST_STEPS
    redaction = client.by_name("pii_redaction")
    assert redaction["input"][0]["text"] == "fake"
    assert redaction["output"]["elements"][0]["text"] == "fake"
    assert client.by_name("injection_scan")["output"] == {
        "level": "benign",
        "rules": [],
        "score": 0.0,
        "reason": None,
        "excerpt": None,
    }


@sync
async def test_ac_trc_02_names_only_when_content_off(client: RecordingClient) -> None:
    _enable(client, content=False)
    env = IngestEnv()
    _, vid = await env.upload()
    await process_version(env.deps, vid)
    assert client.spans == [{"name": n} for n in INGEST_STEPS]


@sync
async def test_ac_trc_03_index_run_records_chunks_and_embedding(client: RecordingClient) -> None:
    _enable(client, content=True)
    env, doc = IndexEnv(), uuid.uuid4()
    env.reader.put(T, doc, LONG)
    assert await env.index(doc) == "indexed"
    names = [s["name"] for s in client.spans]
    assert names == ["index_document", "chunk", "embed.dense", "embed.sparse", "qdrant.upsert"]
    chunks = client.by_name("chunk")["output"]
    assert len(chunks) > 1 and chunks[0]["text"].startswith("Sentence 0")
    dense = client.by_name("embed.dense")
    assert dense["as_type"] == "embedding" and dense["input"][0].endswith(
        "\n\n" + chunks[0]["text"]
    )
    assert len(dense["output"][0]["head"]) <= 8
    assert client.by_name("qdrant.upsert")["output"] == {"points": len(chunks)}


@sync
async def test_fr_trc_08_payload_error_never_fails_the_job(client: RecordingClient) -> None:
    _enable(client, content=True)
    with tracing.step("x") as span:
        span.record(output=lambda: 1 / 0)
    assert client.spans == [{"name": "x"}]


@sync
async def test_fr_trc_02_no_client_is_a_no_op() -> None:
    shutdown_tracing()
    assert not tracing.content_enabled()
    with tracing.step("x", input="secret") as span:
        span.update(output="secret")


def test_d0148_retrieval_stages_are_langfuse_spans(client: RecordingClient) -> None:
    from app.modules.retrieval import telemetry

    _enable(client, content=True)
    with telemetry.search_span(), telemetry.stage("rerank"):
        pass
    assert [s["name"] for s in client.spans] == ["retrieval.search", "retrieval.rerank"]
    assert all(set(s) == {"name", "metadata"} for s in client.spans)  # purpose only


def _result() -> Any:
    from app.modules.retrieval.schemas import Citation, Hit, SearchResult, StageScores

    cit = Citation(
        document_id=uuid.uuid4(),
        department_id=uuid.uuid4(),
        title="KYC Policy",
        filename="kyc.docx",
        version=2,
        section=["CDD", "EDD"],
        page_start=3,
        page_end=3,
    )
    hit = Hit(text="x" * 500, citation=cit, scores=StageScores(rrf=0.5, rerank=0.9, mmr_rank=1))
    return SearchResult(hits=[hit], degraded=[])


def test_d0149_search_records_query_and_hits_in_content_mode(client: RecordingClient) -> None:
    from app.modules.retrieval import telemetry

    _enable(client, content=True)
    with telemetry.search_span() as (_, step):
        step.record(input=lambda: {"query": "edd threshold?"})
        telemetry.record_hits(step, _result())
    span = client.by_name("retrieval.search")
    assert span["input"] == {"query": "edd threshold?"}
    hit = span["output"]["hits"][0]
    assert hit["document"] == "KYC Policy" and hit["section"] == "CDD > EDD"
    assert hit["rerank"] == 0.9 and len(hit["snippet"]) == telemetry.SNIPPET_CHARS


def test_d0149_no_query_or_hits_with_content_off(client: RecordingClient) -> None:
    from app.modules.retrieval import telemetry

    _enable(client, content=False)
    with telemetry.search_span() as (_, step):
        step.record(input=lambda: {"query": "edd threshold?"})
        telemetry.record_hits(step, _result())
    assert client.spans == [{"name": "retrieval.search"}]
