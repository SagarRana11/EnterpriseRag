"""Approved values (FR-PII-28, FR-PII-29): personal data that stands in text a reviewer released
goes to a provider and into the answer as it is. Everything else becomes a temporary identifier
on the way out and a tag in the answer. The state lives for one chat turn and is never stored or
logged (BR-PII-10)."""

import contextlib
import re
import uuid
from collections.abc import Awaitable, Callable, Iterable, Iterator, Sequence
from contextvars import ContextVar

from app.core.guardrails.identifiers import Identifiers
from app.core.guardrails.pii import Detection, TextRedactor, mask

# (document, version) pairs of a tenant → those that were released through review.
DocumentVersionRef = tuple[uuid.UUID, int]
Reviewed = Callable[
    [uuid.UUID, Sequence[DocumentVersionRef]], Awaitable[frozenset[DocumentVersionRef]]
]


def _plain(text: str) -> str:
    return " ".join(text.casefold().split())


class KeptValues:
    def __init__(self, identifiers: Identifiers | None = None) -> None:
        self.identifiers = identifiers or Identifiers()
        self._texts: dict[str, None] = {}

    def approve(self, texts: Iterable[str]) -> None:
        """`texts` must come from versions released through review."""
        self._texts.update(dict.fromkeys(_plain(t) for t in texts if t))

    @property
    def empty(self) -> bool:
        return not self._texts

    def approves(self, value: str) -> bool:
        plain = _plain(value)
        if not plain:
            return False
        whole = re.compile(rf"(?<!\w){re.escape(plain)}(?!\w)")
        return any(plain in t and whole.search(t) for t in self._texts)

    def others(self, text: str, detections: Sequence[Detection]) -> list[Detection]:
        return [d for d in detections if not self.approves(text[d.start : d.end])]


_turn: ContextVar[KeptValues | None] = ContextVar("kept_values", default=None)


def current() -> KeptValues | None:
    return _turn.get()


@contextlib.contextmanager
def use(kept: KeptValues) -> Iterator[None]:
    token = _turn.set(kept)
    try:
        yield
    finally:
        _turn.reset(token)


async def mask_others(redactor: TextRedactor, text: str) -> str:
    """For what is shown: tags in place of values that nobody approved."""
    kept = current()
    if kept is None or kept.empty:
        return (await redactor.redact_texts([text])).texts[0]
    (found,) = (await redactor.detect_texts([text])).detections
    return mask(text, kept.others(text, found))


async def identify_others(
    redactor: TextRedactor, texts: Sequence[str], kept: KeptValues
) -> list[str]:
    """For what leaves the platform: identifiers in place of values that nobody approved."""
    found = (await redactor.detect_texts(texts)).detections
    return [
        kept.identifiers.replace(t, kept.others(t, d)) for t, d in zip(texts, found, strict=True)
    ]
