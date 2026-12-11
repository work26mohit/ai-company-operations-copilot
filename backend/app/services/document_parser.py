"""Document parsers for PDF, DOCX, CSV, and TXT files."""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass

from docx import Document as DocxDocument
from docx.oxml.table import CT_Tbl
from docx.oxml.text.paragraph import CT_P
from docx.table import Table
from docx.text.paragraph import Paragraph
from pypdf import PdfReader
from pypdf.errors import PdfReadError

from app.core.exceptions import ValidationAppError


@dataclass(frozen=True)
class ParsedSegment:
    """Structured text segment preserving source page or section metadata."""

    text: str
    page_number: int | None = None
    section_title: str | None = None
    extra_metadata: dict[str, str | int] | None = None


def normalize_text(text: str) -> str:
    """Normalize line endings, excessive blank lines, and trailing spaces."""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")
    lines = [line.rstrip() for line in normalized.split("\n")]
    collapsed: list[str] = []
    blank_run = 0
    for line in lines:
        if not line.strip():
            blank_run += 1
            if blank_run <= 1:
                collapsed.append("")
        else:
            blank_run = 0
            collapsed.append(line)
    return "\n".join(collapsed).strip()


class DocumentParser:
    """Extracts structured text segments from validated PDF, DOCX, CSV, and TXT files."""

    def parse(self, *, file_type: str, content: bytes) -> list[ParsedSegment]:
        """Dispatch parsing by validated file_type."""
        if file_type == "pdf":
            return self._parse_pdf(content)
        if file_type == "docx":
            return self._parse_docx(content)
        if file_type == "csv":
            return self._parse_csv(content)
        if file_type == "txt":
            return self._parse_txt(content)
        raise ValidationAppError(f"Unsupported document type: {file_type}")

    def _parse_pdf(self, content: bytes) -> list[ParsedSegment]:
        try:
            reader = PdfReader(io.BytesIO(content))
        except PdfReadError as exc:
            raise ValidationAppError("Unable to parse corrupted PDF document") from exc
        except Exception as exc:
            raise ValidationAppError("Failed to open PDF document") from exc

        segments: list[ParsedSegment] = []
        for idx, page in enumerate(reader.pages, start=1):
            try:
                raw_text = page.extract_text() or ""
            except Exception:
                raw_text = ""
            cleaned = normalize_text(raw_text)
            if cleaned:
                segments.append(ParsedSegment(text=cleaned, page_number=idx))

        if not segments:
            raise ValidationAppError(
                "No extractable text found in PDF (scanned image PDFs without OCR are unsupported)"
            )
        return segments

    def _parse_docx(self, content: bytes) -> list[ParsedSegment]:
        try:
            doc = DocxDocument(io.BytesIO(content))
        except Exception as exc:
            raise ValidationAppError("Unable to parse DOCX document") from exc

        segments: list[ParsedSegment] = []
        current_section: str | None = None
        buffer: list[str] = []

        def flush_buffer() -> None:
            if buffer:
                combined = normalize_text("\n".join(buffer))
                if combined:
                    segments.append(ParsedSegment(text=combined, section_title=current_section))
                buffer.clear()

        for child in doc.element.body.iterchildren():
            if isinstance(child, CT_P):
                para = Paragraph(child, doc)
                text = para.text.strip()
                if not text:
                    continue
                style_name = (para.style.name if para.style else "") or ""
                if style_name.lower().startswith("heading"):
                    flush_buffer()
                    current_section = text[:255]
                else:
                    buffer.append(text)
            elif isinstance(child, CT_Tbl):
                table = Table(child, doc)
                for row in table.rows:
                    cells = [cell.text.strip().replace("\n", " ") for cell in row.cells]
                    if any(cells):
                        buffer.append(" | ".join(cells))

        flush_buffer()
        if not segments:
            raise ValidationAppError("No extractable text found in DOCX document")
        return segments

    def _parse_csv(self, content: bytes) -> list[ParsedSegment]:
        decoded = self._decode_text(content)
        reader = csv.reader(io.StringIO(decoded))
        rows = [row for row in reader if any(cell.strip() for cell in row)]
        if not rows:
            raise ValidationAppError("CSV contains no readable rows")

        headers = [col.strip() or f"column_{i + 1}" for i, col in enumerate(rows[0])]
        data_rows = rows[1:] if len(rows) > 1 else []
        if not data_rows:
            return [
                ParsedSegment(
                    text="Columns: " + ", ".join(headers),
                    section_title="CSV Header",
                    extra_metadata={"row_start": 1, "row_end": 1},
                )
            ]

        # Group rows into manageable segments (~15 rows each) preserving column names.
        segments: list[ParsedSegment] = []
        batch_rows = 15
        for start in range(0, len(data_rows), batch_rows):
            slice_rows = data_rows[start : start + batch_rows]
            lines = [f"Columns: {', '.join(headers)}"]
            for offset, row in enumerate(slice_rows):
                row_num = start + offset + 2
                pairs = [
                    f"{headers[i] if i < len(headers) else f'col_{i + 1}'}: {val.strip()}"
                    for i, val in enumerate(row)
                    if val.strip()
                ]
                if pairs:
                    lines.append(f"Row {row_num}: " + " | ".join(pairs))
            text = normalize_text("\n".join(lines))
            if text:
                segments.append(
                    ParsedSegment(
                        text=text,
                        section_title=f"Rows {start + 2}-{start + len(slice_rows) + 1}",
                        extra_metadata={
                            "row_start": start + 2,
                            "row_end": start + len(slice_rows) + 1,
                        },
                    )
                )

        if not segments:
            raise ValidationAppError("CSV contains no extractable cell values")
        return segments

    def _parse_txt(self, content: bytes) -> list[ParsedSegment]:
        cleaned = normalize_text(self._decode_text(content))
        if not cleaned:
            raise ValidationAppError("TXT file contains no extractable text")
        return [ParsedSegment(text=cleaned)]

    @staticmethod
    def _decode_text(content: bytes) -> str:
        for encoding in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
            try:
                return content.decode(encoding)
            except UnicodeDecodeError:
                continue
        raise ValidationAppError("Unable to decode text content")
