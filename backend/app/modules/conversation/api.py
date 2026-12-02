"""HTTP routes for the conversation module."""

from fastapi import APIRouter

router = APIRouter(prefix="/conversation", tags=["conversation"])
