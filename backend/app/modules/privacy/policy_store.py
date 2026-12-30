"""Stored policies and categories (FR-PII-03 to FR-PII-05)."""

import uuid
from collections.abc import Mapping, Sequence

from app.modules.privacy.models import Category, Policy
from app.modules.privacy.policy import ENTITIES, LOCKED, NO_PARTIAL, PLATFORM_RULES, PolicySet
from app.modules.privacy.repository import PrivacyRepository
from app.modules.privacy.schemas import (
    Action,
    EntityInfo,
    Level,
    PolicyOut,
    Rule,
    general_category_id,
)

START_CATEGORIES = ("HR", "Customer/KYC", "Contract", "Financial", "Policy/Public")

Pins = dict[str, int]


def _category_id(tenant_id: uuid.UUID, name: str) -> uuid.UUID:
    return uuid.uuid5(tenant_id, f"pii-category:{name.lower()}")


async def categories(repo: PrivacyRepository, tenant_id: uuid.UUID) -> list[Category]:
    """The start categories are made when they are first needed; their ids are fixed, so two
    requests at once cannot make them twice."""
    found = await repo.categories(tenant_id)
    if found:
        return found
    rows = [(general_category_id(tenant_id), "General", True)]
    rows += [(_category_id(tenant_id, n), n, False) for n in START_CATEGORIES]
    await repo.seed_categories(
        [
            {"id": i, "tenant_id": tenant_id, "name": n, "general": g, "enabled": True}
            for i, n, g in rows
        ]
    )
    await repo.commit()
    return await repo.categories(tenant_id)


def scope_of(
    level: Level, tenant_id: uuid.UUID, category_id: uuid.UUID | None
) -> tuple[uuid.UUID | None, Level, uuid.UUID | None]:
    return (
        None if level == Level.PLATFORM else tenant_id,
        level,
        category_id if level == Level.CATEGORY else None,
    )


def rules_of(row: Policy | None, level: Level) -> tuple[Sequence[Rule], Mapping[str, Action]]:
    if row is None:
        # Version 0 of the platform is the policy in the code; the others start empty.
        return (PLATFORM_RULES, LOCKED) if level == Level.PLATFORM else ((), {})
    return (
        [Rule.model_validate(r) for r in row.rules],
        {e: Action(a) for e, a in row.locks.items()},
    )


def policy_out(row: Policy | None, level: Level, category_id: uuid.UUID | None) -> PolicyOut:
    rules, locks = rules_of(row, level)
    return PolicyOut(
        level=level,
        category_id=category_id,
        version=row.version if row else 0,
        rules=list(rules),
        locks=dict(locks),
        created_by=row.created_by if row else None,
        created_at=row.created_at if row else None,
    )


def entity_infos(locks: Mapping[str, Action]) -> list[EntityInfo]:
    return [
        EntityInfo(entity=e, partial=e not in NO_PARTIAL, locked=locks.get(e)) for e in ENTITIES
    ]


LEVELS = (Level.PLATFORM, Level.ORGANISATION, Level.CATEGORY)


async def load(
    repo: PrivacyRepository,
    tenant_id: uuid.UUID,
    category_id: uuid.UUID,
    pins: Mapping[str, int] | None = None,
) -> tuple[PolicySet, Pins]:
    """The policies now, or those of the versions in `pins` (AC-PII-02)."""
    parts = {}
    used: Pins = {}
    for level in LEVELS:
        wanted = None if pins is None else pins.get(level.value, 0)
        row = (
            None
            if wanted == 0
            else await repo.policy(*scope_of(level, tenant_id, category_id), version=wanted)
        )
        if wanted and row is None:
            raise LookupError(f"{level.value} policy version {wanted}")
        used[level.value] = row.version if row else 0
        parts[level] = rules_of(row, level)
    platform, locks = parts[Level.PLATFORM]
    return (
        PolicySet(
            platform=platform,
            locks=locks,
            organisation=parts[Level.ORGANISATION][0],
            category=parts[Level.CATEGORY][0],
        ),
        used,
    )
