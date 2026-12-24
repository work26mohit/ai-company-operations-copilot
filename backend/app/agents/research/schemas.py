"""Structured Pydantic schemas for Phase 7 multi-step Research Agent workflows."""

from __future__ import annotations

from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


def _require_all_properties(schema: dict[str, Any]) -> None:
    """Ensure OpenAI/Groq strict JSON-schema compatibility by listing every property in required."""
    props = schema.get("properties")
    if isinstance(props, dict):
        schema["required"] = list(props.keys())
    defs = schema.get("$defs")
    if isinstance(defs, dict):
        for sub_schema in defs.values():
            if isinstance(sub_schema, dict):
                sub_props = sub_schema.get("properties")
                if isinstance(sub_props, dict):
                    sub_schema["required"] = list(sub_props.keys())


class ResearchReportStatus(StrEnum):
    """Research report completeness states (distinct from AgentRun execution_status)."""

    COMPLETED = "completed"
    PARTIAL = "partial"
    INSUFFICIENT_EVIDENCE = "insufficient_evidence"
    FAILED = "failed"


class ResearchPlan(BaseModel):
    """Structured research plan produced prior to outbound search execution."""

    model_config = ConfigDict(extra="forbid", json_schema_extra=_require_all_properties)

    objective: str = Field(...)
    research_questions: list[str] = Field(..., min_length=1)
    search_queries: list[str] = Field(default_factory=list)
    expected_report_sections: list[str] = Field(default_factory=list)
    requires_new_search: bool = Field(
        default=True,
        description=(
            "True when new external web searches are needed; False ONLY when answering a "
            "pure summary/clarification follow-up from the prior persisted research report."
        ),
    )

    @field_validator("objective")
    @classmethod
    def _validate_objective(cls, value: str) -> str:
        cleaned = value.strip()
        if len(cleaned) < 4:
            raise ValueError("Objective must be at least 4 characters.")
        return cleaned[:500]

    @field_validator("research_questions")
    @classmethod
    def _cap_questions(cls, value: list[str]) -> list[str]:
        return [q.strip()[:280] for q in value if q.strip()][:5]

    @field_validator("search_queries")
    @classmethod
    def _cap_queries(cls, value: list[str]) -> list[str]:
        return [q.strip()[:260] for q in value if q.strip()][:4]

    @field_validator("expected_report_sections")
    @classmethod
    def _cap_sections(cls, value: list[str]) -> list[str]:
        return [s.strip()[:160] for s in value if s.strip()][:6]


class NormalizedResearchSource(BaseModel):
    """Authoritative normalized external search source with server-assigned SRC-N ID."""

    model_config = ConfigDict(extra="forbid")

    source_id: str
    title: str
    url: str
    canonical_url: str
    domain: str
    content_excerpt: str
    provider_relevance_score: float | None = None
    published_at: str | None = None
    retrieved_at: str
    search_query: str
    content_type: Literal["search_excerpt"] = "search_excerpt"
    source_type: Literal["official_docs", "academic", "government", "news_or_blog", "web"] = "web"


class ResearchEvidenceAssessment(BaseModel):
    """Structured coverage evaluation deciding whether a second search iteration is needed."""

    model_config = ConfigDict(extra="forbid", json_schema_extra=_require_all_properties)

    covered_questions: list[str] = Field(default_factory=list)
    unanswered_questions: list[str] = Field(default_factory=list)
    conflicting_evidence: list[str] = Field(default_factory=list)
    additional_search_queries: list[str] = Field(default_factory=list)
    should_continue: bool = Field(default=False)


class ResearchFinding(BaseModel):
    """Single factual finding backed by server-assigned SRC-N citations."""

    model_config = ConfigDict(extra="forbid", json_schema_extra=_require_all_properties)

    statement: str = Field(...)
    source_ids: list[str] = Field(default_factory=list)

    @field_validator("statement")
    @classmethod
    def _clip_statement(cls, value: str) -> str:
        return value.strip()[:1200]


class ResearchReportSection(BaseModel):
    """Structured topical section inside a research report."""

    model_config = ConfigDict(extra="forbid", json_schema_extra=_require_all_properties)

    heading: str = Field(...)
    content: str = Field(...)
    source_ids: list[str] = Field(default_factory=list)

    @field_validator("heading")
    @classmethod
    def _clip_heading(cls, value: str) -> str:
        return value.strip()[:200]

    @field_validator("content")
    @classmethod
    def _clip_content(cls, value: str) -> str:
        return value.strip()[:4000]


class ResearchComparisonRow(BaseModel):
    """Structured comparison matrix row when comparing technologies/approaches."""

    model_config = ConfigDict(extra="forbid", json_schema_extra=_require_all_properties)

    criterion: str = Field(...)
    details: list[str] = Field(default_factory=list)
    source_ids: list[str] = Field(default_factory=list)

    @field_validator("criterion")
    @classmethod
    def _clip_criterion(cls, value: str) -> str:
        return value.strip()[:160]


class ResearchReportOutput(BaseModel):
    """Structured LLM output representing the synthesized research report."""

    model_config = ConfigDict(extra="forbid", json_schema_extra=_require_all_properties)

    title: str = Field(...)
    objective: str = Field(...)
    executive_summary: str = Field(...)
    key_findings: list[ResearchFinding] = Field(default_factory=list)
    sections: list[ResearchReportSection] = Field(default_factory=list)
    comparison: list[ResearchComparisonRow] = Field(default_factory=list)
    conclusion: str = Field(...)
    recommendations: list[str] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    unanswered_questions: list[str] = Field(default_factory=list)
    citations: list[str] = Field(default_factory=list)
    status: ResearchReportStatus = Field(default=ResearchReportStatus.COMPLETED)

    @field_validator("title")
    @classmethod
    def _clip_title(cls, value: str) -> str:
        return value.strip()[:240]

    @field_validator("objective")
    @classmethod
    def _clip_objective(cls, value: str) -> str:
        return value.strip()[:500]

    @field_validator("executive_summary")
    @classmethod
    def _clip_summary(cls, value: str) -> str:
        return value.strip()[:2500]

    @field_validator("conclusion")
    @classmethod
    def _clip_conclusion(cls, value: str) -> str:
        return value.strip()[:2000]
