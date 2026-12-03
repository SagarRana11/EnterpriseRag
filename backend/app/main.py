"""FastAPI application entry point."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.core.config import load_settings
from app.core.health import router as health_router
from app.core.logging import configure_logging
from app.modules.agent.api import router as agent_router
from app.modules.auth.api import router as auth_router
from app.modules.conversation.api import router as conversation_router
from app.modules.evaluation.api import router as evaluation_router
from app.modules.guardrails.api import router as guardrails_router
from app.modules.ingestion.api import router as ingestion_router
from app.modules.retrieval.api import router as retrieval_router


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = load_settings()  # fails fast, naming missing keys (FR-FND-03)
    configure_logging(settings.log_level)
    app.state.settings = settings
    yield


app = FastAPI(title="EnterpriseRag", lifespan=lifespan)

for router in (
    health_router,
    auth_router,
    ingestion_router,
    retrieval_router,
    agent_router,
    conversation_router,
    guardrails_router,
    evaluation_router,
):
    app.include_router(router)
