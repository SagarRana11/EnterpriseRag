"""Worker entrypoint: `python -m app.worker` serves all queues. Importing loads settings."""

import asyncio
import logging
import signal
import uuid
from typing import Any, ClassVar

from arq import ArqRedis, create_pool
from arq.worker import Worker
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.ai.llm import build_fast_llm, build_llm
from app.core.ai.rerank import CohereReranker
from app.core.ai.sparse import FastEmbedBm25
from app.core.config import Settings, load_settings
from app.core.guardrails.pii import PresidioTextRedactor
from app.core.jobs import graph_queue, index_queue, ping
from app.core.logging import configure_logging
from app.core.queue import redis_settings
from app.core.telemetry import configure_telemetry, shutdown_telemetry
from app.core.tracing import configure_tracing, shutdown_tracing
from app.evidence import document_notifier, evidence_sources
from app.modules.access.jobs import access_cron, worker_access
from app.modules.agent.redacting_llm import RedactingLLM
from app.modules.agent.schemas import L2Params
from app.modules.agent.service import AgentService
from app.modules.auth.service import UserDirectory
from app.modules.chunking.jobs import (
    CHUNKING_FUNCTIONS,
    chunking_cron,
    chunking_shutdown,
    chunking_startup,
)
from app.modules.chunking.service import ChunkReader, QdrantIndexSearch, QdrantProvisioner
from app.modules.conversation.jobs import conversation_cron
from app.modules.conversation.service import ConversationService
from app.modules.evaluation import service as evaluation
from app.modules.evaluation.experiment import build_sink
from app.modules.evaluation.jobs import EVALUATION_FUNCTIONS, evaluation_cron
from app.modules.evaluation.judge import build_judge
from app.modules.evaluation.repository import SqlEvaluationRepository
from app.modules.evaluation.synth import build_synth_llm
from app.modules.graphrag.jobs import GRAPH_FUNCTIONS, extract_llm, graph_cron
from app.modules.graphrag.service import ArqGraphNotifier, open_graph_store
from app.modules.ingestion.jobs import (
    INGEST_CRON,
    INGEST_FUNCTIONS,
    ingest_shutdown,
    ingest_startup,
    parse_original,
)
from app.modules.ingestion.service import ReviewedVersions
from app.modules.privacy.jobs import PRIVACY_CRON, PRIVACY_FUNCTIONS
from app.modules.privacy.service import ArqJobs, Options, PrivacyService
from app.modules.privacy.service import sql_repo_factory as privacy_repos
from app.modules.retrieval.embedding import query_embedder
from app.modules.retrieval.service import SearchParams, SearchService
from app.modules.tables.jobs import TABLES_FUNCTIONS, tables_cron

_settings = load_settings()  # fails fast, naming missing keys (FR-FND-03)


async def startup(ctx: dict[str, Any]) -> None:
    configure_logging(_settings.log_level)
    configure_telemetry(_settings, service_name="enterprise-rag-worker")
    configure_tracing(_settings)  # after telemetry: Langfuse reuses its provider
    await ingest_startup(ctx, _settings)
    await chunking_startup(ctx, _settings)  # reuses ctx["db_engine"] from ingestion
    ctx["index_notifier"] = document_notifier(lambda: _redis(ctx))  # FR-CHK-01, read by ingestion
    ctx["tables_settings"] = _settings
    # FR-ACC-10: the provisioning sweep creates department collections through chunking.
    ctx["access_settings"] = _settings
    ctx["collection_provisioner"] = QdrantProvisioner(ctx["chunk_store"])
    _privacy_startup(ctx, _settings)
    _graph_startup(ctx, _settings)
    _evaluation_startup(ctx, _settings)
    ctx["conversation_retention_days"] = _settings.conversation_retention_days
    ctx["forget_messages"] = _forget_messages(ctx)


