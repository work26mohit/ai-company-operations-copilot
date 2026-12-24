"""Pydantic schemas for Stage 2 datasets, tiered metrics, reports, and baselines."""

from __future__ import annotations

from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class EvalCategory(StrEnum):
    """Evaluation domain categories aligned with repository workflows."""

    KNOWLEDGE = "knowledge"
    OPERATIONS = "operations"
    HITL = "hitl"
    RESEARCH = "research"
    SECURITY = "security"


class MetricTier(StrEnum):
    """Strict epistemological separation between deterministic, heuristic, and LLM-judge scores."""

    DETERMINISTIC = "deterministic"
    HEURISTIC = "heuristic"
    LLM_JUDGE = "llm_judge"


class MetricStatus(StrEnum):
    """Explicit evaluation state preventing unknown or unapplicable metrics from reading as 0/1."""

    EVALUATED = "evaluated"
    NOT_APPLICABLE = "not_applicable"
    UNKNOWN = "unknown"
    SKIPPED = "skipped"
    ERROR = "error"


class EvalMethod(StrEnum):
    """Primary evaluation execution method recorded per case."""

    DETERMINISTIC = "deterministic"
    HEURISTIC = "heuristic"
    LLM_JUDGE = "llm_judge"


class EvalRunStatus(StrEnum):
    """Terminal status of an evaluation run."""

    COMPLETED = "completed"
    THRESHOLD_FAILED = "threshold_failed"
    FAILED = "failed"


class EvaluationCaseSpec(BaseModel):
    """Versioned synthetic benchmark case with stable identifier and explicit expected outcome."""

    model_config = ConfigDict(extra="forbid")

    case_id: str = Field(..., min_length=3, max_length=128)
    category: EvalCategory
    subcategory: str = Field(..., min_length=2, max_length=64)
    input: dict[str, Any] = Field(default_factory=dict)
    expected_outcome: dict[str, Any] = Field(default_factory=dict)
    expected_tool: str | None = None
    expected_workflow: str | None = None
    expected_sources: list[str] = Field(default_factory=list)
    evaluation_method: EvalMethod = EvalMethod.DETERMINISTIC
    metadata: dict[str, Any] = Field(default_factory=dict)


class EvaluationDatasetSpec(BaseModel):
    """Self-contained versioned evaluation dataset specification."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., min_length=2, max_length=128)
    version: str = Field(..., min_length=2, max_length=32)
    category: str = Field(..., min_length=2, max_length=32)
    description: str = Field(..., min_length=4, max_length=500)
    cases: list[EvaluationCaseSpec] = Field(default_factory=list)


class LoadedDataset(BaseModel):
    """Validated dataset plus deterministic content SHA-256 checksum."""

    spec: EvaluationDatasetSpec
    checksum_sha256: str
    file_path: str | None = None


class MetricResult(BaseModel):
    """Single case-level evaluation metric output with explicit tier, status, and limitations."""

    metric_name: str
    tier: MetricTier
    status: MetricStatus = MetricStatus.EVALUATED
    value: float | None = None
    passed: bool | None = None
    threshold: float | None = None
    k: int | None = None
    formula: str | None = None
    limitation: str | None = None
    details: dict[str, Any] = Field(default_factory=dict)


class CaseEvaluationResult(BaseModel):
    """Aggregated outcome for one evaluated benchmark case."""

    case_id: str
    dataset_name: str
    dataset_version: str
    category: EvalCategory
    subcategory: str
    evaluation_method: EvalMethod
    passed: bool
    duration_ms: int = Field(ge=0)
    error_category: str | None = None
    metrics: list[MetricResult] = Field(default_factory=list)
    observed_summary: dict[str, Any] = Field(default_factory=dict)


class AggregateMetricSummary(BaseModel):
    """Aggregate metric summary preserving evaluated vs unknown/not-applicable counts."""

    metric_name: str
    tier: MetricTier
    evaluated_count: int = Field(ge=0)
    not_applicable_count: int = Field(default=0, ge=0)
    unknown_count: int = Field(default=0, ge=0)
    skipped_count: int = Field(default=0, ge=0)
    mean_value: float | None = None
    min_value: float | None = None
    max_value: float | None = None
    pass_rate: float | None = None
    threshold: float | None = None
    threshold_passed: bool | None = None
    formula: str | None = None
    limitation: str | None = None


class ThresholdConfig(BaseModel):
    """Configurable pass/fail acceptance gates for evaluation runs."""

    model_config = ConfigDict(extra="forbid")

    min_case_pass_rate: float = Field(default=0.90, ge=0.0, le=1.0)
    min_metric_means: dict[str, float] = Field(default_factory=dict)
    fail_on_security_failure: bool = True
    fail_on_unknown_required: bool = False


class EvalTelemetrySummary(BaseModel):
    """Stage 1 observability correlation attached to an evaluation run."""

    evaluation_run_id: str
    trace_id: str | None = None
    live_llm_calls_used: bool = False
    provider_attempts: int = 0
    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None
    estimated_cost_usd: float | None = None
    langfuse_exported: bool = False


class BaselineDeltaItem(BaseModel):
    """Metric comparison between a prior baseline run and the current run."""

    metric_name: str
    baseline_mean: float | None = None
    current_mean: float | None = None
    delta: float | None = None
    status: Literal["improved", "regressed", "unchanged", "unknown"]


class BaselineComparison(BaseModel):
    """Summary diff against a previously saved JSON evaluation report."""

    baseline_run_id: str | None = None
    baseline_dataset_versions: dict[str, str] = Field(default_factory=dict)
    pass_rate_delta: float | None = None
    metric_deltas: list[BaselineDeltaItem] = Field(default_factory=list)
    regressions: list[str] = Field(default_factory=list)


class EvaluationReport(BaseModel):
    """Top-level portable JSON/Markdown evaluation report artifact (non-DB Stage 2)."""

    evaluation_run_id: str
    status: EvalRunStatus
    dataset_names: list[str]
    dataset_versions: dict[str, str]
    dataset_checksums: dict[str, str]
    code_revision: str | None = None
    generated_at: str
    offline_only: bool = True
    live_llm_used: bool = False
    k_values: list[int] = Field(default_factory=lambda: [3, 5, 10])
    total_cases: int = Field(ge=0)
    passed_cases: int = Field(ge=0)
    failed_cases: int = Field(ge=0)
    case_pass_rate: float = Field(ge=0.0, le=1.0)
    aggregate_metrics: list[AggregateMetricSummary] = Field(default_factory=list)
    case_results: list[CaseEvaluationResult] = Field(default_factory=list)
    threshold_failures: list[str] = Field(default_factory=list)
    telemetry: EvalTelemetrySummary
    baseline_comparison: BaselineComparison | None = None
    limitations: list[str] = Field(default_factory=list)
