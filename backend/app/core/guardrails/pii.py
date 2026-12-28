"""PII redaction of text (FR-ING-11, FR-RET-11, D-0080). Presidio with spaCy `en_core_web_sm`
(D-0052), default recognizers and score threshold minus KEPT_TYPES (D-0051); each detected span
is replaced by `<ENTITY_TYPE>`. Shared by ingestion (parsed documents) and retrieval (the query
before it is sent to Cohere). Best effort until the milestone 7 guardrails layer.

D-0138: Indian identifiers (PAN, Aadhaar, UPI ID, IFSC) are detected too; weak matches under
MIN_SCORE are ignored; a PERSON match must look like a name; no match may cross a table cell
or a line, and markdown table rows are analysed cell by cell so redaction never breaks a row.

D-0188: headings, terms, company names, clause and circular numbers and toll-free numbers are
kept; the rules look at the form of the match and at the rest of the document."""

import asyncio
import re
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

# D-0138: Presidio's pattern recognizers report context-free guesses at 0.01-0.05 (a bare
# 12-digit number as US_DRIVER_LICENSE); a context word lifts a real hit to 0.4 or more.
MIN_SCORE = 0.4
# D-0138: a UPI ID is handle@psp; an e-mail's domain has a dot, a PSP handle never does.
_UPI = r"\b[A-Za-z0-9][A-Za-z0-9._-]{1,255}@[A-Za-z][A-Za-z0-9]{1,63}\b(?![.@][A-Za-z0-9])"
# RBI format: 4 bank letters, a zero, 6 branch characters.
_IFSC = r"\b[A-Z]{4}0[A-Z0-9]{6}\b"
# D-0138: spaCy tags codes such as RSK-003 or "Rs 4,99,000" as PERSON; names have no digits
# and no punctuation beyond . ' -, and at least two words (a lone capitalised word in a
# table cell, "Alert", is far more often a label than a name).
_WORD = r"[^\W\d_]+(?:[.'\-][^\W\d_]+)*\.?"
_NAME = re.compile(rf"^{_WORD}(?:\s+{_WORD})+$")
_TABLE_ROW = re.compile(r"^\s*\|.*\|\s*$")


# D-0188: numbers that only organisations have. A separator or the leading 1 is required,
# because an Indian mobile number can start with the same digits (8885551234).
_SERVICE_PHONE = re.compile(
    r"^(?:"
    r"\+?1[-. ]?\(?8(?:00|33|44|55|66|77|88)\)?[-. ]?\d{3}[-. ]?\d{4}"  # US, with country code
    r"|\(?8(?:00|33|44|55|66|77|88)\)?[-. ]\d{3}[-. ]\d{4}"  # US, as 800-900-0001
    r"|18[06]0[- ]\d[\d -]{2,9}\d"  # India 1800 and 1860
    r"|(?:\+44 ?(?:\(0\) ?)?|0)(?:80[08]|3\d\d|84[345])[- ]\d[\d -]{4,8}\d"  # UK
    r")$"
)
# A circular or document number such as 05319-2024.
_REFERENCE = re.compile(r"^\d{4,6}-(?:19|20)\d{2}$")
_PAN = re.compile(r"^[A-Z]{5}\d{4}[A-Z]$", re.I)
# Handles people write in any case; others count as UPI only in lower case (not "Bank@Post").
_UPI_BANKS = frozenset(
    {"apl", "axl", "ibl", "okaxis", "okhdfcbank", "okicici", "oksbi", "paytm", "upi", "ybl"}
)
_COMPANY = r"(?i:Limited|Ltd|Plc|LLP|LLC|Inc|GmbH|Building\s+Society)\b"
# The rest of a company name after the match; every word on the way is capitalised.
_COMPANY_TAIL = re.compile(rf"^(?:\s+\(?[A-Z][\w&.]*\)?){{0,3}}?\s+(?:{_COMPANY}|Society\b)")
_HAS_COMPANY = re.compile(rf"\b{_COMPANY}")
_INITIAL = re.compile(r"^[A-Z]\.$")
# Roman numerals and codes such as "I-C"; a name has none, apart from its initials.
_CODE = re.compile(r"^(?:[IVX]+|[A-Z])(?:-[A-Z])?$")
_LOWER_WORD = re.compile(r"(?<!\w)[^\W\d_A-Z][^\W\d_]*(?:['\-][^\W\d_]+)*(?!\w)")
# An address or a link holds names in lower case: john.smith@example.com, /team/john-smith.
_ADDRESS = re.compile(r"\S*[@/\\]\S*|\S+\.\S+")


def _is_term(name: str, text: str, start: int, common: frozenset[str]) -> bool:
    """D-0188: the match is a heading or a term, not a person: the same document writes each of
    its words in lower case too. Names keep their capitals everywhere."""
    words = name.split()
    if any(_CODE.match(w) for w in words):
        return True
    if _INITIAL.match(words[0]):
        # "C. Overdrafts" opens a line as a list marker; elsewhere "C. Price" is a person.
        if text[:start].rpartition("\n")[2].strip():
            return False
        words = words[1:]
    # "KYC Number": an acronym says nothing, the other words decide.
    plain = [w for w in words if not (w.isupper() and 2 <= len(w) <= 4)]
    return bool(plain) and all(w.lower().rstrip(".") in common for w in plain)