def _privacy_startup(ctx: dict[str, Any], settings: Settings) -> None:
    """Spec 023: the first evaluation runs in the ingest job, the rest in jobs of its own."""
    sessions = async_sessionmaker(ctx["db_engine"], expire_on_commit=False)
    ctx["privacy"] = PrivacyService(
        repos=privacy_repos(sessions),
        versions=ReviewedVersions(
            ctx["db_engine"], ctx["object_store"], ctx["index_notifier"], parse_original(ctx)
        ),
        detector=PresidioTextRedactor(
            allow_terms=settings.pii_allow_terms.split(","), names=ctx["name_finder"]
        ),
        access=worker_access(ctx),
        people=UserDirectory(sessions),
        jobs=ArqJobs(lambda: _redis(ctx)),
        options=Options.of(settings),
        llm=ctx["risk_llm"],
    )


def _forget_messages(ctx: dict[str, Any]) -> Any:
    """FR-OPS-02: what evaluation keeps about messages that retention deletes."""

    async def forget(message_ids: list[uuid.UUID]) -> int:
        async with AsyncSession(ctx["db_engine"], expire_on_commit=False) as session:
            return await evaluation.forget_messages(SqlEvaluationRepository(session), message_ids)

    return forget


def _graph_startup(ctx: dict[str, Any], settings: Settings) -> None:
    """Spec 019. No I/O: Neo4j connects on first use (NFR-GRF-03)."""
    ctx["graph_settings"] = settings
    ctx["graph_store"] = open_graph_store(settings)
    llm = extract_llm(settings)
    ctx["graph_llm_close"] = llm.aclose
    ctx["graph_llm"] = (
        llm
        if settings.llm_provider == "local"
        else RedactingLLM(
            llm,
            PresidioTextRedactor(
                allow_terms=settings.pii_allow_terms.split(","), names=ctx["name_finder"]
            ),
        )
    )
    ctx["chunk_reader"] = ChunkReader(ctx["db_engine"], ctx["chunk_store"])
    ctx["on_indexed"] = ArqGraphNotifier(lambda: _redis(ctx)).indexed  # FR-GRF-03


