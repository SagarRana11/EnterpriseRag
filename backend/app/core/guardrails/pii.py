"""PII redaction of text (FR-ING-11, FR-RET-11, D-0080). Presidio with spaCy `en_core_web_sm`
(D-0052), default recognizers and score threshold minus KEPT_TYPES (D-0051); each detected span
is replaced by `<ENTITY_TYPE>`. Shared by ingestion (parsed documents) and retrieval (the query
before it is sent to Cohere). Best effort until the milestone 7 guardrails layer."""

import asyncio
import threading
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Protocol

# D-0052: smaller model so Docling + Presidio fit the worker (D-0055).
SPACY_MODEL = "en_core_web_sm"
# D-0051, D-0052, D-0055: personal identifiers only; these Presidio types stay as text.
KEPT_TYPES = frozenset(
    {"DATE_TIME", "LOCATION", "URL", "NRP", "UUID", "MAC_ADDRESS", "ORGANIZATION"}
)


@dataclass(frozen=True)
class RedactedTexts:
    texts: list[str]
    # Entity types found (sorted, unique); never the values (NFR-ING-04, NFR-RET-04).
    entities: list[str]


class TextRedactor(Protocol):
    async def redact_texts(self, texts: Sequence[str]) -> RedactedTexts: ...


class PresidioTextRedactor:
    """Engines (spaCy model, ~0.5 GiB) load once per process (`warm_up` at start); analysis
    runs in a thread so the event loop stays free."""

    def __init__(self, language: str = "en") -> None:
        self._language = language
        self._engines: tuple[Any, Any] | None = None
        self._entities: list[str] = []
        self._lock = threading.Lock()
        # Not documented as safe for concurrent calls.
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
        """Load the model before the first call, not inside it."""
        await asyncio.to_thread(self._get)

    def _redact_one(self, text: str, found: set[str]) -> str:
        analyzer, anonymizer = self._get()
        results = analyzer.analyze(text=text, language=self._language, entities=self._entities)
        if not results:
            return text
        found.update(r.entity_type for r in results)
        out: str = anonymizer.anonymize(text=text, analyzer_results=results).text
        return out

    def _redact_sync(self, texts: list[str]) -> RedactedTexts:
        found: set[str] = set()
        cache: dict[str, str] = {}
        out = []
        for t in texts:
            # Repeated strings (e.g. section headings) are analysed once.
            if t not in cache:
                cache[t] = self._redact_one(t, found)
            out.append(cache[t])
        return RedactedTexts(texts=out, entities=sorted(found))

    async def redact_texts(self, texts: Sequence[str]) -> RedactedTexts:
        items = list(texts)

        def run() -> RedactedTexts:
            with self._run_lock:
                return self._redact_sync(items)

        return await asyncio.to_thread(run)
