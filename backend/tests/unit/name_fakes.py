"""Name finder fake (D-0212): unit tests run without the 1.3 GB name model."""

import re
from collections.abc import Sequence


class ListedNames:
    """Finds the listed strings; records what it was asked."""

    def __init__(self, *names: str) -> None:
        self._pattern = re.compile("|".join(map(re.escape, names))) if names else None
        self.asked: list[str] = []

    def warm_up(self) -> None: ...

    def find(self, texts: Sequence[str]) -> list[list[tuple[int, int]]]:
        self.asked += texts
        if self._pattern is None:
            return [[] for _ in texts]
        return [[m.span() for m in self._pattern.finditer(t)] for t in texts]
