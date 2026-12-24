"""Pydantic request and response schemas for Phase 9 Stage 3A persistence and admin APIs."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.evaluation.schemas import BaselineDeltaItem, EvalCategory


class EvaluationDatasetRead(BaseModel):
    """Persisted versioned evaluation dataset metadata."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    version: str
    category: str
    description: str
    checksum_sha256: str
    case_count: int
    is_synthetic: bool
    created_at: datetime


class EvaluationDatasetListResponse(BaseModel):
    """List of registered versioned evaluation datasets."""

    items: list[EvaluationDatasetRead]
    total: int
    data_origin: Literal["synthetic_fixture"] = "synthetic_fixture"


class EvaluationRunCreateRequest(BaseModel):
    """Admin request to execute an offline Stage 2 evaluation suite and persist results."""

    model_config = ConfigDict(extra="forbid")

    dataset_name: str = Field(..., min_length=2, max_length=128)
    dataset_version: str | None = Field(default=None, min_length=1, max_length=32)
    category: EvalCategory | None = None
    k_values: list[int] = Field(default_factory=lambda: [3, 5, 10], min_length=1, max_length=5)
    min_case_pass_rate: float = Field(default=0.90, ge=0.0, le=1.0)
    baseline_run_id: uuid.UUID | None = None
    idempotency_key: str | None = Field(default=None, min_length=4, max_length=96)
    execute_async: bool = Field(
        default=True,
        description="Execute in a tracked background task and return 202 when True.",
    )

    @model_validator(mode="after")
    def _validate_k_values(self) -> EvaluationRunCreateRequest:
        for k in self.k_values:
            if k < 1 or k > 50:
                raise ValueError("Each k_value must be between 1 and 50.")
        return self


class EvaluationRunRead(BaseModel):
    """Persisted evaluation run summary with explicit data origin and telemetry metadata."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    run_identifier: str
    dataset_id: uuid.UUID
    dataset_name: str | None = None
    dataset_version: str
    triggered_by_user_id: uuid.UUID | None = None
    idempotency_key: str | None = None
    status: str
    eval_mode: str
    data_origin: str
    code_revision: str | None = None
    model_configuration: dict[str, Any] = Field(default_factory=dict)
    k_values: list[int] = Field(default_factory=list)
    summary_metrics: list[dict[str, Any]] = Field(default_factory=list)
    total_cases: int
    passed_cases: int
    failed_cases: int
    case_pass_rate: float | None = None
    total_tokens: int | None = None
    estimated_cost_usd: float | None = None
    threshold_failures: list[str] = Field(default_factory=list)
    error_summary: str | None = None
    baseline_run_id: uuid.UUID | None = None
    trace_id: str | None = None
    langfuse_exported: bool = False
    started_at: datetime | None = None
    completed_at: datetime | None = None
    created_at: datetime


class EvaluationRunListResponse(BaseModel):
    """Paginated persisted evaluation runs."""

    items: list[EvaluationRunRead]
    total: int
    limit: int
    offset: int


class EvaluationResultRead(BaseModel):
    """Single persisted case-metric outcome row."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    evaluation_run_id: uuid.UUID
    evaluation_case_id: uuid.UUID
    case_identifier: str
    category: str
    subcategory: str
    metric_name: str
    metric_tier: str
    metric_status: str
    metric_value: float | None = None
    pass_fail: bool | None = None
    threshold: float | None = None
    duration_ms: int
    details_json: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime


class EvaluationResultListResponse(BaseModel):
    """Paginated persisted evaluation case results."""

    items: list[EvaluationResultRead]
    total: int
    limit: int
    offset: int
    evaluation_run_id: uuid.UUID
    data_origin: str = "synthetic_fixture"


class EvaluationComparisonResponse(BaseModel):
    """Structured regression comparison between a current EvaluationRun and a baseline run."""

    current_run_id: uuid.UUID
    baseline_run_id: uuid.UUID
    dataset_name: str
    current_dataset_version: str
    baseline_dataset_version: str
    current_case_pass_rate: float | None = None
    baseline_case_pass_rate: float | None = None
    pass_rate_delta: float | None = None
    metric_deltas: list[BaselineDeltaItem] = Field(default_factory=list)
    regressions: list[str] = Field(default_factory=list)
    data_origin: Literal["synthetic_fixture"] = "synthetic_fixture"


