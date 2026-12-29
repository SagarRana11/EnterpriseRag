"""Which entities a question names, and which passages to show (FR-GRF-10). Pure."""

import re
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

from app.modules.graphrag.extract import key
from app.modules.graphrag.schemas import RelationType
from app.modules.graphrag.store import FoundRelation

_WORD = re.compile(r"[^\W_]+")
_MAX_WORDS = 30
_MAX_SEEDS = 8
_STOP = frozenset(
    "a about affected affects all an and any are as at be by can change changes connected do "
    "does every everything for from has have how i if in into is it its link linked list many "
    "me mention mentions must of on or other our please refer reference references refers "
    "related relate replace replaced replaces responsible say says show tell that the their "
    "them there these they this those to us was we were what when where which who whom whose "
    "why will with you your".split()
)


def _stem(word: str) -> str:
    return word[:-1] if len(word) > 3 and word.endswith("s") and not word.endswith("ss") else word


def question_words(question: str) -> list[str]:
    """Plain word tokens only: nothing the full-text query language would read as an operator."""
    words = [w for w in _WORD.findall(question.lower()) if w not in _STOP]
    both = [x for w in words for x in (w, _stem(w))]
    return list(dict.fromkeys(both))[:_MAX_WORDS]


def pick_seeds(question: str, candidates: Iterable[tuple[str, str]]) -> list[str]:
    """Entity uids the question really names: most words of the name are in the question, and
    a longer match beats a single common word such as "policy"."""
    asked = {_stem(w) for w in question_words(question)}
    scored = []
    for uid, name in candidates:
        words = [_stem(w) for w in _WORD.findall(name.lower()) if w not in _STOP]
        hit = sum(w in asked for w in words)
        # LC-POL-001 is not LC-POL-009: a number in a name must be asked for.
        if any(w not in asked for w in words if any(ch.isdigit() for ch in w)):
            continue
        if hit and hit / len(words) >= 0.6:
            scored.append((hit, hit / len(words), uid))
    if not scored:
        return []
    best = max(hit for hit, *_ in scored)
    ranked = sorted((s for s in scored if s[0] * 2 > best), key=lambda s: (-s[0], -s[1], s[2]))
    return [uid for *_, uid in ranked[:_MAX_SEEDS]]


@dataclass
class PassageRef:
    document_id: uuid.UUID
    version_id: uuid.UUID
    department_id: uuid.UUID
    chunk_index: int
    text_hash: str
    score: int = 0
    relations: list[FoundRelation] = field(default_factory=list)


def rank_passages(hops: Sequence[Sequence[FoundRelation]]) -> list[PassageRef]:
    """Best first. A stated link counts more than a mention, a near one more than a far one.
    Every document gives its best passage before any gives a second: a question about what is
    connected is mostly answered by several documents."""
    found: dict[tuple[uuid.UUID, str], PassageRef] = {}
    seen: set[tuple[object, ...]] = set()
    for hop, relations in enumerate(hops):
        for r in relations:
            # By name: a document in two departments has the same relation in both.
            same = (key(r.source), r.type, key(r.target), r.document_id, r.text_hash)
            if same in seen:
                continue
            seen.add(same)
            ref = found.setdefault(
                (r.document_id, r.text_hash),
                PassageRef(
                    r.document_id, r.version_id, r.department_id, r.chunk_index, r.text_hash
                ),
            )
            ref.relations.append(r)
            ref.score += 1 if r.type == RelationType.MENTIONS else (4 if hop == 0 else 2)
    ranked = sorted(found.values(), key=lambda p: (-p.score, str(p.document_id), p.chunk_index))
    turn: dict[uuid.UUID, int] = {}
    rounds: list[tuple[int, int, PassageRef]] = []
    for n, p in enumerate(ranked):
        turn[p.document_id] = turn.get(p.document_id, -1) + 1
        rounds.append((turn[p.document_id], n, p))
    return [p for *_, p in sorted(rounds, key=lambda x: x[:2])]
