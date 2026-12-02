"""FastAPI application entry point."""

from fastapi import FastAPI

from app.modules.agent.api import router as agent_router
from app.modules.auth.api import router as auth_router
from app.modules.conversation.api import router as conversation_router
from app.modules.evaluation.api import router as evaluation_router
from app.modules.guardrails.api import router as guardrails_router
from app.modules.ingestion.api import router as ingestion_router
from app.modules.retrieval.api import router as retrieval_router

app = FastAPI(title="EnterpriseRag")

for router in (
    auth_router,
    ingestion_router,
    retrieval_router,
    agent_router,
    conversation_router,
    guardrails_router,
    evaluation_router,
):
    app.include_router(router)
