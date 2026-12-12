"""PII redaction of parsed documents (FR-ING-11, D-0039, C-ARCH-3) over the shared text redactor
in `app.core.guardrails.pii` (D-0080). The original in object storage is never changed."""

from dataclasses import dataclass
from typing import Protocol

from app.core.guardrails.pii import PresidioTextRedactor, TextRedactor
from app.modules.ingestion.schemas import ParsedDocument, ParsedElement


@dataclass(frozen=True)
class Redacted:
    document: ParsedDocument
    # Entity types found (sorted, unique); never the values (NFR-ING-04).
    entities: list[str]


class PiiRedactor(Protocol):
    async def redact(self, document: ParsedDocument) -> Redacted: ...


class PresidioRedactor:
    def __init__(self, text_redactor: TextRedactor | None = None) -> None:
        self._text = text_redactor or PresidioTextRedactor()

    async def warm_up(self) -> None:
        if isinstance(self._text, PresidioTextRedactor):
            await self._text.warm_up()

    async def redact(self, document: ParsedDocument) -> Redacted:
        # Element texts and section path parts, redacted in one batch.
        flat: list[str] = []
        for e in document.elements:
            flat.append(e.text)
            flat.extend(e.section)
        out = await self._text.redact_texts(flat)
        it = iter(out.texts)
        elements = []
        for e in document.elements:
            text = next(it)
            section = [next(it) for _ in e.section]
            elements.append(ParsedElement(kind=e.kind, text=text, page=e.page, section=section))
        return Redacted(
            document=document.model_copy(update={"elements": elements}), entities=out.entities
        )
