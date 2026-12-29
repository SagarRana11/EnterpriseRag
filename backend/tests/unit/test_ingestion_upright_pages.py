"""FR-ING-24: scanned pages lying on their side are turned before parsing."""

import io
from typing import Any

import pypdfium2 as pdfium  # type: ignore[import-untyped]
import pytest
from PIL import Image

from app.modules.ingestion import parsing
from app.modules.ingestion.upright_pages import clockwise_turn, lies_sideways, turn_pages

WIDE, TALL, SQUARE = (100.0, 10.0), (10.0, 100.0), (12.0, 10.0)


@pytest.mark.parametrize(
    ("lines", "expected"),
    [
        ([TALL] * 5, True),
        ([TALL] * 5 + [SQUARE] * 50, True),
        ([TALL] * 5 + [WIDE], True),
        ([WIDE] * 5, False),
        ([WIDE] * 5 + [TALL] * 5, False),
        ([TALL] * 2, False),
        ([], False),
    ],
)
def test_ac_ing_19_sideways_needs_mostly_tall_lines(
    lines: list[tuple[float, float]], expected: bool
) -> None:
    assert lies_sideways(lines) is expected


@pytest.mark.parametrize(("right", "left", "turn"), [(9, 1, 90), (1, 9, 270), (5, 5, 0), (0, 0, 0)])
def test_ac_ing_19_the_direction_that_reads_better_wins(
    right: float, left: float, turn: int
) -> None:
    image = Image.new("RGB", (20, 40), "white")
    image.putpixel((0, 0), (0, 0, 0))  # a clockwise turn takes this corner to the top right

    def score(turned: Any) -> float:
        return right if turned.getpixel((turned.width - 1, 0)) == (0, 0, 0) else left

    assert clockwise_turn(image, lambda _: [TALL] * 5, score) == turn


def _pdf(pages: int, rotation: int = 0) -> bytes:
    pdf = pdfium.PdfDocument.new()
    for _ in range(pages):
        pdf.new_page(200, 400).set_rotation(rotation)
    out = io.BytesIO()
    pdf.save(out)
    return out.getvalue()


def _rotations(data: bytes) -> list[int]:
    return [page.get_rotation() for page in pdfium.PdfDocument(data)]


def test_ac_ing_19_only_the_sideways_page_is_turned() -> None:
    seen = iter([[WIDE] * 5, [TALL] * 5, [WIDE] * 5])
    scores = iter([9.0, 1.0])
    data, turned = turn_pages(_pdf(3), lambda _: next(seen), lambda _: next(scores))
    assert (turned, _rotations(data)) == (1, [0, 90, 0])


def test_ac_ing_19_turn_adds_to_the_rotation_of_the_page() -> None:
    scores = iter([9.0, 1.0])
    data, _ = turn_pages(_pdf(1, rotation=270), lambda _: [TALL] * 5, lambda _: next(scores))
    assert _rotations(data) == [0]


def test_ac_ing_19_upright_file_is_returned_unchanged() -> None:
    data = _pdf(2)
    assert turn_pages(data, lambda _: [WIDE] * 5, lambda _: 0.0) == (data, 0)


def test_ac_ing_19_failure_keeps_the_file(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_: Any) -> tuple[bytes, int]:
        raise RuntimeError

    monkeypatch.setattr(parsing, "turn_pages", broken)
    assert parsing.DoclingParser()._with_upright_pages(b"%PDF-x") == b"%PDF-x"
