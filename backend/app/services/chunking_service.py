"""Sentence-aware configurable text chunking preserving document and source metadata."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from app.core.exceptions import ValidationAppError
from app.services.document_parser import ParsedSegment

_SENTENCE_BREAK_RE = re.compile(r"(?<=[.!?])\s+|\n+")


@dataclass(frozen=True)
class ChunkCandidate:
    """Chunk ready for embedding and PostgreSQL persistence."""

    chunk_index: int
    chunk_text: str
    page_number: int | None
    section_title: str | None
    token_count: int
    metadata_json: dict[str, Any] = field(default_factory=dict)


def estimate_token_count(text: str) -> int:
    """Deterministic lightweight token estimate without external tokenizer overhead."""
    words = len(text.split())
    char_est = max(1, len(text) // 4)
    return max(words, char_est)


class ChunkingService:
    """Splits parsed document segments into bounded, overlapping chunks."""

    def __init__(self, *, chunk_size_chars: int = 1200, chunk_overlap_chars: int = 200) -> None:
        if chunk_overlap_chars >= chunk_size_chars:
            raise ValueError("chunk_overlap_chars must be less than chunk_size_chars")
        self._chunk_size = chunk_size_chars
        self._chunk_overlap = chunk_overlap_chars

    def chunk_segments(self, segments: list[ParsedSegment]) -> list[ChunkCandidate]:
        """Split each parsed segment cleanly while preferring sentence boundaries."""
        results: list[ChunkCandidate] = []
        chunk_index = 0

        for segment in segments:
            pieces = self._split_text(segment.text)
            for piece in pieces:
                cleaned = piece.strip()
                if not cleaned:
                    continue
                metadata: dict[str, Any] = {}
                if segment.extra_metadata:
                    metadata.update(segment.extra_metadata)
                results.append(
                    ChunkCandidate(
                        chunk_index=chunk_index,
                        chunk_text=cleaned,
                        page_number=segment.page_number,
                        section_title=segment.section_title,
                        token_count=estimate_token_count(cleaned),
                        metadata_json=metadata,
                    )
                )
                chunk_index += 1

        if not results:
            raise ValidationAppError("Document produced zero non-empty chunks")
        return results

    def _split_text(self, text: str) -> list[str]:
        if len(text) <= self._chunk_size:
            return [text]

        sentences = [s.strip() for s in _SENTENCE_BREAK_RE.split(text) if s.strip()]
        chunks: list[str] = []
        current: list[str] = []
        current_len = 0

        for sentence in sentences:
            if len(sentence) > self._chunk_size:
                if current:
                    chunks.append(" ".join(current))
                    current = []
                    current_len = 0
                chunks.extend(self._slice_long_unit(sentence))
                continue

            added_len = len(sentence) + (1 if current else 0)
            if current_len + added_len > self._chunk_size and current:
                joined = " ".join(current)
                chunks.append(joined)
                overlap_seed = self._build_overlap(current)
                current = overlap_seed + [sentence]
                current_len = sum(len(s) for s in current) + max(0, len(current) - 1)
            else:
                current.append(sentence)
                current_len += added_len

        if current:
            chunks.append(" ".join(current))
        return chunks

    def _build_overlap(self, sentences: list[str]) -> list[str]:
        if self._chunk_overlap <= 0:
            return []
        overlap: list[str] = []
        total = 0
        for sentence in reversed(sentences):
            if total + len(sentence) > self._chunk_overlap and overlap:
                break
            overlap.insert(0, sentence)
            total += len(sentence) + 1
            if total >= self._chunk_overlap:
                break
        return overlap

    def _slice_long_unit(self, text: str) -> list[str]:
        """Fallback character-window split when a single line exceeds chunk_size."""
        slices: list[str] = []
        step = max(1, self._chunk_size - self._chunk_overlap)
        start = 0
        while start < len(text):
            end = start + self._chunk_size
            slices.append(text[start:end].strip())
            if end >= len(text):
                break
            start += step
        return [s for s in slices if s]
