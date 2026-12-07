"""Upload validation (FR-ING-07): extension allowlist, magic-byte content check, size cap,
sha256. Runs on the spooled upload before anything is stored (AC-ING-03)."""

import codecs
import hashlib
import re
import zipfile
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import BinaryIO

_SNIFF = 64 * 1024
_READ = 1024 * 1024

PDF = "application/pdf"
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
PPTX = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

MIME_BY_EXT = {
    ".pdf": PDF,
    ".docx": DOCX,
    ".pptx": PPTX,
    ".xlsx": XLSX,
    ".csv": "text/csv",
    ".html": "text/html",
    ".htm": "text/html",
    ".md": "text/markdown",
    ".txt": "text/plain",
}
# OOXML packages are zips; the main part's folder tells them apart.
_OOXML_DIR = {DOCX: "word/", PPTX: "ppt/", XLSX: "xl/"}
_HTML_TAG = re.compile(rb"<(!doctype\s+html|html|head|body)[\s>]", re.IGNORECASE)


class UploadRejectedError(ValueError):
    def __init__(self, status_code: int, reason: str) -> None:
        super().__init__(reason)
        self.status_code = status_code
        self.reason = reason


@dataclass(frozen=True)
class ValidatedUpload:
    filename: str
    mime_type: str
    size_bytes: int
    sha256: str


def _safe_name(filename: str | None) -> str:
    # Keep only the final path part; browsers may send full client paths.
    name = PurePosixPath((filename or "").replace("\\", "/")).name.strip()
    if not name:
        raise UploadRejectedError(400, "missing filename")
    return name[:500]


def _hash_and_size(file: BinaryIO, max_bytes: int) -> tuple[str, int]:
    digest, size = hashlib.sha256(), 0
    while chunk := file.read(_READ):
        size += len(chunk)
        if size > max_bytes:
            raise UploadRejectedError(413, f"file larger than {max_bytes} bytes")
        digest.update(chunk)
    return digest.hexdigest(), size


def _is_text(sample: bytes) -> bool:
    if b"\x00" in sample:
        return False
    try:
        # final=False tolerates a multi-byte character cut at the sample boundary.
        codecs.getincrementaldecoder("utf-8")().decode(sample, final=False)
    except UnicodeDecodeError:
        return False
    return True


def _content_matches(mime: str, file: BinaryIO, sample: bytes) -> bool:
    if mime == PDF:
        return sample.startswith(b"%PDF-")
    if mime in _OOXML_DIR:
        if not sample.startswith(b"PK\x03\x04"):
            return False
        try:
            with zipfile.ZipFile(file) as zf:
                names = zf.namelist()
        except zipfile.BadZipFile:
            return False
        return "[Content_Types].xml" in names and any(n.startswith(_OOXML_DIR[mime]) for n in names)
    if not _is_text(sample):
        return False
    return mime != "text/html" or _HTML_TAG.search(sample) is not None


def validate_upload(filename: str | None, file: BinaryIO, max_bytes: int) -> ValidatedUpload:
    """Raise UploadRejectedError (400 empty/no name, 413 too large, 415 type) or return the
    metadata. Leaves `file` positioned at 0."""
    name = _safe_name(filename)
    mime = MIME_BY_EXT.get(PurePosixPath(name).suffix.lower())
    if mime is None:
        raise UploadRejectedError(415, "file type not allowed")
    file.seek(0)
    sha256, size = _hash_and_size(file, max_bytes)
    if size == 0:
        raise UploadRejectedError(400, "empty file")
    file.seek(0)
    sample = file.read(_SNIFF)
    file.seek(0)
    if not _content_matches(mime, file, sample):
        raise UploadRejectedError(415, "file content does not match its type")
    file.seek(0)
    return ValidatedUpload(filename=name, mime_type=mime, size_bytes=size, sha256=sha256)
