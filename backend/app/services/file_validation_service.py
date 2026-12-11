"""Secure uploaded file validation: extension, MIME, magic bytes, size, and SHA-256."""

from __future__ import annotations

import csv
import hashlib
import io
import re
import zipfile
from dataclasses import dataclass
from pathlib import Path

from fastapi import UploadFile

from app.core.exceptions import PayloadTooLargeError, ValidationAppError

ALLOWED_EXTENSIONS: dict[str, set[str]] = {
    "pdf": {"application/pdf", "application/x-pdf"},
    "docx": {
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "application/octet-stream",
        "application/zip",
    },
    "csv": {"text/csv", "application/csv", "text/plain", "application/vnd.ms-excel"},
    "txt": {"text/plain", "text/markdown"},
}

CANONICAL_MIME_BY_TYPE: dict[str, str] = {
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "csv": "text/csv",
    "txt": "text/plain",
}

_SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._-]+")
_MAX_DOCX_UNCOMPRESSED_BYTES = 100 * 1024 * 1024  # ZIP-bomb safeguard


@dataclass(frozen=True)
class ValidatedUpload:
    """Result of validating an uploaded file before persistence."""

    original_filename: str
    sanitized_filename: str
    file_type: str
    mime_type: str
    file_size: int
    sha256_checksum: str
    content: bytes


def sanitize_filename(raw_filename: str | None) -> str:
    """Strip path components and unsafe characters from user-supplied filename."""
    if not raw_filename:
        return "document"
    # Replace backslashes too so Windows-style paths from browsers are stripped safely.
    basename = Path(raw_filename.replace("\\", "/")).name.strip()
    cleaned = _SAFE_FILENAME_RE.sub("_", basename).strip("._")
    if not cleaned:
        return "document"
    return cleaned[:200]


def _validate_pdf_signature(content: bytes) -> None:
    if not content.lstrip().startswith(b"%PDF-"):
        raise ValidationAppError("Invalid PDF file signature")


def _validate_docx_structure(content: bytes) -> None:
    if not content.startswith(b"PK\x03\x04"):
        raise ValidationAppError("Invalid DOCX archive signature")
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as zf:
            names = set(zf.namelist())
            if "[Content_Types].xml" not in names or "word/document.xml" not in names:
                raise ValidationAppError("Uploaded file is not a valid DOCX document")
            total_uncompressed = sum(info.file_size for info in zf.infolist())
            if total_uncompressed > _MAX_DOCX_UNCOMPRESSED_BYTES:
                raise ValidationAppError("DOCX archive exceeds safe uncompressed size limit")
    except zipfile.BadZipFile as exc:
        raise ValidationAppError("Corrupted DOCX archive") from exc


def _decode_text_bytes(content: bytes) -> str:
    if b"\x00" in content:
        raise ValidationAppError("Binary null bytes are not allowed in text or CSV files")
    for encoding in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            text = content.decode(encoding)
            if not text.strip():
                raise ValidationAppError("Uploaded file contains no readable text")
            return text
        except UnicodeDecodeError:
            continue
    raise ValidationAppError("Unable to decode text file encoding")


def _validate_csv_content(content: bytes) -> None:
    text = _decode_text_bytes(content)
    try:
        rows = list(csv.reader(io.StringIO(text)))
    except csv.Error as exc:
        raise ValidationAppError("Malformed CSV structure") from exc
    non_empty_rows = [row for row in rows if any(cell.strip() for cell in row)]
    if not non_empty_rows:
        raise ValidationAppError("CSV file contains no data rows")


class FileValidationService:
    """Validates uploaded files against size, extension, MIME, and magic-byte rules."""

    def __init__(self, *, max_upload_size_mb: int) -> None:
        self._max_bytes = max_upload_size_mb * 1024 * 1024

    async def validate_upload(self, upload_file: UploadFile) -> ValidatedUpload:
        """Stream-read UploadFile with strict size cap and content inspection."""
        raw_name = upload_file.filename or ""
        ext = Path(raw_name.replace("\\", "/")).suffix.lower().lstrip(".")
        if ext not in ALLOWED_EXTENSIONS:
            raise ValidationAppError(
                "Unsupported file extension. Allowed types: pdf, docx, csv, txt"
            )

        declared_mime = (upload_file.content_type or "").split(";")[0].strip().lower()
        if declared_mime and declared_mime not in ALLOWED_EXTENSIONS[ext]:
            raise ValidationAppError(f"Declared MIME type '{declared_mime}' does not match .{ext}")

        # Stream-read in 64 KB chunks so oversized uploads fail fast.
        buffer = bytearray()
        chunk_size = 64 * 1024
        while True:
            chunk = await upload_file.read(chunk_size)
            if not chunk:
                break
            buffer.extend(chunk)
            if len(buffer) > self._max_bytes:
                raise PayloadTooLargeError(
                    f"File exceeds maximum allowed size of {self._max_bytes // (1024 * 1024)} MB"
                )

        content = bytes(buffer)
        if len(content) == 0:
            raise ValidationAppError("Empty files cannot be uploaded")

        if ext == "pdf":
            _validate_pdf_signature(content)
        elif ext == "docx":
            _validate_docx_structure(content)
        elif ext == "csv":
            _validate_csv_content(content)
        elif ext == "txt":
            _decode_text_bytes(content)

        sanitized = sanitize_filename(raw_name)
        checksum = hashlib.sha256(content).hexdigest()

        return ValidatedUpload(
            original_filename=Path(raw_name.replace("\\", "/")).name[:255] or sanitized,
            sanitized_filename=sanitized,
            file_type=ext,
            mime_type=CANONICAL_MIME_BY_TYPE[ext],
            file_size=len(content),
            sha256_checksum=checksum,
            content=content,
        )
