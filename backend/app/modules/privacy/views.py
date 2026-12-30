"""Between a computed revision and what the API and ingestion get (spec 023)."""

import uuid
from collections.abc import Mapping, Sequence
from datetime import datetime
from pathlib import PurePath
from typing import Any

from app.modules.ingestion.schemas import ReleasedText
from app.modules.privacy.models import ReviewRequest
from app.modules.privacy.result import FILE, TITLE, Correction, Item, Result
from app.modules.privacy.schemas import (
    CorrectionIn,
    CorrectionOut,
    DetectionOut,
    GroupOut,
    MarkIn,
    PartOut,
    RequestOut,
)

_FILENAME_CHARS = 500


class InvalidChange(ValueError):  # noqa: N818  # answered as 422
    pass


def targets_of(result: Result, body: CorrectionIn) -> list[Item]:
    """Marks are taken back, not corrected."""
    if body.unit is not None:
        found = [i for i in result.items if i.unit == body.unit]
    elif body.detection is not None:
        found = [i for i in result.items if i.id == body.detection]
    else:
        found = [i for i in result.items if i.group == body.group]
    return [i for i in found if not i.marked]


def selection(text: str | None, body: MarkIn) -> tuple[int, int]:
    if text is None or not 0 <= body.start < body.end <= len(text):
        raise InvalidChange("the selection is outside the text")
    value = text[body.start : body.end]
    start = body.start + len(value) - len(value.lstrip())
    end = body.end - (len(value) - len(value.rstrip()))
    value = value.strip()
    if sum(c.isalnum() for c in value) < 2:
        raise InvalidChange("select at least two letters or digits")
    if "|" in value or "\n\n" in value:
        raise InvalidChange("the selection crosses a table cell or paragraph")
    return start, end


def released_text(result: Result) -> ReleasedText:
    filename = result.text(FILE)
    suffix = PurePath(result.copy.filename).suffix
    if not filename.endswith(suffix):  # the parser goes by it
        filename += suffix
    if len(filename) > _FILENAME_CHARS:
        filename = filename[: _FILENAME_CHARS - len(suffix)] + suffix
    return ReleasedText(
        title=result.text(TITLE)[:_FILENAME_CHARS],
        filename=filename,
        parsed=result.document(),
        entities=result.entities,
    )


def _id(correction: str | None) -> uuid.UUID | None:
    return uuid.UUID(correction) if correction else None


def _detection(i: Item, start: int, behind: Mapping[int, str]) -> DetectionOut:
    return DetectionOut(
        id=i.id,
        group=i.group,
        unit=i.unit,
        entity=i.entity,
        start=i.start - start,
        end=i.end - start,
        value=i.value,
        replacement=i.replacement,
        label=i.label,
        confidence=i.confidence,
        reason=i.reason,
        action=i.action,
        level=i.level,
        uncertain=i.uncertain,
        wrong=i.wrong,
        marked=i.marked,
        correction_id=_id(behind.get(i.id)),
    )


def part_out(result: Result, at: str, start: int, end: int, behind: Mapping[int, str]) -> PartOut:
    shown, items = result.piece(at, start, end)
    element = result.copy.element(at) if at[0] == "e" else None
    kinds = {TITLE: "title", FILE: "filename"}
    return PartOut(
        at=at,
        offset=start,
        kind=element.kind if element else kinds.get(at, "section"),
        page=element.page if element else None,
        section=[result.text(result.copy.section_at[s]) for s in element.section]
        if element
        else [],
        text=result.copy.texts[at][start:end],
        sanitized=shown,
        detections=[_detection(i, start, behind) for i in items],
    )


def group_out(number: int, items: Sequence[Item], behind: Mapping[int, str]) -> GroupOut:
    i = items[0]
    corrections = {behind.get(x.id) for x in items}
    return GroupOut(
        group=number,
        unit=i.unit,
        entity=i.entity,
        value=i.value,
        replacement=i.replacement,
        label=i.label,
        confidence=i.confidence,
        reason=i.reason,
        action=i.action,
        level=i.level,
        uncertain=i.uncertain,
        wrong=i.wrong,
        marked=i.marked,
        correction_id=_id(corrections.pop()) if len(corrections) == 1 else None,
        count=len(items),
        first_at=i.at,
    )


def request_out(r: ReviewRequest) -> RequestOut:
    return RequestOut.model_validate(r, from_attributes=True)


def correction_out(c: Correction) -> CorrectionOut:
    target: dict[str, Any]
    if c.kind == "mark":
        target = {"at": c.at, "start": c.start, "end": c.end}
    else:
        target = {"unit": c.unit} if c.unit else {"detections": c.ids}
    return CorrectionOut(
        id=uuid.UUID(c.id),
        kind=c.kind,
        target=target,
        entity=c.entity,
        label=c.label,
        user_id=uuid.UUID(c.user_id),
        pending=c.pending,
        created_at=datetime.fromisoformat(c.created_at),
    )
