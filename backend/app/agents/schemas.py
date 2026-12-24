"""Pydantic schemas for LangGraph structured outputs and telemetry summaries."""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class IntentType(StrEnum):
    """Supported intent classifications for Phase 5 conditional routing."""

    GENERAL = "general"
    KNOWLEDGE = "knowledge"
    OPERATIONS = "operations"
    RESEARCH = "research"
    UNSUPPORTED = "unsupported"


class OperationsStatus(StrEnum):
    """Grounded Business Operations workflow outcome categories."""

    COMPLETED = "completed"
    PARTIAL = "partial"
    NOT_FOUND = "not_found"
    INSUFFICIENT_INFO = "insufficient_info"
    READ_ONLY_REFUSAL = "read_only_refusal"
    PENDING_APPROVAL = "pending_approval"
    APPROVED_EXECUTED = "approved_executed"
    REJECTED = "rejected"
    CANCELLED = "cancelled"
    EXPIRED = "expired"
    APPROVAL_FAILED = "approval_failed"


class AnswerStatus(StrEnum):
    """Grounded Knowledge Assistant answer outcome categories."""

    ANSWERED = "answered"
    PARTIAL_ANSWER = "partial_answer"
    INSUFFICIENT_EVIDENCE = "insufficient_evidence"


class IntentClassification(BaseModel):
    """Structured model output for intent routing (confidence is model-reported, not calibrated)."""

    model_config = ConfigDict(extra="forbid")

    intent: IntentType = Field(
        ...,
        description=(
            "Primary category: 'general' for general concepts, arithmetic calculations, "
            "current date/time, or platform capabilities; 'knowledge' for questions about "
            "uploaded company documents, policies, handbooks, SOPs, or leave policies; "
            "'operations' for customer, order, invoice, payment, support ticket lookups, "
            "refund eligibility checks, or requests to create/modify business records; "
            "'research' for multi-step deep research reports; 'unsupported' for code "
            "execution, bypasses, or secrets."
        ),
    )
    confidence: float = Field(
        ...,
        ge=0.0,
        le=1.0,
        description="Model-reported heuristic confidence between 0.0 and 1.0 (uncalibrated).",
    )
    reason: str = Field(
        ...,
        min_length=3,
        max_length=240,
        description="Concise one-sentence routing justification.",
    )


class KnowledgeGroundedOutput(BaseModel):
    """Structured LLM output referencing only prompt-supplied evidence IDs (e.g. EV-1)."""

    model_config = ConfigDict(extra="forbid")

    answer: str = Field(
        ...,
        min_length=1,
        max_length=8000,
        description="Grounded answer derived strictly from supplied evidence excerpts.",
    )
    status: AnswerStatus = Field(
        ...,
        description=(
            "'answered' if evidence directly supports the complete answer, "
            "'partial_answer' if only part of the question is supported or sources conflict, "
            "'insufficient_evidence' if the evidence does not answer the question."
        ),
    )
    citations: list[str] = Field(
        default_factory=list,
        max_length=20,
        description="List of exact evidence IDs (e.g., ['EV-1', 'EV-2']) supporting claims.",
    )


class KnowledgeQueryRewrite(BaseModel):
    """Bounded structured query rewrite when initial hybrid retrieval finds zero hits."""

    model_config = ConfigDict(extra="forbid")

    rewritten_query: str = Field(
        ...,
        min_length=2,
        max_length=300,
        description="Concise keyword-rich search query preserving original user intent.",
    )


class CitationReference(BaseModel):
    """Server-resolved authoritative source citation returned to API callers."""

    evidence_id: str
    document_id: str
    document_name: str
    chunk_id: str
    chunk_index: int
    page_number: int | None = None
    excerpt: str
    retrieval_source: Literal["vector", "keyword", "hybrid"]


class ToolExecutionSummary(BaseModel):
    """Safe summary of a controlled tool execution."""

    tool_name: str
    status: str
    duration_ms: int
    safe_error_category: str | None = None


class TokenUsageSummary(BaseModel):
    """Aggregated token usage across LLM calls in a workflow run."""

    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None
