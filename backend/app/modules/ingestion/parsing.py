"""Document parsing (FR-ING-09, C-ARCH-3). Docling for every FR-ING-07 format; scanned PDF
pages go through RapidOCR (D-0040). Output keeps page numbers and the section heading path of
each element, for citations in milestone 5."""

import asyncio
import io
import threading
from typing import Any, Protocol

from app.modules.ingestion.schemas import ParsedDocument, ParsedElement


class ParseError(RuntimeError):
    """Parse failed; the pipeline retries (FR-ING-12)."""


class EncryptedDocumentError(ParseError):
    """Password-protected PDF: retrying cannot help, so the version fails at once (plan)."""


class DocumentParser(Protocol):
    async def parse(self, data: bytes, filename: str) -> ParsedDocument: ...


def _build_converter() -> Any:
    from docling.datamodel.base_models import InputFormat
    from docling.datamodel.pipeline_options import PdfPipelineOptions, RapidOcrOptions
    from docling.document_converter import DocumentConverter, PdfFormatOption

    options = PdfPipelineOptions(do_ocr=True, ocr_options=RapidOcrOptions())
    return DocumentConverter(
        format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=options)}
    )


def to_parsed(doc: Any) -> ParsedDocument:
    """Flatten a DoclingDocument into reading-order elements with their section path."""
    from docling_core.types.doc.items.table.table import TableItem
    from docling_core.types.doc.items.text import SectionHeaderItem, TitleItem

    path: list[tuple[int, str]] = []
    elements: list[ParsedElement] = []
    for item, _ in doc.iterate_items():
        prov = getattr(item, "prov", None)
        page = prov[0].page_no if prov else None
        if isinstance(item, TableItem):
            text = item.export_to_markdown(doc=doc)
        else:
            text = (getattr(item, "text", "") or "").strip()
        if not text:
            continue
        if isinstance(item, TitleItem | SectionHeaderItem):
            level = 0 if isinstance(item, TitleItem) else item.level
            path = [p for p in path if p[0] < level] + [(level, text)]
            elements.append(
                ParsedElement(kind="heading", text=text, page=page, section=[h for _, h in path])
            )
            continue
        elements.append(
            ParsedElement(
                kind="table" if isinstance(item, TableItem) else "text",
                text=text,
                page=page,
                section=[h for _, h in path],
            )
        )
    return ParsedDocument(page_count=len(doc.pages), elements=elements)


class DoclingParser:
    """Converter (models) loads once per process on first use; conversion runs in a thread so
    the worker event loop stays free."""

    def __init__(self) -> None:
        self._converter: Any = None
        self._lock = threading.Lock()
        # Docling does not document `convert` as safe for concurrent calls on one converter.
        self._convert_lock = threading.Lock()

    def _get(self) -> Any:
        with self._lock:
            if self._converter is None:
                self._converter = _build_converter()
            return self._converter

    def _parse_sync(self, data: bytes, filename: str) -> ParsedDocument:
        from docling.datamodel.base_models import ConversionStatus, DocumentStream

        converter = self._get()
        try:
            with self._convert_lock:
                result = converter.convert(
                    DocumentStream(name=filename, stream=io.BytesIO(data)), raises_on_error=True
                )
        except Exception as exc:
            # Heuristic: the /Encrypt key sits in the trailer at the end of the file.
            if data.startswith(b"%PDF") and b"/Encrypt" in data[-4096:]:
                raise EncryptedDocumentError("document is password-protected") from exc
            raise ParseError(f"parse failed: {type(exc).__name__}") from exc
        if result.status not in (ConversionStatus.SUCCESS, ConversionStatus.PARTIAL_SUCCESS):
            raise ParseError(f"parse status {result.status.value}")
        return to_parsed(result.document)

    async def parse(self, data: bytes, filename: str) -> ParsedDocument:
        return await asyncio.to_thread(self._parse_sync, data, filename)