class AnalyticsWindow(BaseModel):
    """Validated bounded UTC date window for analytics queries (max 90 days)."""

    start_date: date
    end_date: date

    @model_validator(mode="after")
    def _validate_bounds(self) -> AnalyticsWindow:
        if self.end_date < self.start_date:
            raise ValueError("end_date must not precede start_date.")
        if (self.end_date - self.start_date).days > 90:
            raise ValueError("Date range cannot exceed 90 days.")
        return self


class ErrorCategoryCount(BaseModel):
    """Sanitized error category frequency."""

    error_category: str
    count: int


class OverviewAnalyticsResponse(BaseModel):
    """Organization-wide runtime health, latency, token/cost coverage, and evaluation summary."""

    window_start: datetime
    window_end: datetime
    live_data_origin: Literal["live_production_telemetry"] = "live_production_telemetry"
    eval_data_origin: Literal["synthetic_fixture"] = "synthetic_fixture"

    total_runs: int
    succeeded_runs: int
    failed_runs: int
    timed_out_runs: int
    rejected_runs: int
    awaiting_approval_runs: int
    running_runs: int
    success_rate_denominator: int
    workflow_success_rate: float | None = None
    avg_latency_ms: float | None = None
    p95_latency_ms: float | None = None

    total_counted_llm_attempts: int
    physical_llm_attempts: int = 0
    secondary_abandoned_notifications: int = 0
    known_input_tokens: int | None = None
    known_output_tokens: int | None = None
    known_total_tokens: int | None = None
    unknown_token_event_count: int
    known_cost_usd: float | None = None
    known_cost_event_count: int
    unknown_cost_event_count: int
    known_cost_coverage_rate: float | None = None

    total_eval_runs: int
    completed_eval_runs: int
    failed_eval_runs: int
    latest_eval_pass_rate: float | None = None
    error_categories: list[ErrorCategoryCount] = Field(default_factory=list)


class ProviderModelUsageItem(BaseModel):
    """Per-(provider, model) request, retry, fallback, latency, token, and cost stats."""

    provider: str
    model: str
    physical_attempts: int
    total_attempts: int
    counted_attempts: int
    succeeded_attempts: int
    failed_attempts: int
    retry_attempts: int
    fallback_attempts: int
    timeout_attempts: int
    rate_limited_attempts: int
    cancelled_attempts: int
    secondary_abandoned_notifications: int
    abandoned_attempts: int
    provider_error_attempts: int
    avg_latency_ms: float | None = None
    p95_latency_ms: float | None = None
    known_input_tokens: int | None = None
    known_output_tokens: int | None = None
    known_total_tokens: int | None = None
    known_usage_attempts: int
    unknown_token_attempts: int
    known_cost_usd: float | None = None
    known_cost_attempts: int
    unknown_cost_attempts: int
    known_cost_coverage_rate: float | None = None


class LLMUsageAnalyticsResponse(BaseModel):
    """Detailed non-double-counted provider/model LLM telemetry summary."""

    window_start: datetime
    window_end: datetime
    data_origin: Literal["live_production_telemetry"] = "live_production_telemetry"
    physical_attempts: int
    total_attempts: int
    counted_attempts: int
    succeeded_count: int
    failed_count: int
    retry_count: int
    fallback_count: int
    timeout_count: int
    rate_limited_count: int
    cancelled_count: int
    secondary_abandoned_notifications: int
    abandoned_count: int
    provider_error_count: int
    known_total_tokens: int | None = None
    known_usage_attempts: int
    unknown_token_attempts: int
    known_usage_coverage_rate: float | None = None
    known_cost_usd: float | None = None
    known_cost_attempts: int
    known_cost_coverage_rate: float | None = None
    unknown_cost_attempts: int
    by_provider_model: list[ProviderModelUsageItem] = Field(default_factory=list)


class EvaluationReconcileResponse(BaseModel):
    """Result of reconciling expired or interrupted evaluation run leases."""

    reconciled_count: int
    reconciled_run_ids: list[uuid.UUID] = Field(default_factory=list)


