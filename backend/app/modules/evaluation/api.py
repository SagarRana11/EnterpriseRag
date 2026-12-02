"""HTTP routes for the evaluation module."""

from fastapi import APIRouter

router = APIRouter(prefix="/evaluation", tags=["evaluation"])
