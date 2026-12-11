"""Pydantic schemas for LangGraph structured outputs and telemetry summaries."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class IntentType(StrEnum):
    """Supported intent classifications for Phase 3 conditional routing."""

    GENERAL = "general"
    KNOWLEDGE = "knowledge"
    OPERATIONS = "operations"
    RESEARCH = "research"
    UNSUPPORTED = "unsupported"


class IntentClassification(BaseModel):
    """Structured model output for intent routing (confidence is model-reported, not calibrated)."""

    model_config = ConfigDict(extra="forbid")

    intent: IntentType = Field(
        ...,
        description=(
            "Primary category: 'general' for general questions, math, datetime, or platform "
            "capabilities; 'knowledge' for company document Q&A; 'operations' for business "
            "actions/tickets; 'research' for multi-step deep research; 'unsupported' otherwise."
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


class ToolExecutionSummary(BaseModel):
    """Safe summary of a controlled tool execution."""

    tool_name: str
    status: str
    duration_ms: int
    safe_error_category: str | None = None


class TokenUsageSummary(BaseModel):
    """Aggregated token usage across LLM calls in a workflow run."""

    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
