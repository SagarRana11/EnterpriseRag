"""FR-FIG-25: Docling finds formulas in a PDF but leaves their text empty. This cuts each one out
of its page, so the vision model can read it."""

import io
from typing import Any

_SCALE = 3.0  # small subscripts and digits must stay legible
_MARGIN = 3.0  # points around the box; more would show the lines above and below


def unread_formula(item: Any) -> bool:
    from docling_core.types.doc.items.text import FormulaItem

    return isinstance(item, FormulaItem) and not (item.text or "").strip()


def formula_images(doc: Any, data: bytes) -> dict[str, bytes]:
    """self_ref of each unread formula of a converted PDF -> its PNG."""
    items = [i for i, _ in doc.iterate_items(traverse_pictures=True) if unread_formula(i)]
    items = [i for i in items if i.prov]
    if not items:
        return {}
    import pypdfium2 as pdfium  # type: ignore[import-untyped]
    from docling.utils.locks import pypdfium2_lock

    out: dict[str, bytes] = {}
    # PDFium is not safe for concurrent use; Docling guards it with this lock.
    with pypdfium2_lock:
        pdf = pdfium.PdfDocument(data)
        try:
            for item in items:
                page = pdf[item.prov[0].page_no - 1]
                width, height = page.get_size()
                box = item.prov[0].bbox.to_bottom_left_origin(height)
                crop = (
                    max(0.0, box.l - _MARGIN),
                    max(0.0, box.b - _MARGIN),
                    max(0.0, width - box.r - _MARGIN),
                    max(0.0, height - box.t - _MARGIN),
                )
                png = io.BytesIO()
                page.render(scale=_SCALE, crop=crop).to_pil().save(png, format="PNG")
                out[item.self_ref] = png.getvalue()
        finally:
            pdf.close()
    return out
