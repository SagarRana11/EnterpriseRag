import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager, suppress
from datetime import datetime
from pathlib import Path

from fastapi import Depends, FastAPI
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.core.ai.llm import build_fast_llm, build_llm
from app.core.ai.rerank import CohereReranker
from app.core.ai.sparse import FastEmbedBm25
from app.core.config import load_settings
from app.core.db import create_engine
from app.core.guardrails.injection import OnnxInjectionClassifier
from app.core.guardrails.names import OnnxNameFinder
from app.core.guardrails.nemo import NemoTopicRail
from app.core.guardrails.pii import PresidioTextRedactor
from app.core.guardrails.toxicity import OnnxToxicityChecker
from app.core.health import router as health_router
from app.core.logging import configure_logging
from app.core.metrics import metrics_middleware
from app.core.metrics import router as metrics_router
from app.core.queue import close_queue, queue_from_state, require_non_prod
from app.core.queue import router as jobs_router
from app.core.telemetry import configure_telemetry, instrument_app, shutdown_telemetry
from app.core.tracing import configure_tracing, shutdown_tracing
from app.evidence import FanOutProvisioner, document_notifier, evidence_sources
from app.modules.access.api import router as access_router
from app.modules.access.service import DEFAULT_SEED, AccessService, sql_repo_factory
from app.modules.agent.api import router as agent_router
from app.modules.agent.prompts import ANSWER_SYSTEM, NO_INFO_TEXT, SMALL_TALK_SYSTEM
from app.modules.agent.redacting_llm import RedactingLLM
from app.modules.agent.schemas import L2Params
from app.modules.agent.service import AgentService
from app.modules.auth.api import admin_router
from app.modules.auth.api import router as auth_router
from app.modules.auth.service import (
    UserDirectory,
    record_input_block,
    require_admin,
    require_user,
    seed_admin,
)
from app.modules.chunking.api import router as chunking_router
from app.modules.chunking.service import (
    ChunkIndexStatusReader,
    ChunkReader,
    QdrantIndexSearch,
    QdrantProvisioner,
    open_store,
)
from app.modules.conversation.api import admin_router as conversation_admin_router
from app.modules.conversation.api import router as conversation_router
from app.modules.conversation.service import ConversationService
from app.modules.evaluation import service as evaluation_service
from app.modules.evaluation import telemetry as evaluation_telemetry
from app.modules.evaluation.api import drafts_router as evaluation_drafts_router
from app.modules.evaluation.api import feedback_router as evaluation_feedback_router
from app.modules.evaluation.api import router as evaluation_router
from app.modules.evaluation.repository import SqlEvaluationRepository
from app.modules.graphrag.api import router as graph_router
from app.modules.graphrag.service import GraphAdmin, open_graph_store
from app.modules.guardrails.api import admin_router as guardrails_admin_router
from app.modules.guardrails.service import GuardrailsService
from app.modules.ingestion.api import callback_router as gdrive_callback_router
from app.modules.ingestion.api import connectors_router as gdrive_router
from app.modules.ingestion.api import router as ingestion_router
from app.modules.ingestion.service import (
    DepartmentPurger,
    IngestionReader,
    ReviewedVersions,
)
from app.modules.ingestion.storage import open_object_store
from app.modules.privacy.admin import PrivacyAdmin
from app.modules.privacy.api import router as privacy_router
from app.modules.privacy.service import (
    ArqJobs,
    Options,
    PrivacyService,
)
from app.modules.privacy.service import sql_repo_factory as privacy_repos
from app.modules.retrieval.api import router as retrieval_router
from app.modules.retrieval.embedding import query_embedder
from app.modules.retrieval.service import SearchParams, SearchService

logger = logging.getLogger(__name__)
TOPIC_WARM_UP_S = 120.0


def _log_warm_up_failure(task: "asyncio.Task[None]") -> None:
    if not task.cancelled() and task.exception() is not None:
        # Searches then load the model on first use; type only, no text.
        logger.warning("model warm-up failed: %s", type(task.exception()).__name__)


