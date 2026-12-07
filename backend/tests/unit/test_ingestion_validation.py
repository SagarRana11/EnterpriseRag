"""FR-ING-07 / AC-ING-03: allowlist, magic bytes, size cap, empty file, filename hygiene."""

import io
import zipfile

import pytest

from app.modules.ingestion.validation import (
    DOCX,
    PDF,
    PPTX,
    XLSX,
    UploadRejectedError,
    validate_upload,
)

MAX = 1024


def ooxml(folder: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr(f"{folder}document.xml", "<x/>")
    return buf.getvalue()


VALID = [
    ("a.pdf", b"%PDF-1.7\n...", PDF),
    ("a.docx", ooxml("word/"), DOCX),
    ("a.pptx", ooxml("ppt/"), PPTX),
    ("a.xlsx", ooxml("xl/"), XLSX),
    ("a.csv", b"a,b\n1,2\n", "text/csv"),
    ("a.html", b"<!DOCTYPE html><html><body>x</body></html>", "text/html"),
    ("a.HTM", b"<html>x</html>", "text/html"),
    ("a.md", "# Titel \u00fc".encode(), "text/markdown"),
    ("a.txt", b"plain", "text/plain"),
]


def _validate(name: str | None, data: bytes, max_bytes: int = MAX) -> object:
    return validate_upload(name, io.BytesIO(data), max_bytes)


@pytest.mark.parametrize(("name", "data", "mime"), VALID)
def test_fr_ing_07_allowed_types_accepted(name: str, data: bytes, mime: str) -> None:
    f = io.BytesIO(data)
    result = validate_upload(name, f, 10_000)
    assert (result.mime_type, result.size_bytes) == (mime, len(data))
    assert len(result.sha256) == 64
    assert f.tell() == 0  # ready for streaming to storage


@pytest.mark.parametrize(
    ("name", "data"),
    [
        ("a.exe", b"MZ..."),
        ("noext", b"text"),
        ("a.pdf", b"not a pdf"),  # extension/content mismatch
        ("a.docx", ooxml("xl/")),  # xlsx renamed to docx
        ("a.docx", b"PK\x03\x04broken zip"),
        ("a.txt", b"%PDF-1.7\x00\x01binary"),
        ("a.csv", b"\xff\xfe\x00bad"),
        ("a.html", b"just text, no markup"),
    ],
)
def test_ac_ing_03_disallowed_or_mismatched_type_415(name: str, data: bytes) -> None:
    with pytest.raises(UploadRejectedError) as exc:
        _validate(name, data, 10_000)
    assert exc.value.status_code == 415


def test_ac_ing_03_over_size_413() -> None:
    with pytest.raises(UploadRejectedError) as exc:
        _validate("a.txt", b"x" * (MAX + 1))
    assert exc.value.status_code == 413
    assert _validate("a.txt", b"x" * MAX) is not None  # exactly at the cap is allowed


@pytest.mark.parametrize("name", ["", None, "/", "   "])
def test_fr_ing_07_missing_filename_400(name: str | None) -> None:
    with pytest.raises(UploadRejectedError) as exc:
        _validate(name, b"x")
    assert exc.value.status_code == 400


def test_fr_ing_07_empty_file_400() -> None:
    with pytest.raises(UploadRejectedError) as exc:
        _validate("a.txt", b"")
    assert exc.value.status_code == 400


def test_fr_ing_07_client_path_stripped() -> None:
    assert validate_upload("C:\\Users\\x\\report.txt", io.BytesIO(b"hi"), MAX).filename == (
        "report.txt"
    )


def test_fr_ing_07_utf8_cut_at_sniff_boundary_still_text() -> None:
    data = b"a" * (64 * 1024 - 1) + "\u00fc".encode()  # 2-byte char split by the sample
    assert validate_upload("a.txt", io.BytesIO(data), 10**6).mime_type == "text/plain"
