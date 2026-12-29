"""State of picked Drive files between the click and their document (FR-ING-19)."""

import logging
import uuid
from typing import Any

from app.modules.ingestion.schemas import GdriveImportOut

IMPORT_LOG_TTL_S = 24 * 3600  # FR-ING-19: kept for a day after the last change

log = logging.getLogger(__name__)


def _key(tenant_id: uuid.UUID) -> str:
    return f"gdrive-imports:{tenant_id}"


class RedisImportLog:
    """One hash per tenant, one field per Drive file id: the latest import of a file wins."""

    def __init__(self, redis: Any) -> None:
        self._redis = redis

    async def put(self, tenant_id: uuid.UUID, items: list[GdriveImportOut]) -> None:
        """Best effort: a lost progress note never fails the import itself."""
        if not items:
            return
        try:
            await self._redis.hset(
                _key(tenant_id), mapping={i.file_id: i.model_dump_json() for i in items}
            )
            await self._redis.expire(_key(tenant_id), IMPORT_LOG_TTL_S)
        except Exception as exc:
            log.warning("gdrive_import_log_failed", extra={"error": type(exc).__name__})

    async def all(self, tenant_id: uuid.UUID) -> list[GdriveImportOut]:
        rows = await self._redis.hgetall(_key(tenant_id))
        return [GdriveImportOut.model_validate_json(v) for v in rows.values()]
