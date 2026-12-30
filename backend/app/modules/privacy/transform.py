"""What each action does to a value (FR-PII-06, FR-PII-07). Pure."""

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from app.modules.privacy.schemas import Action

SHOWN = 4
MIN_PARTIAL = 8
# As `core.guardrails.pii.mask`: a name wrapped over two lines gets one tag.
_SAME_TAG = re.compile(r" +\n?")


def tag(entity: str) -> str:
    return f"<{entity}>"


def normal(value: str) -> str:
    """FR-PII-07: equal values, ignoring case and spacing."""
    return "".join(value.casefold().split())


def partial(entity: str, value: str) -> str:
    if entity == "EMAIL_ADDRESS":
        name, at, domain = value.partition("@")
        return f"{name[0]}***@{domain}" if at and len(name) > 1 and domain else tag(entity)
    if entity == "IN_UPI_ID":
        _, at, bank = value.rpartition("@")
        return f"***@{bank}" if at and bank else tag(entity)
    letters = [i for i, c in enumerate(value) if c.isalnum()]
    if len(letters) < MIN_PARTIAL:
        return tag(entity)
    hidden = set(letters[:-SHOWN])
    return "".join("X" if i in hidden else c for i, c in enumerate(value))


class Aliases:
    """Numbers per type in reading order; one instance per rendered document."""

    def __init__(self, code: str) -> None:
        self._code = code
        self._numbers: dict[tuple[str, str], int] = {}
        self._last: dict[str, int] = {}

    def alias(self, entity: str, value: str) -> str:
        key = (entity, normal(value))
        if key not in self._numbers:
            self._last[entity] = self._last.get(entity, 0) + 1
            self._numbers[key] = self._last[entity]
        return f"{entity}_{self._numbers[key]}-{self._code}"


def replacement(entity: str, action: Action, value: str, aliases: Aliases) -> str | None:
    """None: the value stays."""
    if action == Action.KEEP:
        return None
    if action == Action.PARTIAL:
        return partial(entity, value)
    if action == Action.ALIAS:
        return aliases.alias(entity, value)
    return tag(entity)


@dataclass(frozen=True)
class Edit:
    start: int
    end: int
    text: str


def merge(text: str, edits: Iterable[Edit]) -> list[Edit]:
    """Neighbours with the same tag become one. `edits` are in order and do not overlap."""
    out: list[Edit] = []
    for e in edits:
        last = out[-1] if out else None
        if (
            last is not None
            and last.text == e.text
            and e.text.startswith("<")
            and _SAME_TAG.fullmatch(text[last.end : e.start])
        ):
            out[-1] = Edit(last.start, e.end, e.text)
        else:
            out.append(e)
    return out


def apply(text: str, merged: Sequence[Edit], start: int = 0, end: int | None = None) -> str:
    """The part of `text` from `start` to `end`; no edit crosses either border."""
    stop = len(text) if end is None else end
    out: list[str] = []
    at = start
    for e in merged:
        if start <= e.start and e.end <= stop:
            out += [text[at : e.start], e.text]
            at = e.end
    return "".join([*out, text[at:stop]])
