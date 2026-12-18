"""HTTP routes for the retrieval module. `POST /retrieval/search` is an Admin-only debug route
for testing and tuning (FR-RET-09, BR-RET-02); the agent calls the service directly. The
search scope comes from `access.service` (FR-ACC-11)."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status

from app.modules.access.service import AccessDenied, AccessService, get_access
from app.modules.auth.schemas import CurrentUser
from app.modules.auth.service import require_admin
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
    admin: Annotated[CurrentUser, Depends(require_admin)],
) -> SearchResult:
    if len(body.query) > request.app.state.settings.retrieval_max_query_chars:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Query too long")
    try:
        scope = await access.resolve_scope(admin, body.departments)
    except AccessDenied:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Forbidden") from None
    filters = SearchFilters(document_ids=body.document_ids, source=body.source, scope=scope)
    try:
        # Tenant from the JWT only, never from the body (FR-RET-06).
        return await svc.search(admin.tenant_id, body.query, filters)
    except SearchUnavailable as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "search unavailable") from exc
