"""One revision of a review, computed from the review copy, the policies and what people decided.
Pure: the preview and the released text come from the same call (BR-PII-03)."""

import bisect
import re
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field, replace
from functools import cached_property
from typing import Any, Literal

from pydantic import BaseModel

from app.modules.ingestion.schemas import ParsedDocument, ParsedElement
from app.modules.privacy.policy import Decision, PolicySet
from app.modules.privacy.schemas import Action, Label, Level, Rule
from app.modules.privacy.transform import Aliases, Edit, apply, merge, normal, replacement

TITLE, FILE = "title", "file"
CHUNK_LINES = 60
CHUNK_CHARS = 12_000

Via = Literal["rule", "llm", "none"]


class Found(BaseModel):
    """One detection of the review copy; its place in the list is its id."""

    at: str
    entity: str
    start: int
    end: int
    score: float
    unit: str | None = None  # a table column, classified once
    label: Label = Label.UNKNOWN
    confidence: float = 0.0
    reason: str = ""
    via: Via = "none"


class ReviewCopy(BaseModel):
    """Stored encrypted. Holds the unmasked text; nothing of it goes to Postgres or a log."""

    title: str
    filename: str
    parsed: ParsedDocument
    detections: list[Found] | None = None  # None: not evaluated yet (quarantine)
    category_id: str | None = None  # the one the labels were made with

    @cached_property
    def texts(self) -> dict[str, str]:
        """Every text of the document once, in reading order. A section path repeats headings:
        it follows the heading element and is not a place of its own."""
        out = {TITLE: self.title, FILE: self.filename}
        headings = {e.text for e in self.parsed.elements if e.kind == "heading"}
        seen: set[str] = set()
        for n, e in enumerate(self.parsed.elements):
            for part in e.section:
                if part not in headings and part not in seen:
                    seen.add(part)
                    out[f"s{len(seen) - 1}"] = part
            out[f"e{n}"] = e.text
        return out

    @cached_property
    def section_at(self) -> dict[str, str]:
        """Section text -> the place that decides how it is written."""
        out: dict[str, str] = {}
        for at, text in self.texts.items():
            if at[0] == "s" or (at[0] == "e" and self.element(at).kind == "heading"):
                out.setdefault(text, at)
        return out

    def element(self, at: str) -> ParsedElement:
        return self.parsed.elements[int(at[1:])]


class Correction(BaseModel):
    """What a person changed. Positions and ids only, never the text (NFR-PII-04)."""

    id: str
    kind: Literal["wrong", "label", "mark"]
    ids: list[tuple[int, int]] = []  # ranges of detection ids, both ends included
    unit: str | None = None
    at: str | None = None
    start: int = 0
    end: int = 0
    entity: str | None = None
    label: Label | None = None
    user_id: str
    created_at: str
    request_id: str | None = None
    pending: bool = False


@dataclass(frozen=True)
class Item:
    id: int
    at: str
    entity: str
    start: int
    end: int
    value: str
    label: Label
    confidence: float
    reason: str
    unit: str | None
    action: Action
    level: Level
    # Needs an admin although someone may have corrected it (D-0218).
    unsure: bool = False
    uncertain: bool = False
    wrong: bool = False
    marked: bool = False
    mark: str | None = None  # the correction that marked it
    group: int = -1
    replacement: str | None = None

    @property
    def masked(self) -> bool:
        return not self.wrong and self.action != Action.KEEP


@dataclass(frozen=True)
class Rules:
    policy: PolicySet
    exceptions: Sequence[Rule] = ()
    min_confidence: float = 0.7
    llm_trusted: bool = False
    settled: bool = False  # an admin decided the uncertain detections

    def decide(self, entity: str, label: Label) -> Decision:
        return self.policy.excepted(entity, label, self.exceptions) or self.policy.decide(
            entity, label
        )

    def strictest(self, entity: str) -> Decision:
        return max((self.decide(entity, x) for x in Label), key=lambda d: d.action.strictness)

    def label_matters(self, entity: str) -> bool:
        return len({self.decide(entity, x).action for x in Label}) > 1

    def uncorrected(self, d: Found) -> Decision:
        return self.strictest(d.entity) if self.unsure(d) else self.decide(d.entity, d.label)

    def weakens_lock(self, found: Sequence[Found], c: "Correction") -> str | None:
        """BR-PII-02: a locked type that this correction opens, if there is one."""
        if c.kind == "mark":
            return None
        for n in ids_of(found, c):
            d = found[n]
            if self.policy.is_locked(d.entity) and (
                c.label is None
                or self.decide(d.entity, c.label).action.strictness
                < self.uncorrected(d).action.strictness
            ):
                return d.entity
        return None

    def unsure(self, d: Found) -> bool:
        """FR-PII-11. An exception makes the label matter as well."""
        return self.label_matters(d.entity) and (
            d.label == Label.UNKNOWN
            or d.confidence < self.min_confidence
            or d.via == "none"
            or (d.via == "llm" and not self.llm_trusted)
        )


@dataclass(frozen=True)
class Group:
    number: int
    items: list[Item]