class SyntheticEvalSummaryBlock(BaseModel):
    """Latest synthetic evaluation metrics for a domain, kept separate from live traffic."""

    data_origin: Literal["synthetic_fixture"] = "synthetic_fixture"
    run_id: uuid.UUID | None = None
    dataset_name: str | None = None
    dataset_version: str | None = None
    status: str | None = None
    case_pass_rate: float | None = None
    completed_at: datetime | None = None
    metrics: list[dict[str, Any]] = Field(default_factory=list)


class LiveKnowledgeTelemetryBlock(BaseModel):
    """Aggregated live knowledge-workflow retrieval telemetry from persisted agent runs."""

    data_origin: Literal["live_production_telemetry"] = "live_production_telemetry"
    total_knowledge_runs: int
    avg_retrieval_duration_ms: float | None = None
    avg_retrieved_candidates: float | None = None
    avg_selected_evidence: float | None = None
    avg_citations: float | None = None
    answer_status_counts: dict[str, int] = Field(default_factory=dict)


class RAGQualityAnalyticsResponse(BaseModel):
    """RAG retrieval and groundedness metrics separating synthetic benchmarks from live runs."""

    window_start: datetime
    window_end: datetime
    synthetic_evaluation: SyntheticEvalSummaryBlock
    live_runtime_retrieval: LiveKnowledgeTelemetryBlock


class IntentPerformanceItem(BaseModel):
    """Execution breakdown per detected intent."""

    detected_intent: str
    total_runs: int
    succeeded_runs: int
    failed_runs: int
    timed_out_runs: int
    success_rate: float | None = None
    avg_duration_ms: float | None = None


class ToolPerformanceItem(BaseModel):
    """Aggregated tool execution performance across recorded ToolExecution rows."""

    tool_name: str
    total_calls: int
    succeeded_calls: int
    failed_calls: int
    success_rate: float | None = None
    avg_duration_ms: float | None = None
    error_categories: list[ErrorCategoryCount] = Field(default_factory=list)


class AgentPerformanceAnalyticsResponse(BaseModel):
    """Workflow, tool execution, approval, and synthetic evaluation performance overview."""

    window_start: datetime
    window_end: datetime
    data_origin: Literal["live_production_telemetry"] = "live_production_telemetry"
    by_intent: list[IntentPerformanceItem] = Field(default_factory=list)
    tool_metrics: list[ToolPerformanceItem] = Field(default_factory=list)
    approval_status_counts: dict[str, int] = Field(default_factory=dict)
    avg_approval_wait_ms: float | None = None
    research_status_counts: dict[str, int] = Field(default_factory=dict)
    synthetic_domain_runs: dict[str, SyntheticEvalSummaryBlock] = Field(default_factory=dict)


LLMUsageEventStatus = Literal[
    "succeeded",
    "provider_error",
    "timeout",
    "rate_limited",
    "cancelled",
    "abandoned",
]


class LLMUsageEventRead(BaseModel):
    """Sanitized per-attempt LLM usage, retry, fallback, and cost metadata (no prompt/response)."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    invocation_id: str
    agent_run_id: uuid.UUID | None = None
    evaluation_run_id: uuid.UUID | None = None
    request_id: str | None = None
    trace_id: str | None = None
    span_id: str | None = None
    parent_span_id: str | None = None
    call_kind: str
    operation_name: str
    primary_provider: str
    provider: str
    model: str
    attempt_number: int
    repair_attempt: int
    is_retry: bool
    is_fallback: bool
    status: LLMUsageEventStatus | str
    error_category: str | None = None
    abandoned_executor_thread: bool
    counts_toward_totals: bool
    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None
    usage_source: str
    estimated_cost_usd: float | None = None
    cost_status: str
    latency_ms: int
    started_at: datetime | None = None
    ended_at: datetime | None = None
    created_at: datetime


class LLMUsageEventListResponse(BaseModel):
    """Paginated, admin-only per-attempt LLM telemetry correlation listing."""

    items: list[LLMUsageEventRead]
    total: int
    limit: int
    offset: int
    window_start: datetime
    window_end: datetime
    data_origin: Literal["live_production_telemetry"] = "live_production_telemetry"
