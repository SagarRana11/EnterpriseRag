"""Maximal Marginal Relevance (FR-RET-05): greedily pick the item with the best
`lam * relevance - (1 - lam) * max similarity to the items already picked`, so near-duplicate
chunks do not fill the result. Pure; cosine similarity of the dense vectors."""

import math
from collections.abc import Sequence


def _cosine(a: Sequence[float], b: Sequence[float]) -> float:
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(x * x for x in b))
    if na == 0 or nb == 0:
        return 0.0
    return sum(x * y for x, y in zip(a, b, strict=True)) / (na * nb)


def mmr(
    relevance: Sequence[float], vectors: Sequence[Sequence[float]], k: int, lam: float
) -> list[int]:
    """Indexes of the selected items, in selection order."""
    remaining = list(range(len(relevance)))
    picked: list[int] = []
    while remaining and len(picked) < k:
        best = max(
            remaining,
            key=lambda i: (
                lam * relevance[i]
                - (1 - lam) * max((_cosine(vectors[i], vectors[j]) for j in picked), default=0.0),
                -i,
            ),
        )
        picked.append(best)
        remaining.remove(best)
    return picked
