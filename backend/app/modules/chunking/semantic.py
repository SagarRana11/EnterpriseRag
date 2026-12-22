"""Semantic boundaries inside a section (FR-CK2-09): a new topic starts where the cosine
similarity of neighbouring text elements drops below the threshold."""

import math
from collections.abc import Sequence

from app.modules.ingestion.schemas import ParsedElement


def _cosine(a: Sequence[float], b: Sequence[float]) -> float | None:
    na, nb = math.sqrt(sum(x * x for x in a)), math.sqrt(sum(x * x for x in b))
    if na == 0 or nb == 0:
        return None
    return sum(x * y for x, y in zip(a, b, strict=True)) / (na * nb)


def semantic_breaks(
    elements: Sequence[ParsedElement], vectors: Sequence[Sequence[float]], threshold: float
) -> frozenset[int]:
    """Indices into `elements` that start a new chunk; only between two text elements of the
    same section, so tables, figures and headings keep their own rules."""
    out: set[int] = set()
    for i in range(1, len(elements)):
        a, b = elements[i - 1], elements[i]
        if a.kind != "text" or b.kind != "text" or a.section != b.section:
            continue
        sim = _cosine(vectors[i - 1], vectors[i])
        if sim is not None and sim < threshold:
            out.add(i)
    return frozenset(out)
