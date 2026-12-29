"""Helpers for live tests of derived stores (specs 018, 019): a document reader over an
in-memory set of documents, and scopes."""

import uuid

from app.modules.access.schemas import Classification, Scope, ScopeEntry
from tests.unit.chunking_fakes import FakeReader


def scope(*departments: uuid.UUID, up_to: Classification = Classification.INTERNAL) -> Scope:
    order = list(Classification)
    allowed = tuple(order[: order.index(up_to) + 1])
    return Scope(
        entries=tuple(ScopeEntry(department_id=d, classifications=allowed) for d in departments)
    )


__all__ = ["FakeReader", "scope"]
