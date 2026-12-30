"""HTTP routes of the privacy module (spec 023). Who may do what is decided in the services; a
review the caller may not see answers 404."""

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.routing import APIRoute

from app.modules.auth.schemas import CurrentUser
from app.modules.auth.service import require_user
from app.modules.privacy.admin import PrivacyAdmin
from app.modules.privacy.reviews import WrongState
from app.modules.privacy.schemas import (
    Action,
    ApproveIn,
    AuditPage,
    BulkApproveIn,
    BulkResult,
    CategoryChange,
    CategoryIn,
    CategoryOut,
    CategoryPatch,
    CorrectionIn,
    DecisionIn,
    GroupsPage,
    Label,
    Level,
    MarkIn,
    OutdatedDocument,
    Overview,
    PartsPage,
    PolicyIn,
    PolicyOut,
    PolicyView,
    PrivacySettings,
    ReEvaluateIn,
    ReEvaluateResult,
    RejectIn,
    RequestIn,
    ReviewDetail,
    ReviewState,
    ReviewSummary,
    Revision,
)
from app.modules.privacy.service import (
    ConflictError,
    Denied,
    InvalidChange,
    NotFoundError,
    PrivacyService,
)


class _Route(APIRoute):
    """One place that turns the module's errors into answers."""

    def get_route_handler(self) -> Any:
        handler = super().get_route_handler()

        async def answered(request: Request) -> Response:
            try:
                response: Response = await handler(request)
                return response
            except NotFoundError:
                raise HTTPException(status.HTTP_404_NOT_FOUND, "Not found") from None
            except Denied as exc:
                raise HTTPException(status.HTTP_403_FORBIDDEN, str(exc)) from None
            except (ConflictError, WrongState) as exc:
                raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from None
            except InvalidChange as exc:
                raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from None

        return answered


def get_privacy(request: Request) -> PrivacyService:
    service: PrivacyService = request.app.state.privacy  # set by main.py
    return service


def get_admin(request: Request) -> PrivacyAdmin:
    admin: PrivacyAdmin = request.app.state.privacy_admin  # set by main.py
    return admin


def no_store(response: Response) -> None:
    """The answers hold personal data; no browser or proxy keeps them."""
    response.headers["Cache-Control"] = "no-store"


router = APIRouter(
    prefix="/privacy",
    tags=["privacy"],
    route_class=_Route,
    dependencies=[Depends(require_user), Depends(no_store)],
)
User = Annotated[CurrentUser, Depends(require_user)]
Reviews = Annotated[PrivacyService, Depends(get_privacy)]
Admin = Annotated[PrivacyAdmin, Depends(get_admin)]
Offset = Annotated[int, Query(ge=0)]


@router.get("/settings")
async def get_settings(reviews: Reviews) -> PrivacySettings:
    return PrivacySettings(review_enabled=reviews.enabled)


# --- Reviews --------------------------------------------------------------------------------------
@router.get("/reviews")
async def list_reviews(
    user: User,
    reviews: Reviews,
    state: Annotated[list[ReviewState] | None, Query()] = None,
    mine: bool = False,
    overdue: bool = False,
) -> list[ReviewSummary]:
    return await reviews.queue(user, state, mine, overdue)


@router.post("/reviews/bulk-approve")
async def bulk_approve(body: BulkApproveIn, user: User, reviews: Reviews) -> list[BulkResult]:
    return await reviews.approve_many(user, body.items)


@router.get("/reviews/{review_id}")
async def get_review(review_id: uuid.UUID, user: User, reviews: Reviews) -> ReviewDetail:
    return await reviews.detail(user, review_id)


@router.get("/reviews/{review_id}/elements")
async def get_elements(
    review_id: uuid.UUID,
    user: User,
    reviews: Reviews,
    offset: Offset = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
) -> PartsPage:
    return await reviews.parts(user, review_id, offset, limit)


