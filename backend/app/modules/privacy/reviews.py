"""States of a review (FR-PII-13, MD-10). The only code that writes `Review.state`."""

from datetime import datetime

from app.modules.privacy.models import Review
from app.modules.privacy.schemas import ReviewState

S = ReviewState
ALLOWED: dict[ReviewState, frozenset[ReviewState]] = {
    S.EVALUATING: frozenset({S.ADMIN_DECISION, S.UPLOADER_REVIEW}),
    S.ADMIN_DECISION: frozenset({S.UPLOADER_REVIEW, S.EVALUATING, S.REJECTED}),
    S.UPLOADER_REVIEW: frozenset({S.ADMIN_DECISION, S.EVALUATING, S.REJECTED, S.RELEASING}),
    S.RELEASING: frozenset({S.RELEASED}),
    S.RELEASED: frozenset(),
    S.REJECTED: frozenset(),
}
WAITING = frozenset({S.ADMIN_DECISION, S.UPLOADER_REVIEW})
OPEN_STATES = frozenset({S.EVALUATING, S.ADMIN_DECISION, S.UPLOADER_REVIEW, S.RELEASING})


class WrongState(Exception):  # noqa: N818  # answered as 409
    pass


def move(review: Review, to: ReviewState, now: datetime) -> None:
    here = ReviewState(review.state)
    if to not in ALLOWED[here]:
        raise WrongState(f"a review in state {here.value} cannot become {to.value}")
    review.state = to.value
    review.waiting_since = now if to in WAITING else None
    if to in (S.RELEASED, S.REJECTED):
        review.closed_at = now


def close_deleted(review: Review, now: datetime) -> None:
    """The document is gone, so the review ends from any open state (spec, edge cases)."""
    if ReviewState(review.state) in OPEN_STATES:
        review.state = S.REJECTED.value
        review.waiting_since = None
        review.closed_at = now


def require_waiting(review: Review) -> None:
    if ReviewState(review.state) not in WAITING:
        raise WrongState(f"the review is {review.state}")
