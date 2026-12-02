"""HTTP routes for the guardrails module."""

from fastapi import APIRouter

router = APIRouter(prefix="/guardrails", tags=["guardrails"])