@dataclass
class Result:
    copy: ReviewCopy
    items: list[Item]
    by_at: dict[str, list[Item]] = field(init=False)
    _edits: dict[str, tuple[list[Edit], list[int]]] = field(init=False, default_factory=dict)
    _starts: dict[str, list[int]] = field(init=False, default_factory=dict)

    def __post_init__(self) -> None:
        self.by_at = {}
        for i in self.items:
            self.by_at.setdefault(i.at, []).append(i)

    @cached_property
    def groups(self) -> list[Group]:
        out: dict[int, list[Item]] = {}
        for i in self.items:
            out.setdefault(i.group, []).append(i)
        return [Group(n, items) for n, items in out.items()]

    @property
    def uncertain(self) -> int:
        return sum(i.uncertain for i in self.items)

    @property
    def entities(self) -> list[str]:
        """Types that stand in the document, wrong ones apart."""
        return sorted({i.entity for i in self.items if not i.wrong})

    def counts(self) -> Counter[tuple[str, Label, Action, Level, bool, bool, bool]]:
        return Counter(
            (i.entity, i.label, i.action, i.level, i.uncertain, i.wrong, i.marked)
            for i in self.items
        )

    def edits(self, at: str) -> list[Edit]:
        return self._merged(at)[0]

    def _merged(self, at: str) -> tuple[list[Edit], list[int]]:
        if at not in self._edits:
            edits = merge(
                self.copy.texts[at],
                (
                    Edit(i.start, i.end, i.replacement)
                    for i in self.by_at.get(at, [])
                    if i.replacement is not None
                ),
            )
            self._edits[at] = edits, [e.start for e in edits]
        return self._edits[at]

    def piece(self, at: str, start: int, end: int) -> tuple[str, list[Item]]:
        """The text of one piece as it will be released, and what was found in it. Looks only at
        that piece: a sheet has tens of thousands of values (NFR-PII-02)."""
        edits, starts = self._merged(at)
        a, b = bisect.bisect_left(starts, start), bisect.bisect_left(starts, end)
        items = self.by_at.get(at, [])
        if at not in self._starts:
            self._starts[at] = [i.start for i in items]
        c, d = (bisect.bisect_left(self._starts[at], x) for x in (start, end))
        shown = apply(self.copy.texts[at], edits[a:b], start, end)
        return shown, [i for i in items[c:d] if i.end <= end]

    def text(self, at: str) -> str:
        return apply(self.copy.texts[at], self.edits(at))

    def document(self) -> ParsedDocument:
        sections = {text: self.text(at) for text, at in self.copy.section_at.items()}
        return self.copy.parsed.model_copy(
            update={
                "elements": [
                    ParsedElement(
                        kind=e.kind,
                        text=self.text(f"e{n}"),
                        page=e.page,
                        section=[sections[s] for s in e.section],
                    )
                    for n, e in enumerate(self.copy.parsed.elements)
                ]
            }
        )

    @cached_property
    def pieces(self) -> list[tuple[str, int, int]]:
        """NFR-PII-02: places cut into pieces a page can show; one sheet of a workbook is a
        single element with thousands of rows. A cut never splits a replacement."""
        out: list[tuple[str, int, int]] = []
        for at, text in self.copy.texts.items():
            if len(text) <= CHUNK_CHARS and text.count("\n") < CHUNK_LINES:
                out.append((at, 0, len(text)))
                continue
            edits = self.edits(at)
            # A kept or wrong value is highlighted too, so it stays in one piece as well.
            spans = sorted(
                [(e.start, e.end) for e in edits]
                + [(i.start, i.end) for i in self.by_at.get(at, [])]
            )
            starts = [s for s, _ in spans]
            begin = pos = lines = 0
            for line in text.splitlines(keepends=True):
                pos += len(line)
                lines += 1
                if lines < CHUNK_LINES and pos - begin < CHUNK_CHARS:
                    continue
                k = bisect.bisect_left(starts, pos) - 1
                if any(spans[j][1] > pos for j in range(max(0, k - 2), k + 1)):
                    continue
                out.append((at, begin, pos))
                begin, lines = pos, 0
            if begin < len(text):
                out.append((at, begin, len(text)))
        return out


def compute(
    copy: ReviewCopy, rules: Rules, corrections: Iterable[Correction], alias_code: str
) -> Result:
    found = copy.detections or []
    applied = [c for c in corrections if not c.pending]
    changed = _targets(found, [c for c in applied if c.kind != "mark"])
    items = [_item(copy, n, d, rules, changed.get(n)) for n, d in enumerate(found)]
    marks = [c for c in applied if c.kind == "mark"]
    if marks:
        items = _with_marks(copy, items, marks, rules, len(found))
    return Result(copy, _written(copy, items, alias_code))


def ids_of(found: Sequence[Found], c: Correction) -> list[int]:
    if c.unit is not None:
        return [n for n, d in enumerate(found) if d.unit == c.unit]
    return [n for a, b in c.ids for n in range(a, b + 1) if n < len(found)]