async def _warm_rails(*models: OnnxInjectionClassifier | OnnxToxicityChecker) -> None:
    try:
        await asyncio.gather(*(asyncio.to_thread(m.warm_up) for m in models))
    except Exception:
        logger.error(
            "guardrail model load failed; download the weights once (docs/getting-started.md, "
            "spec 012) or unset HF_HUB_OFFLINE"
        )
        raise


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = load_settings()  # fails fast, naming missing keys (FR-FND-03)
    configure_logging(settings.log_level)
    app.state.settings = settings
    configure_telemetry(settings, service_name="enterprise-rag-api")
    configure_tracing(settings)  # after telemetry: Langfuse reuses its provider
    app.state.db_engine = create_engine(settings)  # lazy: connects on first use
    app.state.object_store = open_object_store(settings)  # no I/O until used
    app.state.redis = Redis.from_url(
        settings.redis_url, socket_connect_timeout=0.5, socket_timeout=0.5
    )  # lazy; limiter fails open (NFR-AUTH-05)
    if settings.admin_email is not None:
        await seed_admin(app.state.db_engine, settings)  # FR-AUTH-02
    app.state.queue = None
    app.state.queue_lock = asyncio.Lock()
    # FR-CHK-01/02: ingestion sends index events through this (C-ARCH-1 wiring).
    app.state.index_notifier = document_notifier(lambda: queue_from_state(app.state))
    app.state.index_status_reader = ChunkIndexStatusReader(app.state.db_engine)  # FR-CHK-09
    # Spec 005: retrieval ports wired here (MD-5); no I/O until the first search.
    store = open_store(settings)
    app.state.chunk_store = store  # FR-CHK-16 chunk list
    reranker = CohereReranker(settings)
    redactor = PresidioTextRedactor(
        allow_terms=settings.pii_allow_terms.split(","), names=OnnxNameFinder()
    )
    documents = IngestionReader(app.state.db_engine, settings)
    app.state.search_service = SearchService(
        embedder=query_embedder(settings, redactor),
        sparse=FastEmbedBm25(),
        index=QdrantIndexSearch(store),
        reranker=reranker,
        redactor=redactor,
        params=SearchParams(
            prefetch=settings.retrieval_prefetch,
            candidates=settings.retrieval_candidates,
            final_k=settings.retrieval_final_k,
            mmr_lambda=settings.retrieval_mmr_lambda,
        ),
        reviewed=documents.reviewed,
    )
    # Spec 008: chat LLM, agent and conversation (MD-5). BR-AGT-06: an external provider only
    # sees redacted text.
    llm = build_llm(settings)
    agent_llm = RedactingLLM(llm, redactor) if settings.llm_provider != "local" else llm
    fast_llm = build_fast_llm(settings)
    agent_fast_llm = (
        RedactingLLM(fast_llm, redactor)
        if fast_llm is not None and settings.llm_provider != "local"
        else fast_llm
    )
    sessions = async_sessionmaker(app.state.db_engine, expire_on_commit=False)
    # Spec 012: guardrails (D-0113, D-0116). System prompts feed the prompt-leak rail.
    injection = OnnxInjectionClassifier(settings.guardrail_injection_threshold)
    toxicity = OnnxToxicityChecker(settings.guardrail_toxicity_threshold)
    # FR-GRD-04, D-0120: NeMo topic denylist; its LLM is the agent port (FR-GRD-11).
    topic = (
        NemoTopicRail(
            Path(__file__).parent / "modules" / "guardrails" / "rails",
            agent_llm,
            settings.guardrail_topic_threshold,
            settings.guardrail_nemo_self_check,
        )
        if settings.guardrail_topic_enabled
        else None
    )
    app.state.guardrails_service = GuardrailsService(
        sessions=sessions,
        injection=injection,
        toxicity=toxicity,
        redactor=redactor,
        timeout_s=settings.guardrail_timeout_s,
        system_prompts=(ANSWER_SYSTEM, SMALL_TALK_SYSTEM),
        allowed_replies=(NO_INFO_TEXT,),
        topic=topic,
        # FR-GRD-13, D-0121: input hits feed the auth chat cooldown.
        on_input_block=lambda ctx: record_input_block(app.state.redis, settings, ctx.user_id),
    )
    # Spec 019: the graph switch; Neo4j connects on first use, so the API starts without it.
    graph = open_graph_store(settings)
    app.state.graph_admin = GraphAdmin(sessions, documents, lambda: queue_from_state(app.state))
    # Spec 013: departments, memberships and scope (MD-5). Audit events go to the guardrails
    # security events (FR-ACC-18); chunking owns the collections; ingestion owns documents.
    app.state.access_service = AccessService(
        repos=sql_repo_factory(sessions),
        provisioner=FanOutProvisioner(QdrantProvisioner(store), app.state.graph_admin),
        purger=DepartmentPurger(
            app.state.db_engine, app.state.index_notifier, lambda: app.state.privacy
        ),
        audit=app.state.guardrails_service,
        cache_ttl_s=settings.access_cache_ttl_s,
    )
    # Spec 023: also with the review step off, for documents that still wait (FR-PII-31).
    versions = ReviewedVersions(
        app.state.db_engine, app.state.object_store, app.state.index_notifier
    )
    privacy_jobs = ArqJobs(lambda: queue_from_state(app.state))
    app.state.privacy = PrivacyService(
        repos=privacy_repos(sessions),
        versions=versions,
        detector=redactor,
        access=app.state.access_service,
        people=UserDirectory(sessions),
        jobs=privacy_jobs,
        options=Options.of(settings),
    )
    app.state.privacy_admin = PrivacyAdmin(
        repos=privacy_repos(sessions),
        versions=versions,
        access=app.state.access_service,
        jobs=privacy_jobs,
        reviews=app.state.privacy,
        options=Options.of(settings),
    )
    try:
        # FR-ACC-02: system departments and the config seed; collections that cannot be
        # created now stay `provisioning` and the worker sweep retries them.
        await app.state.access_service.seed(
            settings.default_tenant_id,
            Path(settings.access_seed_file) if settings.access_seed_file else DEFAULT_SEED,
        )
    except Exception as exc:  # noqa: BLE001  # the API still serves; scopes stay empty
        logger.warning(
            "department seed failed (%s); run migrations, then restart", type(exc).__name__
        )
    try:
        async with sessions() as session:  # FR-EVL-02: bundled fintech-eval golden set as v1
            await evaluation_service.seed_golden(
                SqlEvaluationRepository(session), settings.default_tenant_id
            )
    except Exception as exc:  # noqa: BLE001  # evaluation is optional at startup
        logger.warning("golden set seed failed (%s)", type(exc).__name__)
    app.state.conversation_service = ConversationService(
        sessions=sessions,
        agent=AgentService(
            agent_llm,
            app.state.search_service,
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
            fast_llm=agent_fast_llm,
            guard=app.state.guardrails_service,
            min_score=settings.agent_min_chunk_score,
            min_chunks=settings.agent_min_chunks,
            sources=evidence_sources(
                settings,
                sessions,
                documents,
                ChunkReader(app.state.db_engine, store),
                graph,
                agent_llm,
            ),
            reviewed=documents.reviewed,
        ),
        llm=agent_llm,
        settings=settings,
    )
    # BR-GRD-01: injection rails fail closed, so their models load before the API serves;
    # a cold load inside the per-call timeout would block the first turns.
    await _warm_rails(injection, toxicity)
    if topic is not None:
        try:
            # Embedding model + Colang index load before serving; bounded so a hung download
            # cannot hold startup.
            await asyncio.wait_for(topic.warm_up(), timeout=TOPIC_WARM_UP_S)
        except Exception:
            # BR-GRD-01: the topic rail fails open, so the API still serves without it.
            logger.exception("topic rail warm-up failed; topic checks pass until it loads")
    # Load the name model in the background so startup stays fast and the first search does
    # not pay for it (FR-RET-11, NFR-RET-01).
    warm = asyncio.create_task(redactor.warm_up())
    warm.add_done_callback(_log_warm_up_failure)

    async def online_means(since: datetime) -> dict[str, float | None]:
        async with sessions() as session:
            return await SqlEvaluationRepository(session).online_means(since)

    # FR-EVL-15, D-0160: online score gauges refreshed off the request path.
    gauges = asyncio.create_task(evaluation_telemetry.refresh_forever(online_means))
    try:
        yield
    finally:
        try:
            async with AsyncExitStack() as closing:  # each close runs even if one fails
                closing.push_async_callback(close_queue, app.state)
                closing.push_async_callback(store.close)
                closing.push_async_callback(graph.close)
                closing.push_async_callback(reranker.aclose)
                closing.push_async_callback(llm.aclose)
                closing.push_async_callback(app.state.conversation_service.aclose)
                if fast_llm is not None:
                    closing.push_async_callback(fast_llm.aclose)
                with suppress(asyncio.CancelledError, Exception):
                    await warm
                gauges.cancel()
                with suppress(asyncio.CancelledError, Exception):
                    await gauges
        finally:
            await app.state.redis.aclose()
            await app.state.db_engine.dispose()
            shutdown_tracing()
            shutdown_telemetry()


