"""HTTP routes for the retrieval module. `POST /retrieval/search` returns raw passages to Super
Admins and, for the departments they administer, to Dept Admins (FR-RET-09, BR-RET-02); the agent
calls the service directly. The search scope comes from `access.service` (FR-ACC-11)."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status

from app.modules.access.service import AccessDenied, AccessService, get_access
from app.modules.auth.schemas import CurrentUser
from app.modules.auth.service import require_user
from app.modules.retrieval.schemas import SearchFilters, SearchRequest, SearchResult
from app.modules.retrieval.service import SearchService, SearchUnavailable

router = APIRouter(prefix="/retrieval", tags=["retrieval"])


def get_search(request: Request) -> SearchService:
    svc: SearchService = request.app.state.search_service  # set by main.py
    return svc


@router.post("/search")
async def search(
    body: SearchRequest,
    request: Request,
    svc: Annotated[SearchService, Depends(get_search)],
    access: Annotated[AccessService, Depends(get_access)],
    user: Annotated[CurrentUser, Depends(require_user)],
) -> SearchResult:
    try:
        scope = await access.resolve_search_scope(user, body.departments)
    except AccessDenied:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Forbidden") from None
    if len(body.query) > request.app.state.settings.retrieval_max_query_chars:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Query too long")
    filters = SearchFilters(document_ids=body.document_ids, source=body.source, scope=scope)
    try:
        # Tenant from the JWT only, never from the body (FR-RET-06).
        return await svc.search(user.tenant_id, body.query, filters)
    except SearchUnavailable as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "search unavailable") from exc
