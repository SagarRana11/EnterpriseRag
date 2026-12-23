"""Arq worker entrypoint: `arq app.worker.WorkerSettings`. Importing loads settings."""

from typing import Any, ClassVar

from sqlalchemy.ext.asyncio import async_sessionmaker

from app.core.ai.embedding import OpenAIEmbedder
from app.core.ai.llm import build_fast_llm, build_llm
from app.core.ai.rerank import CohereReranker
from app.core.ai.sparse import FastEmbedBm25
from app.core.config import Settings, load_settings
from app.core.guardrails.pii import PresidioTextRedactor
from app.core.jobs import ping
from app.core.logging import configure_logging
from app.core.queue import redis_settings
from app.core.telemetry import configure_telemetry, shutdown_telemetry
from app.core.tracing import configure_tracing, shutdown_tracing
from app.modules.access.jobs import access_cron
from app.modules.agent.redacting_llm import RedactingLLM
from app.modules.agent.schemas import L2Params
from app.modules.agent.service import AgentService
from app.modules.chunking.jobs import (
    CHUNKING_FUNCTIONS,
    chunking_cron,
    chunking_shutdown,
    chunking_startup,
)
from app.modules.chunking.service import ArqIndexNotifier, QdrantIndexSearch, QdrantProvisioner
from app.modules.conversation.service import ConversationService
from app.modules.evaluation.experiment import build_sink
from app.modules.evaluation.jobs import EVALUATION_FUNCTIONS, evaluation_cron
from app.modules.evaluation.judge import build_judge
from app.modules.evaluation.synth import build_synth_llm
from app.modules.ingestion.jobs import (
    INGEST_CRON,
    INGEST_FUNCTIONS,
    ingest_shutdown,
    ingest_startup,
)
from app.modules.retrieval.service import SearchParams, SearchService

_settings = load_settings()  # fails fast, naming missing keys (FR-FND-03)


async def startup(ctx: dict[str, Any]) -> None:
    configure_logging(_settings.log_level)
    configure_telemetry(_settings, service_name="enterprise-rag-worker")
    configure_tracing(_settings)  # after telemetry: Langfuse reuses its provider
    await ingest_startup(ctx, _settings)
    await chunking_startup(ctx, _settings)  # reuses ctx["db_engine"] from ingestion
    ctx["index_notifier"] = ArqIndexNotifier(lambda: _redis(ctx))  # FR-CHK-01, read by ingestion
    # FR-ACC-10: the provisioning sweep creates department collections through chunking.
    ctx["access_settings"] = _settings
    ctx["collection_provisioner"] = QdrantProvisioner(ctx["chunk_store"])
    _evaluation_startup(ctx, _settings)


def _evaluation_startup(ctx: dict[str, Any], settings: Settings) -> None:
    """Spec 017 (MD-5): the same search and agent wiring as main.py, so offline runs measure
    the real pipeline. D-0157: without the guardrails service (NeMo and ONNX rails stay in the
    API process; spec 012 measures them)."""
    redactor = PresidioTextRedactor(allow_terms=settings.pii_allow_terms.split(","))
    reranker = CohereReranker(settings)
    search = SearchService(
        embedder=OpenAIEmbedder(settings),
        sparse=FastEmbedBm25(),
        index=QdrantIndexSearch(ctx["chunk_store"]),
        reranker=reranker,
        redactor=redactor,
        params=SearchParams(
            prefetch=settings.retrieval_prefetch,
            candidates=settings.retrieval_candidates,
            final_k=settings.retrieval_final_k,
            mmr_lambda=settings.retrieval_mmr_lambda,
        ),
    )
    llm, fast = build_llm(settings), build_fast_llm(settings)
    cloud = settings.llm_provider != "local"  # BR-AGT-06: a provider sees redacted text only
    ctx["eval_closers"] = [reranker.aclose, llm.aclose, *([fast.aclose] if fast else [])]
    ctx["eval_agent"] = AgentService(
        RedactingLLM(llm, redactor) if cloud else llm,
        search,
        settings.llm_max_tokens,
        l2=L2Params(
            enabled=settings.agent_l2_enabled,
            max_subquestions=settings.agent_max_subquestions,
            max_retries=settings.agent_max_retries,
            expansions=settings.agent_expansions,
            hyde=settings.agent_hyde,
            judge_min_score=settings.agent_judge_min_score,
        ),
        final_k=settings.retrieval_final_k,
        fast_llm=(RedactingLLM(fast, redactor) if cloud else fast) if fast else None,
        min_score=settings.agent_min_chunk_score,
    )
    ctx["eval_judge"] = build_judge(settings)
    ctx["eval_sink"] = build_sink(settings)  # FR-EVL-13
    ctx["eval_synth_llm"] = build_synth_llm(settings)  # FR-EVL-16
    ctx["eval_concurrency"] = settings.eval_run_concurrency
    # FR-EVL-14: the online sweep reads finished turns through conversation.service.
    ctx["eval_turns"] = ConversationService(
        sessions=async_sessionmaker(ctx["db_engine"], expire_on_commit=False),
        agent=ctx["eval_agent"],
        llm=llm,
        settings=settings,
    )
    ctx["eval_sample_rate"] = settings.eval_online_sample_rate


async def _redis(ctx: dict[str, Any]) -> Any:
    return ctx["redis"]


async def shutdown(ctx: dict[str, Any]) -> None:
    for close in ctx.get("eval_closers", []):
        await close()
    await chunking_shutdown(ctx)
    await ingest_shutdown(ctx)
    shutdown_tracing()
    shutdown_telemetry()


class WorkerSettings:
    functions: ClassVar[list[Any]] = [
        ping,
        *INGEST_FUNCTIONS,
        *CHUNKING_FUNCTIONS,
        *EVALUATION_FUNCTIONS,
    ]
    cron_jobs: ClassVar[list[Any]] = [
        *INGEST_CRON,
        *chunking_cron(_settings),
        *access_cron(_settings),
        *evaluation_cron(_settings),
    ]
    # D-0112 (supersedes D-0055): two jobs at once so a long parse does not block the queue;
    # worker memory sized for two Docling + Presidio jobs.
    max_jobs = 2
    on_startup = startup
    on_shutdown = shutdown
    redis_settings = redis_settings(_settings)