def ranges(ids: Iterable[int]) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    for n in sorted(ids):
        if out and out[-1][1] == n - 1:
            out[-1] = (out[-1][0], n)
        else:
            out.append((n, n))
    return out


def _targets(found: Sequence[Found], corrections: Sequence[Correction]) -> dict[int, Correction]:
    """The last correction of a detection counts."""
    return {n: c for c in corrections for n in ids_of(found, c)}


def behind(result: "Result", corrections: Sequence[Correction]) -> dict[int, str]:
    """FR-PII-34: detection id -> the last correction of it, also one that waits for an admin."""
    found = result.copy.detections or []
    out = {
        n: c.id for n, c in _targets(found, [c for c in corrections if c.kind != "mark"]).items()
    }
    return out | {i.id: i.mark for i in result.items if i.mark}


def _item(copy: ReviewCopy, n: int, d: Found, rules: Rules, c: Correction | None) -> Item:
    unsure = rules.unsure(d)
    label, confidence, reason = d.label, d.confidence, d.reason
    if c is not None and c.label is not None:
        label, confidence, reason = c.label, 1.0, "corrected"
    decision = rules.uncorrected(d) if c is None else rules.decide(d.entity, label)
    return Item(
        id=n,
        at=d.at,
        entity=d.entity,
        start=d.start,
        end=d.end,
        value=copy.texts[d.at][d.start : d.end],
        label=label,
        confidence=confidence,
        reason=reason,
        unit=d.unit,
        action=decision.action,
        level=decision.level,
        unsure=unsure,
        uncertain=unsure and not rules.settled,
        wrong=c is not None and c.kind == "wrong",
    )


def occurrences(text: str, value: str) -> list[tuple[int, int]]:
    """Whole words only: a marked "Ram" is not part of "Ramesh"."""
    words = value.split()
    if not words:
        return []
    pattern = r"\s+".join(re.escape(w) for w in words)
    if words[0][0].isalnum():
        pattern = r"(?<!\w)" + pattern
    if words[-1][-1].isalnum():
        pattern += r"(?!\w)"
    return [m.span() for m in re.finditer(pattern, text, re.I)]


def _with_marks(
    copy: ReviewCopy, items: list[Item], marks: Sequence[Correction], rules: Rules, next_id: int
) -> list[Item]:
    """FR-PII-32: every equal occurrence. Marked text never stays readable, and a longer masked
    detection it touches is not opened up by it."""
    by_at: dict[str, list[Item]] = {}
    for i in items:
        by_at.setdefault(i.at, []).append(i)
    for mark in marks:
        if mark.at not in copy.texts or mark.entity is None:
            continue
        value = copy.texts[mark.at][mark.start : mark.end]
        decision = rules.policy.strictest(mark.entity)
        action, level = decision.action, decision.level
        if action == Action.KEEP:
            action, level = Action.TAG, Level.MARK
        for at, text in copy.texts.items():
            spans = set(occurrences(text, value))
            if at == mark.at and not any(a <= mark.start and mark.end <= b for a, b in spans):
                spans.add((mark.start, mark.end))
            here = by_at.get(at, [])
            for start, end in sorted(spans):
                near = [i for i in here if i.start < end and start < i.end]
                strict = [i for i in near if i.masked]
                if any(
                    i.start <= start and end <= i.end and i.action in (Action.ALIAS, Action.TAG)
                    for i in strict
                ):
                    continue
                locked = [i for i in strict if rules.policy.is_locked(i.entity)]
                longer = [i for i in strict if i.end - i.start > end - start]
                source = next(iter(locked or longer), None)
                a = min([start, *(i.start for i in strict)])
                b = max([end, *(i.end for i in strict)])
                item = Item(
                    id=next_id,
                    at=at,
                    entity=source.entity if source else mark.entity,
                    start=a,
                    end=b,
                    value=text[a:b],
                    label=Label.UNKNOWN,
                    confidence=1.0,
                    reason="marked",
                    unit=None,
                    action=max([action, *(i.action for i in strict)], key=lambda x: x.strictness),
                    level=level,
                    unsure=any(i.unsure for i in strict),
                    uncertain=any(i.uncertain for i in strict),
                    marked=True,
                    mark=mark.id,
                )
                next_id += 1
                here = sorted([i for i in here if i not in near] + [item], key=lambda i: i.start)
            by_at[at] = here
    return [i for at in copy.texts for i in by_at.get(at, [])]


def _written(copy: ReviewCopy, items: list[Item], alias_code: str) -> list[Item]:
    """Aliases and groups are numbered in reading order, so they need the whole document."""
    aliases = Aliases(alias_code)
    groups: dict[tuple[Any, ...], int] = {}
    out = []
    order = {at: n for n, at in enumerate(copy.texts)}
    for i in sorted(items, key=lambda i: (order[i.at], i.start)):
        key = (i.entity, normal(i.value), i.label, i.action, i.wrong, i.marked, i.unsure)
        out.append(
            replace(
                i,
                group=groups.setdefault(key, len(groups)),
                replacement=None if i.wrong else replacement(i.entity, i.action, i.value, aliases),
            )
        )
    return out
