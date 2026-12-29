"""HTTP routes for the agent module."""

from fastapi import APIRouter

router = APIRouter(prefix="/agent", tags=["agent"])
