"""PII redaction of parsed text (FR-ING-11, D-0039, C-ARCH-3). Presidio with spaCy
`en_core_web_sm` (D-0052), default recognizers and score threshold minus KEPT_TYPES (D-0051);
each detected span is
replaced by `<ENTITY_TYPE>`. The original in object storage is never changed. Best effort until
the milestone 7 guardrails (plan risks)."""

import asyncio
import threading
from dataclasses import dataclass
from typing import Any, Protocol

from app.modules.ingestion.schemas import ParsedDocument, ParsedElement

# D-0052: smaller model so Docling + Presidio fit the worker (D-0055).
SPACY_MODEL = "en_core_web_sm"
# D-0051, D-0052, D-0055: personal identifiers only; these Presidio types stay as text.
KEPT_TYPES = frozenset(
    {"DATE_TIME", "LOCATION", "URL", "NRP", "UUID", "MAC_ADDRESS", "ORGANIZATION"}
)


@dataclass(frozen=True)
class Redacted:
    document: ParsedDocument
    # Entity types found (sorted, unique); never the values (NFR-ING-04).
    entities: list[str]


class PiiRedactor(Protocol):
    async def redact(self, document: ParsedDocument) -> Redacted: ...


class PresidioRedactor:
    """Engines (spaCy model, ~0.5 GiB) load once per process (`warm_up` at worker start);
    analysis runs in a thread so the worker event loop stays free."""

    def __init__(self, language: str = "en") -> None:
        self._language = language
        self._engines: tuple[Any, Any] | None = None
        self._entities: list[str] = []
        self._lock = threading.Lock()
        # Not documented as safe for concurrent calls; Arq runs several jobs per worker.
        self._run_lock = threading.Lock()

    def _get(self) -> tuple[Any, Any]:
        with self._lock:
            if self._engines is None:
                from presidio_analyzer import AnalyzerEngine
                from presidio_analyzer.nlp_engine import NlpEngineProvider
                from presidio_anonymizer import AnonymizerEngine

                nlp = NlpEngineProvider(
                    nlp_configuration={
                        "nlp_engine_name": "spacy",
                        "models": [{"lang_code": self._language, "model_name": SPACY_MODEL}],
                    }
                ).create_engine()
                analyzer = AnalyzerEngine(nlp_engine=nlp, supported_languages=[self._language])
                self._entities = sorted(
                    set(analyzer.get_supported_entities(self._language)) - KEPT_TYPES
                )
                self._engines = (analyzer, AnonymizerEngine())  # type: ignore[no-untyped-call]
            return self._engines

    async def warm_up(self) -> None:
        """Load the model before the first job, not inside it."""
        await asyncio.to_thread(self._get)

    def _redact_text(self, text: str, found: set[str]) -> str:
        analyzer, anonymizer = self._get()
        results = analyzer.analyze(text=text, language=self._language, entities=self._entities)
        if not results:
            return text
        found.update(r.entity_type for r in results)
        # Default operator: replace each span with `<ENTITY_TYPE>`.
        out: str = anonymizer.anonymize(text=text, analyzer_results=results).text
        return out

    def _redact_sync(self, document: ParsedDocument) -> Redacted:
        found: set[str] = set()
        cache: dict[str, str] = {}

        def red(text: str) -> str:
            # Section paths repeat heading texts: redact each distinct string once.
            if text not in cache:
                cache[text] = self._redact_text(text, found)
            return cache[text]

        elements = [
            ParsedElement(
                kind=e.kind, text=red(e.text), page=e.page, section=[red(s) for s in e.section]
            )
            for e in document.elements
        ]
        return Redacted(
            document=document.model_copy(update={"elements": elements}),
            entities=sorted(found),
        )

    async def redact(self, document: ParsedDocument) -> Redacted:
        def run() -> Redacted:
            with self._run_lock:
                return self._redact_sync(document)

        return await asyncio.to_thread(run)
