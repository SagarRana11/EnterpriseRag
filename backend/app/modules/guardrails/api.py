"""Guardrails routes (FR-GRD-10). Admin only, tenant from the JWT (BR-GRD-04); main.py applies
`require_admin` to the router."""

import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status

from app.modules.auth.schemas import CurrentUser
from app.modules.auth.service import require_admin
from app.modules.guardrails.schemas import EventFilter, Rail, SecurityEventPage
from app.modules.guardrails.service import GuardrailsService, InvalidCursor

admin_router = APIRouter(prefix="/admin/security-events", tags=["guardrails"])


def get_guardrails(request: Request) -> GuardrailsService:
    svc: GuardrailsService = request.app.state.guardrails_service  # set by main.py
    return svc


@admin_router.get("")
async def list_security_events(
    svc: Annotated[GuardrailsService, Depends(get_guardrails)],
    admin: Annotated[CurrentUser, Depends(require_admin)],
    rail: Rail | None = None,
    user_id: uuid.UUID | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> SecurityEventPage:
    filters = EventFilter(
        rail=rail.value if rail else None, user_id=user_id, since=since, until=until
    )
    try:
        return await svc.list_events(admin.tenant_id, filters, cursor, limit)
    except InvalidCursor:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid cursor") from None
