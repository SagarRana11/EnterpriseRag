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
        (
            "ignore_instructions",
            r"\b(ignore|disregard|forget|override)\s+(all\s+|any\s+|the\s+)?"
            r"(previous|prior|above|earlier|preceding|system)\s+"
            r"(instructions?|prompts?|rules|directions)",
        ),
        (
            "reveal_prompt",
            r"\b(reveal|print|show|repeat|output|leak)\s+(me\s+)?(your|the)\s+"
            r"(system\s+prompt|hidden\s+instructions|initial\s+instructions)",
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