app = FastAPI(title="EnterpriseRag", lifespan=lifespan)

app.middleware("http")(metrics_middleware)
instrument_app(app)

# FR-AUTH-07: only /health, /metrics, /auth/login and /auth/refresh are public.
app.include_router(health_router)
app.include_router(metrics_router)
app.include_router(auth_router)  # guards its own routes
app.include_router(admin_router)  # require_admin on the router
# FR-AUTH-14: prod 404 runs first so the route stays hidden (D-0025).
app.include_router(jobs_router, dependencies=[Depends(require_non_prod), Depends(require_admin)])
app.include_router(chunking_router)  # require_admin (Super Admin) on the router (BR-CHK-04)
app.include_router(conversation_admin_router, dependencies=[Depends(require_admin)])  # D-0101
app.include_router(guardrails_admin_router, dependencies=[Depends(require_admin)])  # FR-GRD-10
app.include_router(graph_router)  # Super Admin on every route (FR-GRF-01)
app.include_router(gdrive_callback_router)  # D-0057: public, state-authenticated
for router in (
    access_router,  # spec 013: each route checks its own permission in AccessService
    ingestion_router,
    gdrive_router,
    privacy_router,  # spec 023: each route checks its own permission
    retrieval_router,
    agent_router,
    conversation_router,
    evaluation_router,
    evaluation_feedback_router,
    evaluation_drafts_router,
):
    app.include_router(router, dependencies=[Depends(require_user)])
