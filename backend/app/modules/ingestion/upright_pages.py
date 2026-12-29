"""Scanned pages lying on their side (FR-ING-24, D-0215). The PDF calls such a page upright, so
Docling reads its table with rows and columns swapped. The page is turned before parsing."""

import io
from collections.abc import Callable, Sequence
from typing import Any

# A page with more characters than this has its own text and is not a scan.
_SCAN_MAX_CHARS = 20
_RENDER_SCALE = 2.0
# A line of text is at least this many times longer than it is high; a short number in a table
# cell is nearly square and says nothing about the direction.
_LINE_RATIO = 2.0
_MIN_LINES = 3
# Upright lines on the page (a stamp, a page number) may be a third of the length at most.
_SIDEWAYS_RATIO = 2.0
# How much better one direction must read than the other.
_READS_BETTER = 1.2

Size = tuple[float, float]
# Sizes (width, height) of the text lines found on an image.
FindLines = Callable[[Any], Sequence[Size]]
# How well the text on an image reads; higher is better.
ReadScore = Callable[[Any], float]


def lies_sideways(lines: Sequence[Size]) -> bool:
    tall = [h for w, h in lines if h >= _LINE_RATIO * w]
    wide = [w for w, h in lines if w >= _LINE_RATIO * h]
    return len(tall) >= _MIN_LINES and sum(tall) >= _SIDEWAYS_RATIO * sum(wide)


def clockwise_turn(image: Any, find_lines: FindLines, read_score: ReadScore) -> int:
    """Degrees to turn the page clockwise: 0, 90 or 270. In doubt 0."""
    if not lies_sideways(find_lines(image)):
        return 0
    right = read_score(image.rotate(-90, expand=True))
    left = read_score(image.rotate(90, expand=True))
    if right > _READS_BETTER * left:
        return 90
    return 270 if left > _READS_BETTER * right else 0


def turn_pages(data: bytes, find_lines: FindLines, read_score: ReadScore) -> tuple[bytes, int]:
    """The PDF with its sideways scans turned, and how many were turned."""
    import pypdfium2 as pdfium  # type: ignore[import-untyped]
    from docling.utils.locks import pypdfium2_lock

    turns: dict[int, int] = {}
    # PDFium is not safe for concurrent use; Docling guards it with this lock.
    with pypdfium2_lock:
        pdf = pdfium.PdfDocument(data)
    try:
        for i in range(len(pdf)):
            with pypdfium2_lock:
                page = pdf[i]
                if page.get_textpage().count_chars() > _SCAN_MAX_CHARS:
                    continue
                image = page.render(scale=_RENDER_SCALE).to_pil().convert("RGB")
            if turn := clockwise_turn(image, find_lines, read_score):
                turns[i] = turn
        if not turns:
            return data, 0
        with pypdfium2_lock:
            for i, turn in turns.items():
                pdf[i].set_rotation((pdf[i].get_rotation() + turn) % 360)
            out = io.BytesIO()
            pdf.save(out)
        return out.getvalue(), len(turns)
    finally:
        with pypdfium2_lock:
            pdf.close()


class PageReader:
    """The text recognition Docling uses, with the same model files (offline in the image)."""

    def __init__(self) -> None:
        from docling.datamodel.accelerator_options import AcceleratorOptions
        from docling.datamodel.pipeline_options import RapidOcrOptions
        from docling.datamodel.settings import settings
        from docling.models.stages.ocr.rapid_ocr_model import RapidOcrModel

        self._ocr: Any = RapidOcrModel(
            enabled=True,
            artifacts_path=settings.artifacts_path,
            options=RapidOcrOptions(),
            accelerator_options=AcceleratorOptions(),
        ).reader

    def find_lines(self, image: Any) -> list[Size]:
        boxes = self._ocr(image, use_det=True, use_cls=False, use_rec=False).boxes
        if boxes is None:
            return []
        return [
            (float(b[:, 0].max() - b[:, 0].min()), float(b[:, 1].max() - b[:, 1].min()))
            for b in boxes
        ]

    def read_score(self, image: Any) -> float:
        # Without `use_cls`, which would turn upside-down lines and make both directions equal.
        found = self._ocr(image, use_det=True, use_cls=False, use_rec=True)
        pairs = zip(found.txts or (), found.scores or (), strict=True)
        # Squared: many badly read characters must not outweigh fewer well read ones.
        return sum(len(text) * float(score) ** 2 for text, score in pairs)