def _evaluation_startup(ctx: dict[str, Any], settings: Settings) -> None:
    """Spec 017 (MD-5): the same search and agent wiring as main.py, so offline runs measure
    the real pipeline. D-0157: without the guardrails service (NeMo and ONNX rails stay in the
    API process; spec 012 measures them)."""
    redactor = PresidioTextRedactor(
        allow_terms=settings.pii_allow_terms.split(","), names=ctx["name_finder"]
    )
    reranker = CohereReranker(settings)
    search = SearchService(
        embedder=query_embedder(settings, redactor),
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
        reviewed=ctx["ingestion_reader"].reviewed,
    )
    llm, fast = build_llm(settings), build_fast_llm(settings)
    cloud = settings.llm_provider != "local"  # BR-AGT-06: a provider sees redacted text only
    ctx["eval_closers"] = [reranker.aclose, llm.aclose, *([fast.aclose] if fast else [])]
    agent_llm = RedactingLLM(llm, redactor) if cloud else llm
    sessions = async_sessionmaker(ctx["db_engine"], expire_on_commit=False)
    ctx["eval_agent"] = AgentService(
        agent_llm,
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
        min_chunks=settings.agent_min_chunks,
        sources=evidence_sources(
            settings,
            sessions,
            ctx["ingestion_reader"],
            ctx["chunk_reader"],
            ctx["graph_store"],
            agent_llm,
        ),
        reviewed=ctx["ingestion_reader"].reviewed,
    )
    ctx["eval_judge"] = build_judge(settings)
    ctx["eval_sink"] = build_sink(settings)  # FR-EVL-13
    ctx["eval_synth_llm"] = build_synth_llm(settings)  # FR-EVL-16
    ctx["eval_concurrency"] = settings.eval_run_concurrency
    # FR-EVL-14: the online sweep reads finished turns through conversation.service.
    ctx["eval_turns"] = ConversationService(
        sessions=sessions,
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
    if "graph_store" in ctx:
        await ctx["graph_store"].close()
        await ctx["graph_llm_close"]()
    await chunking_shutdown(ctx)
    await ingest_shutdown(ctx)
    shutdown_tracing()
    shutdown_telemetry()


class WorkerSettings:
    """Main queue: parsing, and the long jobs that may wait (Drive, evaluation)."""

    functions: ClassVar[list[Any]] = [
        ping,
        *INGEST_FUNCTIONS,
        *EVALUATION_FUNCTIONS,
        *PRIVACY_FUNCTIONS,
    ]
    cron_jobs: ClassVar[list[Any]] = [
        *INGEST_CRON,
        *PRIVACY_CRON,
        *evaluation_cron(_settings),
        *conversation_cron(_settings),
    ]
    max_jobs = _settings.worker_parse_jobs
    redis_settings = redis_settings(_settings)


class IndexWorkerSettings:
    """Index queue: what makes a parsed document searchable, or stops it from being."""

    functions: ClassVar[list[Any]] = [*CHUNKING_FUNCTIONS, *TABLES_FUNCTIONS]
    cron_jobs: ClassVar[list[Any]] = [
        *chunking_cron(_settings),
        *tables_cron(_settings),
        *access_cron(_settings),
    ]
    max_jobs = _settings.worker_index_jobs


class GraphWorkerSettings:
    """Graph queue (D-0183): LLM extraction, which must not hold up parsing or indexing."""

    functions: ClassVar[list[Any]] = [*GRAPH_FUNCTIONS]
    cron_jobs: ClassVar[list[Any]] = [*graph_cron(_settings)]
    max_jobs = _settings.worker_graph_jobs


async def _stop(workers: list[Worker], loops: list[asyncio.Task[None]]) -> None:
    """Cancelled jobs go back to their queue (Arq), as when one worker is stopped."""
    for task in loops:
        task.cancel()
    await asyncio.gather(*loops, return_exceptions=True)
    jobs = [t for w in workers for t in w.tasks.values()]
    for job in jobs:
        job.cancel()
    await asyncio.gather(*jobs, return_exceptions=True)


async def run_worker(pool: ArqRedis, *, burst: bool = False) -> None:
    """D-0175, D-0183: one process, one Arq worker per queue, sharing the pool, the models and the
    database engine. If one of them breaks, the process ends instead of serving half the work."""
    ctx: dict[str, Any] = {"redis": pool}
    workers = [
        Worker(
            functions=cls.functions,
            cron_jobs=cls.cron_jobs,
            max_jobs=cls.max_jobs,
            queue_name=queue_name,
            redis_pool=pool,
            ctx=ctx,
            burst=burst,
            handle_signals=False,
        )
        for cls, queue_name in (
            (WorkerSettings, pool.default_queue_name),
            (IndexWorkerSettings, index_queue(pool)),
            (GraphWorkerSettings, graph_queue(pool)),
        )
    ]
    try:
        await startup(ctx)
        loops = [asyncio.create_task(w.main()) for w in workers]
        try:
            await asyncio.gather(*loops)
        finally:
            await _stop(workers, loops)
    finally:
        try:
            for w in workers:
                await pool.delete(w.health_check_key)
        finally:  # also when Redis is gone
            await shutdown(ctx)


async def main() -> None:
    task = asyncio.current_task()
    assert task is not None  # noqa: S101  # always set inside a coroutine
    loop = asyncio.get_running_loop()

    def stop() -> None:
        # Ctrl+C can arrive twice (terminal and `uv run`); a second one must not cut the cleanup.
        if not task.cancelling():
            task.cancel()

    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop)
    pool = await create_pool(WorkerSettings.redis_settings)
    try:
        await run_worker(pool)
    except asyncio.CancelledError:
        logging.getLogger(__name__).info("worker_stopped")
    finally:
        await pool.aclose()


if __name__ == "__main__":
    asyncio.run(main())
