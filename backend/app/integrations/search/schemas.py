"""Typed request/response schemas for external web search providers."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class SearchQueryRequest(BaseModel):
    """Server-bounded search query payload (no client-controlled endpoint or credentials)."""

    model_config = ConfigDict(extra="forbid")

    query: str = Field(..., min_length=2, max_length=320)
    max_results: int = Field(default=5, ge=1, le=10)
    search_depth: Literal["basic"] = "basic"


class RawSearchResult(BaseModel):
    """Validated raw item parsed from search provider payload prior to canonicalization."""

    model_config = ConfigDict(extra="ignore")

    title: str = Field(..., min_length=1, max_length=500)
    url: str = Field(..., min_length=1, max_length=2048)
    content: str = Field(default="", max_length=12000)
    score: float | None = None
    published_date: str | None = None


class SearchProviderResponse(BaseModel):
    """Normalized provider response with exact outbound attempt & credit telemetry."""

    model_config = ConfigDict(extra="forbid")

    provider: str
    query: str
    search_depth: Literal["basic"]
    results: list[RawSearchResult] = Field(default_factory=list)
    attempts_used: int = Field(default=1, ge=0)
    retried_count: int = Field(default=0, ge=0)
    duration_ms: int = Field(default=0, ge=0)
    retrieved_at: datetime
    estimated_credits: float = Field(default=0.0, ge=0.0)
    provider_usage_credits: float | None = None