@router.get("/reviews/{review_id}/groups")
async def get_groups(
    review_id: uuid.UUID,
    user: User,
    reviews: Reviews,
    entity: str | None = None,
    label: Label | None = None,
    action: Action | None = None,
    uncertain: bool | None = None,
    offset: Offset = 0,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> GroupsPage:
    return await reviews.groups(
        user,
        review_id,
        offset,
        limit,
        entity=entity,
        label=label,
        action=action,
        uncertain=uncertain,
    )


@router.post("/reviews/{review_id}/corrections")
async def correct(
    review_id: uuid.UUID, body: CorrectionIn, user: User, reviews: Reviews
) -> Revision:
    return Revision(revision=await reviews.correct(user, review_id, body))


@router.post("/reviews/{review_id}/marks")
async def mark(review_id: uuid.UUID, body: MarkIn, user: User, reviews: Reviews) -> Revision:
    return Revision(revision=await reviews.mark(user, review_id, body))


@router.delete("/reviews/{review_id}/corrections/{correction_id}")
async def undo(
    review_id: uuid.UUID, correction_id: uuid.UUID, user: User, reviews: Reviews
) -> Revision:
    """Also takes a mark back."""
    return Revision(revision=await reviews.undo(user, review_id, correction_id))


@router.put("/reviews/{review_id}/category")
async def change_review_category(
    review_id: uuid.UUID, body: CategoryChange, user: User, reviews: Reviews
) -> Revision:
    return Revision(
        revision=await reviews.change_category(user, review_id, body.revision, body.category_id)
    )


@router.post("/reviews/{review_id}/evaluate")
async def evaluate_again(review_id: uuid.UUID, user: User, reviews: Reviews) -> Revision:
    return Revision(revision=await reviews.evaluate_again(user, review_id))


@router.post("/reviews/{review_id}/requests", status_code=status.HTTP_201_CREATED)
async def make_request(
    review_id: uuid.UUID, body: RequestIn, user: User, reviews: Reviews
) -> dict[str, uuid.UUID]:
    return {"id": await reviews.request(user, review_id, body)}


@router.delete("/reviews/{review_id}/requests/{request_id}", status_code=status.HTTP_204_NO_CONTENT)
async def withdraw_request(
    review_id: uuid.UUID, request_id: uuid.UUID, user: User, reviews: Reviews
) -> None:
    await reviews.withdraw(user, review_id, request_id)


@router.post("/reviews/{review_id}/requests/{request_id}/decide")
async def decide_request(
    review_id: uuid.UUID, request_id: uuid.UUID, body: DecisionIn, user: User, reviews: Reviews
) -> Revision:
    return Revision(revision=await reviews.decide(user, review_id, request_id, body))


@router.post("/reviews/{review_id}/approve", status_code=status.HTTP_202_ACCEPTED)
async def approve(
    review_id: uuid.UUID, body: ApproveIn, user: User, reviews: Reviews
) -> dict[str, str]:
    await reviews.approve(user, review_id, body.revision)
    return {"state": ReviewState.RELEASING.value}


@router.post("/reviews/{review_id}/reject")
async def reject(
    review_id: uuid.UUID, body: RejectIn, user: User, reviews: Reviews
) -> dict[str, str]:
    await reviews.reject(user, review_id, body.reason)
    return {"state": ReviewState.REJECTED.value}


# --- Policies and categories ----------------------------------------------------------------------
@router.get("/categories")
async def list_categories(user: User, admin: Admin) -> list[CategoryOut]:
    return await admin.categories(user)


@router.post("/categories", status_code=status.HTTP_201_CREATED)
async def add_category(body: CategoryIn, user: User, admin: Admin) -> CategoryOut:
    return await admin.add_category(user, body.name)


@router.patch("/categories/{category_id}")
async def change_category(
    category_id: uuid.UUID, body: CategoryPatch, user: User, admin: Admin
) -> CategoryOut:
    return await admin.change_category(user, category_id, body)


@router.get("/policies/{level}")
async def get_policy(
    level: Level,
    user: User,
    admin: Admin,
    category_id: uuid.UUID | None = None,
    version: Annotated[int | None, Query(ge=0)] = None,
) -> PolicyView:
    return await admin.policy(user, level, category_id, version)


@router.get("/policies/{level}/versions")
async def get_policy_versions(
    level: Level, user: User, admin: Admin, category_id: uuid.UUID | None = None
) -> list[PolicyOut]:
    return await admin.policy_versions(user, level, category_id)


@router.put("/policies/{level}")
async def save_policy(
    level: Level, body: PolicyIn, user: User, admin: Admin, category_id: uuid.UUID | None = None
) -> PolicyOut:
    return await admin.save_policy(user, level, category_id, body)


# --- Dashboard ------------------------------------------------------------------------------------
@router.get("/overview")
async def get_overview(user: User, admin: Admin) -> Overview:
    return await admin.overview(user)


@router.get("/audit")
async def get_audit(
    user: User,
    admin: Admin,
    cursor: Annotated[str | None, Query(max_length=200)] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    kind: Annotated[list[str] | None, Query()] = None,
    document_id: uuid.UUID | None = None,
    user_id: uuid.UUID | None = None,
) -> AuditPage:
    return await admin.audit(user, cursor, limit, kind, document_id, user_id)


@router.get("/re-evaluations")
async def list_outdated(user: User, admin: Admin) -> list[OutdatedDocument]:
    return await admin.outdated(user)


@router.post("/re-evaluations", status_code=status.HTTP_202_ACCEPTED)
async def re_evaluate(body: ReEvaluateIn, user: User, admin: Admin) -> list[ReEvaluateResult]:
    return await admin.re_evaluate(user, body.document_ids)
