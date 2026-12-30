"""Arq jobs of the privacy module (spec 023): evaluation, release and the sweep."""

import uuid
from typing import Any

from arq import cron
from arq.worker import func

from app.core.jobs import retryable
from app.modules.privacy.service import EVALUATE_JOB, RELEASE_JOB, PrivacyService

# As long as an ingest job: an old document is parsed again here (FR-PII-27).
EVALUATE_TIMEOUT_S = 900
RELEASE_TIMEOUT_S = 300
MAX_TRIES = 8


def _service(ctx: dict[str, Any]) -> PrivacyService:
    service: PrivacyService = ctx["privacy"]  # set by worker.py
    return service


@retryable
async def pii_evaluate(ctx: dict[str, Any], review_id: str) -> str:
    return await _service(ctx).evaluate(uuid.UUID(review_id))


@retryable
async def pii_release(ctx: dict[str, Any], review_id: str) -> str:
    return await _service(ctx).release(uuid.UUID(review_id))


async def pii_sweep(ctx: dict[str, Any]) -> dict[str, int]:
    return await _service(ctx).sweep()


PRIVACY_FUNCTIONS = [
    func(
        pii_evaluate,
        name=EVALUATE_JOB,
        keep_result=0,
        timeout=EVALUATE_TIMEOUT_S,
        max_tries=MAX_TRIES,
    ),
    func(
        pii_release,
        name=RELEASE_JOB,
        keep_result=0,
        timeout=RELEASE_TIMEOUT_S,
        max_tries=MAX_TRIES,
    ),
]
PRIVACY_CRON = [cron(pii_sweep, minute=set(range(2, 60, 5)), unique=True, timeout=240)]
