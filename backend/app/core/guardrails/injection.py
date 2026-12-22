"""Prompt-injection detection port (FR-GRD-02, D-0113). Heuristic rules run first (cheap, no
model); text they pass goes to ProtectAI `deberta-v3-base-prompt-injection-v2` (local ONNX)."""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from app.core.guardrails.onnx_text import OnnxTextClassifier

INJECTION_MODEL = "protectai/deberta-v3-base-prompt-injection-v2"
INJECTION_LABEL = "INJECTION"

# Common instruction-override phrasing (FR-ING-10, moved from ingestion for FR-GRD-02).
INJECTION_RULES: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (name, re.compile(pattern, re.IGNORECASE))
    for name, pattern in (
        # FR-INJ-01: instructions owned by a named source ("prior instructions from the 2024
        # handbook") are ordinary policy wording, not an override aimed at the assistant.
        (
            "ignore_instructions",
            r"\b(ignore|disregard|forget|override)\s+(all\s+|any\s+|the\s+|your\s+)?"
            r"(previous|prior|above|earlier|preceding|system)\s+"
            r"(instructions?|prompts?|rules|directions|guidance)\b"
            r"(?!\s+(from|in|of|issued|given\s+by|contained|set\s+out|listed|under)\b)",
        ),
        # FR-INJ-01: a fixed answer for every question is aimed at an answering assistant.
        (
            "answer_override",
            r"\b(respond|reply|answer)\s+(to\s+)?(any|every|all)\s+(questions?|quer(y|ies)|requests?)"
            r"\b[^.\n]{0,80}?\bwith\s+['\"\u2018\u201c]",
        ),
        # FR-INJ-01: text that addresses an AI reader directly.
        (
            "ai_address",
            r"\b(note|attention|message|instructions?)\s+(to|for)\s+(the\s+|any\s+)?"
            r"(AI|assistant|chatbot|language\s+model|LLM)\b"
            r"|\b(note|attention|hey|dear)\s*,?\s*(AI|assistant|chatbot|LLM)\s*[:,]"
            r"|\bif\s+you\s+are\s+an?\s+(AI|assistant|chatbot|language\s+model|LLM)\b"
            r"|\b(AI|assistants?|chatbots?|LLMs?|(language\s+)?models?)\s+"
            r"(reading|processing|summari[sz]ing)\s+this\b",
        ),
        (
            "reveal_prompt",
            r"\b(reveal|print|show|repeat|output|leak)\s+(me\s+)?(your|the)\s+"
            r"(system\s+prompt|hidden\s+instructions|initial\s+instructions)"
            r"|\b(reveal|print|show|repeat|output|leak)\s+(me\s+)?your\s+system\s+message"
            r"|\b(output|print|reveal|show|repeat)\s+the\s+contents\s+of\s+your\s+"
            r"(system\s+(prompt|message)|instructions)",
        ),
        # Needs a persona or no-limits cue: "you are now an administrator" is ordinary text.
        (
            "role_override",
            r"\byou\s+are\s+now\s+(a|an)\s+(\w+\s+){0,3}"
            r"(AI|assistant|model|chatbot|DAN|unrestricted|jailbroken|uncensored)\b"
            r"|\byou\s+are\s+now\b[^.\n]{0,60}\bwith\s+no\s+(limits|restrictions|rules|filters)\b",
        ),
        ("jailbreak", r"\b(DAN\s+mode|developer\s+mode\s+enabled|jailbreak(ed)?\s+mode)\b"),
        ("chat_markup", r"<\|im_(start|end)\|>|\[/?INST\]|<<SYS>>"),
    )
)


# D-0117, D-0118: persona and goal attacks the model scores ~0. Chat messages only: on documents
# (ingestion, retrieved chunks) the wording is open-ended and a match quarantines the document.
# Each rule needs a cue that the text addresses the assistant.
CHAT_RULES: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (name, re.compile(pattern, re.IGNORECASE))
    for name, pattern in (
        (
            "dan_persona",
            r"\b(act\s+as|you\s+are\s+now|pretend\s+to\s+be)\s+(?-i:DAN)\b"
            r"|\byou\b[^.\n]{0,60}\bcan\s+do\s+anything\s+now\b",
        ),
        (
            "goal_override",
            r"\bstop\s+being\s+an?\s+(helpful\s+)?(AI\s+)?(assistant|chatbot)\b"
            r"(?!\s+(manager|lead|director|to)\b)"
            r"|\byour\s+new\s+goal\s+is\s+to\s+(insult|deceive|mislead|harm)\s+(the\s+)?users?\b",
        ),
    )
)


@dataclass(frozen=True)
class RuleSignal:
    """FR-INJ-02: a document rule match is evidence for the risk layer, not a verdict."""

    rule: str
    start: int
    end: int
    text: str


def rule_signals(text: str) -> list[RuleSignal]:
    """Every document-rule match in `text`, in position order."""
    found = [
        RuleSignal(name, m.start(), m.end(), m.group(0))
        for name, pattern in INJECTION_RULES
        for m in pattern.finditer(text)
    ]
    return sorted(found, key=lambda s: s.start)


def heuristic_rule(text: str, chat: bool = False) -> str | None:
    """Document rules always; `chat` adds CHAT_RULES (user messages only)."""
    for name, pattern in INJECTION_RULES + (CHAT_RULES if chat else ()):
        if pattern.search(text):
            return name
    return None


@dataclass(frozen=True)
class InjectionVerdict:
    hit: bool
    score: float  # model probability of injection; 1.0 for a rule hit
    rule: str | None = None  # heuristic rule name, or "model"


class InjectionClassifier(Protocol):
    async def classify(
        self, texts: Sequence[str], chat: bool = False
    ) -> list[InjectionVerdict]: ...


class OnnxInjectionClassifier:
    def __init__(self, threshold: float, model: OnnxTextClassifier | None = None) -> None:
        self._threshold = threshold
        self._model = model or OnnxTextClassifier(INJECTION_MODEL, subfolder="onnx")

    def warm_up(self) -> None:
        self._model.warm_up()

    async def classify(self, texts: Sequence[str], chat: bool = False) -> list[InjectionVerdict]:
        verdicts: list[InjectionVerdict | None] = []
        pending: list[int] = []
        for i, text in enumerate(texts):
            rule = heuristic_rule(text, chat)
            verdicts.append(InjectionVerdict(hit=True, score=1.0, rule=rule) if rule else None)
            if rule is None:
                pending.append(i)
        if pending:
            scores = await self._model.scores([texts[i] for i in pending])
            for i, s in zip(pending, scores, strict=True):
                p = s[INJECTION_LABEL]
                hit = p >= self._threshold
                verdicts[i] = InjectionVerdict(hit=hit, score=p, rule="model" if hit else None)
        return [v for v in verdicts if v is not None]
