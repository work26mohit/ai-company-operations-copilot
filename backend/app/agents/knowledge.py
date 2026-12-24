"""Pure testable Knowledge Assistant evidence preparation and citation validation helpers."""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from typing import Any, Literal, cast

from app.agents.schemas import AnswerStatus, CitationReference
from app.schemas.document import RetrievalResultItem
from app.security.prompt_injection import sanitize_untrusted_content

_TAG_BREAKOUT_RE = re.compile(
    r"</?(?:untrusted_evidence|evidence|user_question)\b[^>]*>",
    re.IGNORECASE,
)

INSUFFICIENT_EVIDENCE_MESSAGES: dict[str, str] = {
    "no_documents": (
        "You do not have any completed documents in your Knowledge Base yet. "
        "Please upload and process documents on the Knowledge Base page first."
    ),
    "documents_processing": (
        "Your uploaded documents are still being processed and indexed. "
        "Please wait until ingestion completes and ask your question again."
    ),
    "no_results": (
        "I could not find sufficient information in your available documents "
        "to answer this question reliably."
    ),
    "insufficient_evidence": (
        "I could not find sufficient information in your available documents "
        "to answer this question reliably."
    ),
    "citation_validation_failed": (
        "I could not find sufficient verified evidence in your available documents "
        "to provide a cited answer reliably."
    ),
}


@dataclass(frozen=True)
class CitationValidationResult:
    """Outcome of deterministic server-side citation and DB availability validation."""

    is_valid: bool
    citations: list[CitationReference]
    invalid_ids: list[str]
    unavailable_chunk_ids: list[str]
    reason: str | None = None


def normalize_retrieval_query(raw_question: str) -> str:
    """Collapse excessive whitespace cleanly for hybrid search without altering meaning."""
    collapsed = " ".join(raw_question.split()).strip()
    return collapsed[:1500]


def sanitize_prompt_delimiters(text: str) -> str:
    """Prevent untrusted user or document text from breaking XML evidence boundaries."""
    cleaned = _TAG_BREAKOUT_RE.sub("[filtered-tag]", text)
    return sanitize_untrusted_content(cleaned)


def _truncate_excerpt(text: str, *, max_chars: int) -> str:
    cleaned = text.strip()
    if len(cleaned) <= max_chars:
        return cleaned
    clipped = cleaned[: max(1, max_chars - 3)].rstrip()
    return f"{clipped}..."


def build_evidence_items(
    results: list[RetrievalResultItem],
    *,
    max_context_chars: int = 16000,
    max_item_chars: int = 2400,
    max_display_excerpt_chars: int = 420,
) -> list[dict[str, Any]]:
    """Deduplicate retrieved chunks and pack bounded evidence items with deterministic IDs."""
    evidence: list[dict[str, Any]] = []
    seen_chunk_ids: set[uuid.UUID] = set()
    used_chars = 0

    for item in results:
        if item.chunk_id in seen_chunk_ids:
            continue
        raw_text = item.relevant_text.strip()
        if not raw_text:
            continue
        seen_chunk_ids.add(item.chunk_id)

        remaining = max_context_chars - used_chars
        # Reserve space for formatting wrapper tags (~120 chars per evidence block).
        if remaining <= 160 and evidence:
            break
        item_budget = min(max_item_chars, max(200, remaining - 140))
        context_text = _truncate_excerpt(raw_text, max_chars=item_budget)
        display_excerpt = _truncate_excerpt(raw_text, max_chars=max_display_excerpt_chars)

        ev_id = f"EV-{len(evidence) + 1}"
        used_chars += len(context_text) + 120
        evidence.append(
            {
                "evidence_id": ev_id,
                "document_id": str(item.document_id),
                "filename": item.filename,
                "chunk_id": str(item.chunk_id),
                "chunk_index": item.chunk_index,
                "page_number": item.page_number,
                "context_text": context_text,
                "excerpt": display_excerpt,
                "retrieval_source": item.retrieval_source,
                "score": float(item.score),
                "rank": len(evidence) + 1,
            }
        )
    return evidence


def format_evidence_block(evidence_items: list[dict[str, Any]]) -> str:
    """Format evidence items with untrusted-data boundaries and explicit metadata attributes."""
    blocks: list[str] = []
    for item in evidence_items:
        page_attr = f' page="{item["page_number"]}"' if item.get("page_number") is not None else ""
        safe_name = sanitize_prompt_delimiters(str(item["filename"])).replace('"', "'")
        safe_body = sanitize_prompt_delimiters(str(item["context_text"]))
        blocks.append(
            f'<evidence id="{item["evidence_id"]}" document="{safe_name}"'
            f'{page_attr} chunk_index="{item["chunk_index"]}" '
            f'retrieval_source="{item["retrieval_source"]}">\n'
            f"{safe_body}\n"
            "</evidence>"
        )
    return "\n\n".join(blocks)


def validate_and_resolve_citations(
    *,
    cited_ids: list[str],
    answer_status: AnswerStatus,
    evidence_items: list[dict[str, Any]],
    available_chunk_ids: set[uuid.UUID],
) -> CitationValidationResult:
    """Strictly validate cited IDs against supplied evidence and live DB availability."""
    evidence_by_id = {str(item["evidence_id"]): item for item in evidence_items}

    deduped_valid: list[CitationReference] = []
    seen_ids: set[str] = set()
    invalid_ids: list[str] = []
    unavailable_chunks: list[str] = []

    for raw_id in cited_ids:
        norm_id = raw_id.strip().upper()
        matched = evidence_by_id.get(norm_id)
        if matched is None:
            invalid_ids.append(raw_id)
            continue

        chunk_uuid = uuid.UUID(str(matched["chunk_id"]))
        if chunk_uuid not in available_chunk_ids:
            unavailable_chunks.append(str(chunk_uuid))
            continue

        if norm_id in seen_ids:
            continue
        seen_ids.add(norm_id)

        source_val = str(matched["retrieval_source"])
        source_lit = cast(
            Literal["vector", "keyword", "hybrid"],
            source_val if source_val in ("vector", "keyword", "hybrid") else "hybrid",
        )
        deduped_valid.append(
            CitationReference(
                evidence_id=norm_id,
                document_id=str(matched["document_id"]),
                document_name=str(matched["filename"]),
                chunk_id=str(matched["chunk_id"]),
                chunk_index=int(matched["chunk_index"]),
                page_number=(
                    int(matched["page_number"]) if matched.get("page_number") is not None else None
                ),
                excerpt=str(matched["excerpt"]),
                retrieval_source=source_lit,
            )
        )

    if invalid_ids:
        return CitationValidationResult(
            is_valid=False,
            citations=[],
            invalid_ids=invalid_ids,
            unavailable_chunk_ids=unavailable_chunks,
            reason=f"Unknown or unverified citation IDs: {', '.join(invalid_ids[:5])}",
        )

    if unavailable_chunks:
        return CitationValidationResult(
            is_valid=False,
            citations=[],
            invalid_ids=[],
            unavailable_chunk_ids=unavailable_chunks,
            reason="One or more cited documents are no longer available.",
        )

    if answer_status in (AnswerStatus.ANSWERED, AnswerStatus.PARTIAL_ANSWER) and not deduped_valid:
        return CitationValidationResult(
            is_valid=False,
            citations=[],
            invalid_ids=[],
            unavailable_chunk_ids=[],
            reason="Grounded answer requires at least one valid citation.",
        )

    return CitationValidationResult(
        is_valid=True,
        citations=deduped_valid,
        invalid_ids=[],
        unavailable_chunk_ids=[],
        reason=None,
    )
