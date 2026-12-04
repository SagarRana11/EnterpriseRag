from typing import Any


async def ping(ctx: dict[str, Any]) -> str:
    """Worker liveness job (FR-FND-05)."""
    return "pong"