def _keep(
    entity: str,
    text: str,
    start: int,
    end: int,
    allow: re.Pattern[str] | None = None,
    common: frozenset[str] = frozenset(),
) -> bool:
    value = text[start:end]
    if "|" in value or "\n" in value:
        return False
    # FR-CK2-04: firm, product and brand terms (PII_ALLOW_TERMS) are never personal data.
    if allow is not None and allow.search(value):
        return False
    if entity == "PERSON":
        # FR-CK2-04: "the Meridora Wallet" is a product; every word of a name is capitalised.
        name = value.strip()
        if not _NAME.match(name) or not all(w[0].isupper() for w in name.split()):
            return False
        if _HAS_COMPANY.search(name) or _COMPANY_TAIL.match(text[end:]):
            return False
        return not _is_term(name, text, start, common)
    if entity in {"PHONE_NUMBER", "UK_NHS"}:
        number = value.strip()
        # Under 7 digits it is an amount or a count.
        if sum(c.isdigit() for c in number) < 7 or "/" in number or _REFERENCE.match(number):
            return False
        # The match may start after the country code: look at the whole number.
        before = re.search(r"\+?\d[-. ]$", text[:start])
        return not any(
            _SERVICE_PHONE.match(n) for n in (number, f"{before[0]}{number}" if before else number)
        )
    if entity == "IN_PAN":
        return bool(_PAN.match(value.strip()))
    if entity == "US_DRIVER_LICENSE":
        return sum(c.isdigit() for c in value) >= 4
    if entity == "IP_ADDRESS":
        # A clause number: 3.2.1.1.
        return re.fullmatch(r"\d(?:\.\d){3}", value.strip()) is None
    if entity == "IN_UPI_ID":
        bank = value.rpartition("@")[2]
        return bank == bank.lower() or bank.lower() in _UPI_BANKS
    return True


def _indian_recognizers() -> list[Any]:
    from presidio_analyzer import Pattern, PatternRecognizer
    from presidio_analyzer.predefined_recognizers import InAadhaarRecognizer, InPanRecognizer

    upi = PatternRecognizer(
        supported_entity="IN_UPI_ID",
        patterns=[Pattern("upi", _UPI, 0.6)],
        context=["upi", "vpa", "pay"],
    )
    ifsc = PatternRecognizer(
        supported_entity="IN_IFSC",
        patterns=[Pattern("ifsc", _IFSC, 0.6)],
        context=["ifsc", "bank", "branch"],
    )
    return [InPanRecognizer(), InAadhaarRecognizer(), upi, ifsc]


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

    def __init__(self, language: str = "en", allow_terms: Sequence[str] = ()) -> None:
        self._language = language
        terms = [re.escape(t.strip()) for t in allow_terms if t.strip()]
        # Whole words only: "Meridora" never shields a name that merely contains it.
        self._allow = re.compile(rf"\b(?:{'|'.join(terms)})\b", re.I) if terms else None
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
                for rec in _indian_recognizers():
                    analyzer.registry.add_recognizer(rec)
                self._entities = sorted(
                    set(analyzer.get_supported_entities(self._language)) - KEPT_TYPES
                )
                self._engines = (analyzer, AnonymizerEngine())  # type: ignore[no-untyped-call]
            return self._engines

    async def warm_up(self) -> None:
        """Load the model before the first call, not inside it."""
        await asyncio.to_thread(self._get)

    def _redact_one(self, text: str, found: set[str], common: frozenset[str]) -> str:
        if "|" in text and any(_TABLE_ROW.match(line) for line in text.split("\n")):
            return "\n".join(self._redact_line(line, found, common) for line in text.split("\n"))
        return self._redact_span(text, found, common)

    def _redact_line(self, line: str, found: set[str], common: frozenset[str]) -> str:
        if not _TABLE_ROW.match(line):
            return self._redact_span(line, found, common)
        # Cells alone: the pipes and the row shape are never part of a match.
        return "|".join(self._redact_span(cell, found, common) for cell in line.split("|"))

    def _redact_span(self, text: str, found: set[str], common: frozenset[str]) -> str:
        if not text.strip():
            return text
        analyzer, anonymizer = self._get()
        results = [
            r
            for r in analyzer.analyze(
                text=text,
                language=self._language,
                entities=self._entities,
                score_threshold=MIN_SCORE,
            )
            if _keep(r.entity_type, text, r.start, r.end, self._allow, common)
        ]
        if not results:
            return text
        found.update(r.entity_type for r in results)
        out: str = anonymizer.anonymize(text=text, analyzer_results=results).text
        return out

    def _redact_sync(self, texts: list[str]) -> RedactedTexts:
        found: set[str] = set()
        cache: dict[str, str] = {}
        common = frozenset(w for t in set(texts) for w in _LOWER_WORD.findall(_ADDRESS.sub(" ", t)))
        out = []
        for t in texts:
            # Repeated strings (e.g. section headings) are analysed once.
            if t not in cache:
                cache[t] = self._redact_one(t, found, common)
            out.append(cache[t])
        return RedactedTexts(texts=out, entities=sorted(found))

    async def redact_texts(self, texts: Sequence[str]) -> RedactedTexts:
        items = list(texts)

        def run() -> RedactedTexts:
            with self._run_lock:
                return self._redact_sync(items)

        return await asyncio.to_thread(run)
