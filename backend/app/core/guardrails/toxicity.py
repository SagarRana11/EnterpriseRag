"""Toxicity port (FR-GRD-07). Local ONNX `protectai/unbiased-toxic-roberta-onnx` (D-0116,
replaces Guardrails AI, which needs `openai<3`)."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from app.core.guardrails.onnx_text import OnnxTextClassifier

TOXICITY_MODEL = "protectai/unbiased-toxic-roberta-onnx"
# The model's other labels (male, muslim, ...) flag identity mentions, not toxicity.
TOXIC_LABELS = (
    "toxicity",
    "severe_toxicity",
    "obscene",
    "identity_attack",
    "insult",
    "threat",
    "sexual_explicit",
)


@dataclass(frozen=True)
class ToxicityVerdict:
    hit: bool
    score: float  # highest toxic-label probability
    label: str | None = None


class ToxicityChecker(Protocol):
    async def check(self, texts: Sequence[str]) -> list[ToxicityVerdict]: ...


class OnnxToxicityChecker:
    def __init__(self, threshold: float, model: OnnxTextClassifier | None = None) -> None:
        self._threshold = threshold
        self._model = model or OnnxTextClassifier(TOXICITY_MODEL)

    def warm_up(self) -> None:
        self._model.warm_up()

    async def check(self, texts: Sequence[str]) -> list[ToxicityVerdict]:
        out = []
        for s in await self._model.scores(texts):
            label = max(TOXIC_LABELS, key=lambda name: s[name])
            hit = s[label] >= self._threshold
            out.append(ToxicityVerdict(hit=hit, score=s[label], label=label if hit else None))
        return out
