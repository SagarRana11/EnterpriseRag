"""HTTP routes for the ingestion module."""

from fastapi import APIRouter

router = APIRouter(prefix="/ingestion", tags=["ingestion"])
