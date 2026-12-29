"""Settings builder for adapter tests (no env needed)."""

from typing import Any

from app.core.config import Settings


def make_settings(**kw: Any) -> Settings:
    base: dict[str, Any] = {
        "database_url": "x",
        "redis_url": "x",
        "qdrant_url": "http://q",
        "neo4j_url": "x",
        "neo4j_user": "x",
        "neo4j_password": "x",
        "jwt_secret": "x" * 32,
        "s3_endpoint_url": "x",
        "s3_access_key": "x",
        "s3_secret_key": "x",
        "clamav_host": "x",
        "embed_dim": 3,
        "embed_batch": 2,
    }
    return Settings(**{**base, **kw})
