"""Temporary identifiers (FR-PII-10, FR-PII-29): a cloud provider gets `<PERSON#1>` instead of a
name, and the name is put back in what returns. The table lives for one call or one chat turn and
is never stored or logged (BR-PII-10)."""

import re
from collections.abc import Collection, Sequence

from app.core.guardrails.pii import Detection

IDENTIFIER = re.compile(r"<([A-Z][A-Z_]*)#(\d+)>")
# The start of an identifier at the end of a streamed piece.
_OPEN = re.compile(r"<(?:[A-Z][A-Z_]*(?:#\d*)?)?$")
_CUT = re.compile(r"<([A-Z][A-Z_]*)#\d*$")


class Identifiers:
    def __init__(self) -> None:
        self._by_value: dict[tuple[str, str], str] = {}
        self._values: dict[str, str] = {}

    def __len__(self) -> int:
        return len(self._values)

    def name(self, entity: str, value: str) -> str:
        key = (entity, " ".join(value.casefold().split()))
        if key not in self._by_value:
            name = f"<{entity}#{len(self._values) + 1}>"
            self._by_value[key] = name
            self._values[name] = value
        return self._by_value[key]

    def replace(self, text: str, detections: Sequence[Detection]) -> str:
        """`detections` are in order and do not overlap."""
        out: list[str] = []
        at = 0
        for d in detections:
            out += [text[at : d.start], self.name(d.entity, text[d.start : d.end])]
            at = d.end
        return "".join([*out, text[at:]])

    def restore(self, text: str) -> str:
        """An identifier that was never given out becomes a tag."""
        return IDENTIFIER.sub(lambda m: self._values.get(m[0], f"<{m[1]}>"), text)

    def restore_end(self, text: str) -> str:
        """The rest of a stream that may have ended inside an identifier."""
        return self.restore(_CUT.sub(r"<\1>", text))

    def known(self) -> Collection[str]:
        return self._values.keys()


def split_open(text: str) -> tuple[str, str]:
    """What can be restored now, and a possible half identifier that waits for the next piece."""
    m = _OPEN.search(text)
    return (text[: m.start()], text[m.start() :]) if m else (text, "")
