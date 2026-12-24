"""Stage 3A service coordinating durable evaluation execution, cancellation, and analytics."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import socket
import uuid
import weakref
from contextlib import suppress
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.exceptions import ConflictError, NotFoundError, ValidationAppError
from app.core.logging import sanitize_log_text
from app.evaluation.datasets import load_datasets
from app.evaluation.reports.generator import compare_reports
from app.evaluation.schemas import (
    AggregateMetricSummary,
    EvalCategory,
    EvalRunStatus,
    EvalTelemetrySummary,
    EvaluationReport,
    ThresholdConfig,
)
from app.evaluation.service import EvaluationService
from app.models.evaluation import EvaluationDataset, EvaluationRun, PersistedEvalRunStatus
from app.models.user import User
from app.observability import ObservabilityTracer
from app.observability.redaction import sanitize_telemetry_attributes
from app.repositories.evaluation_repository import EvaluationRepository
from app.schemas.evaluation import (
    AgentPerformanceAnalyticsResponse,
    AnalyticsWindow,
    ErrorCategoryCount,
    EvaluationComparisonResponse,
    EvaluationDatasetListResponse,
    EvaluationDatasetRead,
    EvaluationReconcileResponse,
    EvaluationResultListResponse,
    EvaluationResultRead,
    EvaluationRunCreateRequest,
    EvaluationRunListResponse,
    EvaluationRunRead,
    IntentPerformanceItem,
    LiveKnowledgeTelemetryBlock,
    LLMUsageAnalyticsResponse,
    LLMUsageEventListResponse,
    LLMUsageEventRead,
    OverviewAnalyticsResponse,
    ProviderModelUsageItem,
    RAGQualityAnalyticsResponse,
    SyntheticEvalSummaryBlock,
    ToolPerformanceItem,
)

logger = logging.getLogger("app.evaluation.persistence")

PROCESS_WORKER_OWNER = f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"[:96]
_SAFE_TELEMETRY_FILTER_RE = re.compile(r"^[A-Za-z0-9_./:-]{1,128}$")


def _validate_telemetry_filter(value: str | None, *, field_name: str, max_len: int) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    if len(cleaned) > max_len or not _SAFE_TELEMETRY_FILTER_RE.match(cleaned):
        raise ValidationAppError(f"Invalid characters or length in '{field_name}' filter.")
    return cleaned

_EVAL_SEMAPHORES: weakref.WeakKeyDictionary[
    asyncio.AbstractEventLoop, dict[int, asyncio.Semaphore]
] = weakref.WeakKeyDictionary()
_ACTIVE_EVAL_TASKS: dict[uuid.UUID, asyncio.Task[None]] = {}


def _get_eval_semaphore(max_concurrent: int) -> asyncio.Semaphore:
    loop = asyncio.get_running_loop()
    per_limit = _EVAL_SEMAPHORES.setdefault(loop, {})
    sem = per_limit.get(max_concurrent)
    if sem is None:
        sem = asyncio.Semaphore(max(1, max_concurrent))
        per_limit[max_concurrent] = sem
    return sem


async def shutdown_active_evaluation_tasks(
    *, session_factory: async_sessionmaker[AsyncSession] | None = None
) -> None:
    """Cancel in-process background tasks and release owned non-terminal leases cleanly."""
    tasks = list(_ACTIVE_EVAL_TASKS.values())
    for task in tasks:
        if not task.done():
            task.cancel()
    for task in tasks:
        with suppress(asyncio.CancelledError, Exception):
            await task
    _ACTIVE_EVAL_TASKS.clear()
    if session_factory is not None:
        try:
            async with session_factory() as db:
                repo = EvaluationRepository(db)
                await repo.reconcile_interrupted_runs(owner_to_release=PROCESS_WORKER_OWNER)
                await db.commit()
        except Exception:
            logger.debug("Evaluation task shutdown reconciliation skipped", exc_info=True)


def resolve_analytics_window(
    *, start_date: date | None, end_date: date | None
) -> tuple[AnalyticsWindow, datetime, datetime]:
    """Validate and resolve a bounded <=90-day UTC analytics window."""
    today_utc = datetime.now(UTC).date()
    resolved_end = end_date or today_utc
    resolved_start = start_date or (resolved_end - timedelta(days=29))
    try:
        window = AnalyticsWindow(start_date=resolved_start, end_date=resolved_end)
    except ValueError as exc:
        raise ValidationAppError(str(exc)) from exc
    start_dt = datetime.combine(window.start_date, time.min, tzinfo=UTC)
    end_dt = datetime.combine(window.end_date, time.max, tzinfo=UTC)
    return window, start_dt, end_dt


def _to_run_read(run: EvaluationRun, *, dataset_name: str | None = None) -> EvaluationRunRead:
    resolved_name = dataset_name
    if resolved_name is None:
        ds = run.__dict__.get("dataset")
        if ds is not None:
            resolved_name = ds.name
    return EvaluationRunRead(
        id=run.id,
        run_identifier=run.run_identifier,
        dataset_id=run.dataset_id,
        dataset_name=resolved_name,
        dataset_version=run.dataset_version,
        triggered_by_user_id=run.triggered_by_user_id,
        idempotency_key=run.idempotency_key,
        status=run.status,
        eval_mode=run.eval_mode,
        data_origin=run.data_origin,
        code_revision=run.code_revision,
        model_configuration=run.model_configuration,
        k_values=run.k_values,
        summary_metrics=run.summary_metrics,
        total_cases=run.total_cases,
        passed_cases=run.passed_cases,
        failed_cases=run.failed_cases,
        case_pass_rate=run.case_pass_rate,
        total_tokens=run.total_tokens,
        estimated_cost_usd=(
            float(run.estimated_cost_usd) if run.estimated_cost_usd is not None else None
        ),
        threshold_failures=run.threshold_failures,
        error_summary=run.error_summary,
        baseline_run_id=run.baseline_run_id,
        trace_id=run.trace_id,
        langfuse_exported=run.langfuse_exported,
        started_at=run.started_at,
        completed_at=run.completed_at,
        created_at=run.created_at,
    )


def _to_synthetic_block(run: EvaluationRun | None) -> SyntheticEvalSummaryBlock:
    if run is None:
        return SyntheticEvalSummaryBlock()
    ds = run.__dict__.get("dataset")
    return SyntheticEvalSummaryBlock(
        run_id=run.id,
        dataset_name=ds.name if ds is not None else None,
        dataset_version=run.dataset_version,
        status=run.status,
        case_pass_rate=run.case_pass_rate,
        completed_at=run.completed_at,
        metrics=list(run.summary_metrics or []),
    )


class EvaluationPersistenceService:
    """Service layer connecting offline Stage 2 evaluation to PostgreSQL and admin APIs."""

    def __init__(
        self,
        *,
        db: AsyncSession,
        settings: Settings,
        session_factory: async_sessionmaker[AsyncSession] | None = None,
        tracer: ObservabilityTracer | None = None,
    ) -> None:
        self._db = db
        self._settings = settings
        self._session_factory = session_factory
        self._tracer = tracer
        self._repo = EvaluationRepository(db)

    async def sync_builtin_datasets(
        self, *, user_id: uuid.UUID | None = None
    ) -> list[EvaluationDataset]:
        """Register built-in versioned synthetic datasets and cases idempotently."""
        loaded = await asyncio.to_thread(load_datasets, None)
        datasets: list[EvaluationDataset] = []
        for item in loaded:
            ds = await self._repo.sync_loaded_dataset(item, created_by_user_id=user_id)
            datasets.append(ds)
        await self._db.commit()
        return datasets

    async def list_datasets(self) -> EvaluationDatasetListResponse:
        """Read-only listing of registered versioned synthetic datasets."""
        items = await self._repo.list_datasets()
        return EvaluationDatasetListResponse(
            items=[EvaluationDatasetRead.model_validate(item) for item in items],
            total=len(items),
        )

    async def sync_datasets(
        self, *, user_id: uuid.UUID | None = None
    ) -> EvaluationDatasetListResponse:
        """Explicit administrative registration of built-in synthetic datasets."""
        await self.sync_builtin_datasets(user_id=user_id)
        return await self.list_datasets()

    @staticmethod
    def _compute_request_fingerprint(
        *,
        dataset_id: uuid.UUID,
        dataset_version: str,
        payload: EvaluationRunCreateRequest,
    ) -> str:
        canonical = json.dumps(
            {
                "dataset_id": str(dataset_id),
                "dataset_version": dataset_version,
                "category": payload.category.value if payload.category else None,
                "k_values": sorted(set(payload.k_values)),
                "min_case_pass_rate": payload.min_case_pass_rate,
                "baseline_run_id": (
                    str(payload.baseline_run_id) if payload.baseline_run_id else None
                ),
            },
            sort_keys=True,
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    async def start_evaluation_run(
        self,
        *,
        user: User,
        payload: EvaluationRunCreateRequest,
    ) -> tuple[EvaluationRunRead, bool]:
        """Create (or safely deduplicate per principal/parameters) an offline evaluation run."""
        dataset = await self._repo.get_dataset_by_name(
            name=payload.dataset_name,
            version=payload.dataset_version,
        )
        if dataset is None:
            raise NotFoundError(
                f"Evaluation dataset '{payload.dataset_name}' is not registered; "
                "synchronize evaluation datasets first."
            )

        fingerprint = self._compute_request_fingerprint(
            dataset_id=dataset.id,
            dataset_version=dataset.version,
            payload=payload,
        )

        if payload.idempotency_key:
            existing = await self._repo.get_run_by_user_and_idempotency_key(
                user_id=user.id,
                idempotency_key=payload.idempotency_key,
            )
            if existing is not None:
                if existing.request_fingerprint and existing.request_fingerprint != fingerprint:
                    raise ConflictError(
                        "Idempotency key was already used with different evaluation parameters."
                    )
                return _to_run_read(existing), False

        if payload.baseline_run_id is not None:
            baseline = await self._repo.get_run_by_id(run_id=payload.baseline_run_id)
            if baseline is None:
                raise NotFoundError("Baseline evaluation run not found")

        run_id = uuid.uuid4()
        run_identifier = f"eval-{run_id.hex[:12]}"
        lease_expiry = (
            datetime.now(UTC) + timedelta(seconds=self._settings.eval_lease_seconds)
            if payload.execute_async and self._session_factory is not None
            else None
        )
        run = EvaluationRun(
            id=run_id,
            run_identifier=run_identifier,
            dataset_id=dataset.id,
            triggered_by_user_id=user.id,
            idempotency_key=payload.idempotency_key,
            request_fingerprint=fingerprint,
            worker_owner=PROCESS_WORKER_OWNER if lease_expiry is not None else None,
            lease_expires_at=lease_expiry,
            status=PersistedEvalRunStatus.PENDING.value,
            eval_mode="offline_deterministic",
            data_origin="synthetic_fixture",
            dataset_version=dataset.version,
            model_configuration={
                "offline_only": True,
                "live_llm_used": False,
                "ragas_enabled": False,
                "min_case_pass_rate": payload.min_case_pass_rate,
                "category": payload.category.value if payload.category else None,
            },
            k_values=list(payload.k_values),
            baseline_run_id=payload.baseline_run_id,
            trace_id=run_identifier,
        )
        try:
            await self._repo.create_run(run)
            await self._db.commit()
        except IntegrityError:
            await self._db.rollback()
            if payload.idempotency_key:
                dedup = await self._repo.get_run_by_user_and_idempotency_key(
                    user_id=user.id,
                    idempotency_key=payload.idempotency_key,
                )
                if dedup is not None:
                    if dedup.request_fingerprint and dedup.request_fingerprint != fingerprint:
                        raise ConflictError(
                            "Idempotency key was already used with different evaluation parameters."
                        ) from None
                    return _to_run_read(dedup), False
            raise

        if payload.execute_async and self._session_factory is not None:
            session_factory = self._session_factory

            async def _bg() -> None:
                try:
                    async with session_factory() as bg_db:
                        await _execute_run_on_session(
                            db=bg_db,
                            settings=self._settings,
                            tracer=self._tracer,
                            session_factory=session_factory,
                            run_id=run.id,
                            dataset_name=dataset.name,
                            dataset_id=dataset.id,
                            category=payload.category,
                            k_values=tuple(payload.k_values),
                            min_case_pass_rate=payload.min_case_pass_rate,
                        )
                finally:
                    _ACTIVE_EVAL_TASKS.pop(run.id, None)

            task = asyncio.create_task(_bg())
            _ACTIVE_EVAL_TASKS[run.id] = task
            created = await self._repo.get_run_by_id(run_id=run.id)
            return _to_run_read(created or run, dataset_name=dataset.name), True

        await _execute_run_on_session(
            db=self._db,
            settings=self._settings,
            tracer=self._tracer,
            session_factory=self._session_factory,
            run_id=run.id,
            dataset_name=dataset.name,
            dataset_id=dataset.id,
            category=payload.category,
            k_values=tuple(payload.k_values),
            min_case_pass_rate=payload.min_case_pass_rate,
        )
        refreshed = await self._repo.get_run_by_id(run_id=run.id)
        return _to_run_read(refreshed or run, dataset_name=dataset.name), True

    async def list_runs(
        self,
        *,
        status_filter: str | None = None,
        dataset_name: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> EvaluationRunListResponse:
        """List persisted evaluation runs with bounded pagination."""
        items, total = await self._repo.list_runs(
            status_filter=status_filter,
            dataset_name=dataset_name,
            limit=limit,
            offset=offset,
        )
        return EvaluationRunListResponse(
            items=[_to_run_read(item) for item in items],
            total=total,
            limit=limit,
            offset=offset,
        )

    async def get_run(self, *, run_id: uuid.UUID) -> EvaluationRunRead:
        """Fetch one persisted EvaluationRun by UUID."""
        run = await self._repo.get_run_by_id(run_id=run_id)
        if run is None:
            raise NotFoundError("Evaluation run not found")
        return _to_run_read(run)

    async def cancel_run(self, *, run_id: uuid.UUID) -> EvaluationRunRead:
        """Atomically cancel a pending or running evaluation run without racing completion."""
        cancelled, run = await self._repo.cancel_run_atomically(run_id=run_id)
        if run is None:
            raise NotFoundError("Evaluation run not found")
        if not cancelled:
            if run.status == PersistedEvalRunStatus.CANCELLED.value:
                return _to_run_read(run)
            raise ConflictError(f"Evaluation run is already in terminal status '{run.status}'")

        await self._db.commit()
        active_task = _ACTIVE_EVAL_TASKS.get(run_id)
        if active_task is not None and not active_task.done():
            active_task.cancel()
        return _to_run_read(run)

    async def reconcile_interrupted_runs(
        self, *, orphan_pending_grace_seconds: int = 30
    ) -> EvaluationReconcileResponse:
        """Reconcile expired-lease or orphaned evaluation runs safely."""
        reconciled = await self._repo.reconcile_interrupted_runs(
            orphan_pending_grace_seconds=orphan_pending_grace_seconds,
        )
        await self._db.commit()
        return EvaluationReconcileResponse(
            reconciled_count=len(reconciled),
            reconciled_run_ids=reconciled,
        )

    async def list_results(
        self,
        *,
        run_id: uuid.UUID,
        category: str | None = None,
        metric_name: str | None = None,
        pass_fail: bool | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> EvaluationResultListResponse:
        """Return paginated case/metric results for an evaluation run."""
        run = await self._repo.get_run_by_id(run_id=run_id)
        if run is None:
            raise NotFoundError("Evaluation run not found")
        items, total = await self._repo.list_results_for_run(
            evaluation_run_id=run_id,
            category=category,
            metric_name=metric_name,
            pass_fail=pass_fail,
            limit=limit,
            offset=offset,
        )
        return EvaluationResultListResponse(
            items=[EvaluationResultRead.model_validate(item) for item in items],
            total=total,
            limit=limit,
            offset=offset,
            evaluation_run_id=run_id,
            data_origin=run.data_origin,
        )

    async def compare_runs(
        self, *, run_id: uuid.UUID, baseline_run_id: uuid.UUID
    ) -> EvaluationComparisonResponse:
        """Compare a completed/threshold_failed evaluation run against a persisted baseline run."""
        current = await self._repo.get_run_by_id(run_id=run_id)
        if current is None:
            raise NotFoundError("Current evaluation run not found")
        baseline = await self._repo.get_run_by_id(run_id=baseline_run_id)
        if baseline is None:
            raise NotFoundError("Baseline evaluation run not found")

        finished_states = {
            PersistedEvalRunStatus.COMPLETED.value,
            PersistedEvalRunStatus.THRESHOLD_FAILED.value,
        }
        if current.status not in finished_states or baseline.status not in finished_states:
            raise ValidationAppError("Both current and baseline runs must be completed to compare.")

        current_ds = current.__dict__.get("dataset")
        baseline_ds = baseline.__dict__.get("dataset")
        if current.dataset_id != baseline.dataset_id:
            raise ValidationAppError("Cannot compare runs from different datasets.")

        ds_name = current_ds.name if current_ds is not None else str(current.dataset_id)
        b_name = baseline_ds.name if baseline_ds is not None else ds_name

        def _to_eval_report(run_obj: EvaluationRun, name: str) -> EvaluationReport:
            return EvaluationReport(
                evaluation_run_id=str(run_obj.id),
                status=EvalRunStatus(run_obj.status),
                dataset_names=[name],
                dataset_versions={name: run_obj.dataset_version},
                dataset_checksums={},
                code_revision=run_obj.code_revision,
                generated_at=(
                    run_obj.completed_at or run_obj.created_at or datetime.now(UTC)
                ).isoformat(),
                offline_only=True,
                live_llm_used=False,
                k_values=list(run_obj.k_values or [3, 5, 10]),
                total_cases=run_obj.total_cases,
                passed_cases=run_obj.passed_cases,
                failed_cases=run_obj.failed_cases,
                case_pass_rate=float(run_obj.case_pass_rate or 0.0),
                aggregate_metrics=[
                    AggregateMetricSummary.model_validate(m)
                    for m in run_obj.summary_metrics
                ],
                case_results=[],
                threshold_failures=list(run_obj.threshold_failures or []),
                telemetry=EvalTelemetrySummary(
                    evaluation_run_id=str(run_obj.id),
                    trace_id=run_obj.trace_id,
                    total_tokens=run_obj.total_tokens,
                    estimated_cost_usd=(
                        float(run_obj.estimated_cost_usd)
                        if run_obj.estimated_cost_usd is not None
                        else None
                    ),
                    langfuse_exported=run_obj.langfuse_exported,
                ),
            )

        comp = compare_reports(
            current=_to_eval_report(current, ds_name),
            baseline_raw=_to_eval_report(baseline, b_name),
        )
        return EvaluationComparisonResponse(
            current_run_id=current.id,
            baseline_run_id=baseline.id,
            dataset_name=ds_name,
            current_dataset_version=current.dataset_version,
            baseline_dataset_version=baseline.dataset_version,
            current_case_pass_rate=current.case_pass_rate,
            baseline_case_pass_rate=baseline.case_pass_rate,
            pass_rate_delta=comp.pass_rate_delta,
            metric_deltas=comp.metric_deltas,
            regressions=comp.regressions,
        )

    async def get_overview_analytics(
        self, *, start_date: date | None = None, end_date: date | None = None
    ) -> OverviewAnalyticsResponse:
        """Compute global run success rates, P95 latency, token/cost coverage, and error totals."""
        _, start_dt, end_dt = resolve_analytics_window(
            start_date=start_date, end_date=end_date
        )
        data = await self._repo.get_overview_metrics(start_dt=start_dt, end_dt=end_dt)
        succeeded = data["succeeded_runs"]
        terminal_den = (
            succeeded
            + data["failed_runs"]
            + data["timed_out_runs"]
            + data["rejected_runs"]
        )
        success_rate = round(succeeded / terminal_den, 6) if terminal_den > 0 else None

        return OverviewAnalyticsResponse(
            window_start=start_dt,
            window_end=end_dt,
            total_runs=data["total_runs"],
            succeeded_runs=succeeded,
            failed_runs=data["failed_runs"],
            timed_out_runs=data["timed_out_runs"],
            rejected_runs=data["rejected_runs"],
            awaiting_approval_runs=data["awaiting_approval_runs"],
            running_runs=data["running_runs"],
            success_rate_denominator=terminal_den,
            workflow_success_rate=success_rate,
            avg_latency_ms=data["avg_latency_ms"],
            p95_latency_ms=data["p95_latency_ms"],
            total_counted_llm_attempts=data["total_counted_llm_attempts"],
            physical_llm_attempts=data["physical_llm_attempts"],
            secondary_abandoned_notifications=data["secondary_abandoned_notifications"],
            known_input_tokens=data["known_input_tokens"],
            known_output_tokens=data["known_output_tokens"],
            known_total_tokens=data["known_total_tokens"],
            unknown_token_event_count=data["unknown_token_event_count"],
            known_cost_usd=data["known_cost_usd"],
            known_cost_event_count=data["known_cost_event_count"],
            unknown_cost_event_count=data["unknown_cost_event_count"],
            known_cost_coverage_rate=(
                round(data["known_cost_event_count"] / data["physical_llm_attempts"], 6)
                if data["physical_llm_attempts"] > 0
                else None
            ),
            total_eval_runs=data["total_eval_runs"],
            completed_eval_runs=data["completed_eval_runs"],
            failed_eval_runs=data["failed_eval_runs"],
            latest_eval_pass_rate=data["latest_eval_pass_rate"],
            error_categories=[ErrorCategoryCount(**item) for item in data["error_categories"]],
        )

    async def get_llm_usage_analytics(
        self, *, start_date: date | None = None, end_date: date | None = None
    ) -> LLMUsageAnalyticsResponse:
        """Compute non-double-counted provider/model usage, retries, fallbacks, and costs."""
        _, start_dt, end_dt = resolve_analytics_window(
            start_date=start_date, end_date=end_date
        )
        raw = await self._repo.get_llm_usage_breakdown(start_dt=start_dt, end_dt=end_dt)
        items = [ProviderModelUsageItem(**row) for row in raw["by_provider_model"]]

        physical_attempts = sum(i.physical_attempts for i in items)
        counted_attempts = sum(i.counted_attempts for i in items)
        known_tok_vals = [i.known_total_tokens for i in items if i.known_total_tokens is not None]
        known_cost_vals = [i.known_cost_usd for i in items if i.known_cost_usd is not None]
        known_usage_attempts = sum(i.known_usage_attempts for i in items)
        known_cost_attempts = sum(i.known_cost_attempts for i in items)
        unknown_cost_attempts = sum(i.unknown_cost_attempts for i in items)
        sec_abandoned = sum(i.secondary_abandoned_notifications for i in items)
        cost_coverage = (
            round(known_cost_attempts / physical_attempts, 6) if physical_attempts > 0 else None
        )
        usage_coverage = (
            round(known_usage_attempts / physical_attempts, 6) if physical_attempts > 0 else None
        )

        return LLMUsageAnalyticsResponse(
            window_start=start_dt,
            window_end=end_dt,
            physical_attempts=physical_attempts,
            total_attempts=physical_attempts,
            counted_attempts=counted_attempts,
            succeeded_count=sum(i.succeeded_attempts for i in items),
            failed_count=sum(i.failed_attempts for i in items),
            retry_count=sum(i.retry_attempts for i in items),
            fallback_count=sum(i.fallback_attempts for i in items),
            timeout_count=sum(i.timeout_attempts for i in items),
            rate_limited_count=sum(i.rate_limited_attempts for i in items),
            cancelled_count=sum(i.cancelled_attempts for i in items),
            secondary_abandoned_notifications=sec_abandoned,
            abandoned_count=sec_abandoned,
            provider_error_count=sum(i.provider_error_attempts for i in items),
            known_total_tokens=sum(known_tok_vals) if known_tok_vals else None,
            known_usage_attempts=known_usage_attempts,
            unknown_token_attempts=sum(i.unknown_token_attempts for i in items),
            known_usage_coverage_rate=usage_coverage,
            known_cost_usd=round(sum(known_cost_vals), 8) if known_cost_vals else None,
            known_cost_attempts=known_cost_attempts,
            known_cost_coverage_rate=cost_coverage,
            unknown_cost_attempts=unknown_cost_attempts,
            by_provider_model=items,
        )

    async def get_rag_quality_analytics(
        self, *, start_date: date | None = None, end_date: date | None = None
    ) -> RAGQualityAnalyticsResponse:
        """Return latest synthetic knowledge RAG quality separated from live retrieval stats."""
        _, start_dt, end_dt = resolve_analytics_window(
            start_date=start_date, end_date=end_date
        )
        latest_kb = await self._repo.get_latest_completed_run_by_dataset(dataset_name="knowledge")
        live = await self._repo.get_live_knowledge_retrieval_stats(
            start_dt=start_dt, end_dt=end_dt
        )
        return RAGQualityAnalyticsResponse(
            window_start=start_dt,
            window_end=end_dt,
            synthetic_evaluation=_to_synthetic_block(latest_kb),
            live_runtime_retrieval=LiveKnowledgeTelemetryBlock(**live),
        )

    async def get_agent_performance_analytics(
        self, *, start_date: date | None = None, end_date: date | None = None
    ) -> AgentPerformanceAnalyticsResponse:
        """Return intent stats, tool outcomes, approval counts, and domain evaluations."""
        _, start_dt, end_dt = resolve_analytics_window(
            start_date=start_date, end_date=end_date
        )
        stats = await self._repo.get_agent_performance_stats(start_dt=start_dt, end_dt=end_dt)

        by_intent: list[IntentPerformanceItem] = []
        for row in stats["intent_rows"]:
            total = int(row.total_runs or 0)
            succeeded = int(row.succeeded or 0)
            failed = int(row.failed or 0)
            by_intent.append(
                IntentPerformanceItem(
                    detected_intent=str(row.detected_intent),
                    total_runs=total,
                    succeeded_runs=succeeded,
                    failed_runs=failed,
                    timed_out_runs=int(row.timed_out or 0),
                    success_rate=(
                        round(succeeded / (succeeded + failed), 6)
                        if (succeeded + failed) > 0
                        else None
                    ),
                    avg_duration_ms=(
                        float(row.avg_duration_ms) if row.avg_duration_ms is not None else None
                    ),
                )
            )

        tool_metrics: list[ToolPerformanceItem] = []
        err_map: dict[str, list[dict[str, Any]]] = stats["tool_err_map"]
        for row in stats["tool_rows"]:
            tname = str(row.tool_name)
            total_c = int(row.total_calls or 0)
            succ_c = int(row.succeeded_calls or 0)
            fail_c = int(row.failed_calls or 0)
            tool_metrics.append(
                ToolPerformanceItem(
                    tool_name=tname,
                    total_calls=total_c,
                    succeeded_calls=succ_c,
                    failed_calls=fail_c,
                    success_rate=round(succ_c / total_c, 6) if total_c > 0 else None,
                    avg_duration_ms=(
                        float(row.avg_duration_ms) if row.avg_duration_ms is not None else None
                    ),
                    error_categories=[
                        ErrorCategoryCount(**e) for e in err_map.get(tname, [])
                    ],
                )
            )

        synthetic_domains: dict[str, SyntheticEvalSummaryBlock] = {}
        for domain in ("operations", "research", "security"):
            latest = await self._repo.get_latest_completed_run_by_dataset(dataset_name=domain)
            synthetic_domains[domain] = _to_synthetic_block(latest)

        return AgentPerformanceAnalyticsResponse(
            window_start=start_dt,
            window_end=end_dt,
            by_intent=by_intent,
            tool_metrics=tool_metrics,
            approval_status_counts=stats["approval_status_counts"],
            avg_approval_wait_ms=stats["avg_approval_wait_ms"],
            research_status_counts=stats["research_status_counts"],
            synthetic_domain_runs=synthetic_domains,
        )

    async def list_telemetry_events(
        self,
        *,
        start_date: date | None = None,
        end_date: date | None = None,
        trace_id: str | None = None,
        request_id: str | None = None,
        agent_run_id: uuid.UUID | None = None,
        invocation_id: str | None = None,
        provider: str | None = None,
        model: str | None = None,
        status_filter: str | None = None,
        limit: int = 25,
        offset: int = 0,
    ) -> LLMUsageEventListResponse:
        """List sanitized per-attempt LLM usage events with validated correlation filters."""
        _, start_dt, end_dt = resolve_analytics_window(
            start_date=start_date, end_date=end_date
        )
        safe_trace_id = _validate_telemetry_filter(trace_id, field_name="trace_id", max_len=64)
        safe_request_id = _validate_telemetry_filter(
            request_id, field_name="request_id", max_len=64
        )
        safe_invocation_id = _validate_telemetry_filter(
            invocation_id, field_name="invocation_id", max_len=64
        )
        safe_provider = _validate_telemetry_filter(provider, field_name="provider", max_len=32)
        safe_model = _validate_telemetry_filter(model, field_name="model", max_len=128)

        rows, total = await self._repo.list_telemetry_events(
            start_dt=start_dt,
            end_dt=end_dt,
            trace_id=safe_trace_id,
            request_id=safe_request_id,
            agent_run_id=agent_run_id,
            invocation_id=safe_invocation_id,
            provider=safe_provider,
            model=safe_model,
            status_filter=status_filter,
            limit=limit,
            offset=offset,
        )
        items = [
            LLMUsageEventRead(
                id=row.id,
                invocation_id=sanitize_log_text(row.invocation_id)[:64],
                agent_run_id=row.agent_run_id,
                evaluation_run_id=row.evaluation_run_id,
                request_id=sanitize_log_text(row.request_id)[:64] if row.request_id else None,
                trace_id=sanitize_log_text(row.trace_id)[:64] if row.trace_id else None,
                span_id=sanitize_log_text(row.span_id)[:64] if row.span_id else None,
                parent_span_id=(
                    sanitize_log_text(row.parent_span_id)[:64] if row.parent_span_id else None
                ),
                call_kind=row.call_kind,
                operation_name=sanitize_log_text(row.operation_name)[:128],
                primary_provider=row.primary_provider,
                provider=row.provider,
                model=row.model,
                attempt_number=row.attempt_number,
                repair_attempt=row.repair_attempt,
                is_retry=row.is_retry,
                is_fallback=row.is_fallback,
                status=row.status,
                error_category=(
                    sanitize_log_text(row.error_category)[:64] if row.error_category else None
                ),
                abandoned_executor_thread=row.abandoned_executor_thread,
                counts_toward_totals=row.counts_toward_totals,
                input_tokens=row.input_tokens,
                output_tokens=row.output_tokens,
                total_tokens=row.total_tokens,
                usage_source=row.usage_source,
                estimated_cost_usd=(
                    float(row.estimated_cost_usd) if row.estimated_cost_usd is not None else None
                ),
                cost_status=row.cost_status,
                latency_ms=row.latency_ms,
                started_at=row.started_at,
                ended_at=row.ended_at,
                created_at=row.created_at,
            )
            for row in rows
        ]
        return LLMUsageEventListResponse(
            items=items,
            total=total,
            limit=limit,
            offset=offset,
            window_start=start_dt,
            window_end=end_dt,
        )


async def _execute_run_on_session(
    *,
    db: AsyncSession,
    settings: Settings,
    tracer: ObservabilityTracer | None,
    session_factory: async_sessionmaker[AsyncSession] | None,
    run_id: uuid.UUID,
    dataset_name: str,
    dataset_id: uuid.UUID,
    category: EvalCategory | None,
    k_values: tuple[int, ...],
    min_case_pass_rate: float,
) -> None:
    """Execute bounded offline evaluation with lease heartbeats and atomic result storage."""
    repo = EvaluationRepository(db)
    sem = _get_eval_semaphore(settings.eval_max_concurrent_runs)
    heartbeat_task: asyncio.Task[None] | None = None
    try:
        async with sem:
            lease_exp = datetime.now(UTC) + timedelta(seconds=settings.eval_lease_seconds)
            claimed = await repo.claim_run_for_execution(
                run_id=run_id,
                worker_owner=PROCESS_WORKER_OWNER,
                lease_expires_at=lease_exp,
            )
            if not claimed:
                await db.rollback()
                return
            await db.commit()

            if session_factory is not None:

                async def _heartbeat() -> None:
                    while True:
                        await asyncio.sleep(float(settings.eval_heartbeat_interval_seconds))
                        async with session_factory() as hb_db:
                            hb_repo = EvaluationRepository(hb_db)
                            still_owned = await hb_repo.renew_run_lease(
                                run_id=run_id,
                                worker_owner=PROCESS_WORKER_OWNER,
                                lease_expires_at=datetime.now(UTC)
                                + timedelta(seconds=settings.eval_lease_seconds),
                            )
                            await hb_db.commit()
                            if not still_owned:
                                break

                heartbeat_task = asyncio.create_task(_heartbeat())

            thresholds = ThresholdConfig(min_case_pass_rate=min_case_pass_rate)
            eval_svc = EvaluationService(settings=settings, tracer=tracer)
            report = await asyncio.wait_for(
                eval_svc.run_offline(
                    datasets=[dataset_name],
                    category=category,
                    k_values=k_values,
                    thresholds=thresholds,
                ),
                timeout=float(settings.eval_execution_timeout_seconds),
            )

            case_map = await repo.get_case_map_for_dataset(dataset_id=dataset_id)
            result_rows: list[dict[str, Any]] = []
            for cr in report.case_results:
                case_uuid = case_map.get(cr.case_id)
                if case_uuid is None:
                    continue
                for m in cr.metrics:
                    safe_details = sanitize_telemetry_attributes(
                        m.details,
                        include_text_payloads=False,
                        max_payload_chars=settings.observability_max_payload_chars,
                    )
                    result_rows.append(
                        {
                            "id": uuid.uuid4(),
                            "evaluation_run_id": run_id,
                            "evaluation_case_id": case_uuid,
                            "case_identifier": cr.case_id[:128],
                            "category": cr.category.value[:32],
                            "subcategory": cr.subcategory[:64],
                            "metric_name": m.metric_name[:96],
                            "metric_tier": m.tier.value[:24],
                            "metric_status": m.status.value[:24],
                            "metric_value": m.value,
                            "pass_fail": m.passed,
                            "threshold": m.threshold,
                            "duration_ms": cr.duration_ms,
                            "details_json": safe_details,
                        }
                    )

            final_status = (
                PersistedEvalRunStatus.COMPLETED
                if report.status == EvalRunStatus.COMPLETED
                else PersistedEvalRunStatus.THRESHOLD_FAILED
            )
            est_cost = (
                Decimal(str(round(report.telemetry.estimated_cost_usd, 8)))
                if report.telemetry.estimated_cost_usd is not None
                else None
            )
            completed = await repo.complete_run_with_results(
                run_id=run_id,
                status=final_status,
                code_revision=report.code_revision,
                summary_metrics=[m.model_dump(mode="json") for m in report.aggregate_metrics],
                total_cases=report.total_cases,
                passed_cases=report.passed_cases,
                failed_cases=report.failed_cases,
                case_pass_rate=report.case_pass_rate,
                total_tokens=report.telemetry.total_tokens,
                estimated_cost_usd=est_cost,
                threshold_failures=list(report.threshold_failures),
                trace_id=report.telemetry.trace_id,
                langfuse_exported=report.telemetry.langfuse_exported,
                result_rows=result_rows,
                worker_owner=PROCESS_WORKER_OWNER,
            )
            if completed is None:
                await db.rollback()
                return
            await db.commit()
    except asyncio.CancelledError:
        await db.rollback()
        await repo.mark_failed_or_cancelled(
            run_id=run_id,
            status=PersistedEvalRunStatus.CANCELLED,
            error_summary="Evaluation execution was cancelled.",
            worker_owner=PROCESS_WORKER_OWNER,
        )
        await db.commit()
    except TimeoutError:
        await db.rollback()
        await repo.mark_failed_or_cancelled(
            run_id=run_id,
            status=PersistedEvalRunStatus.FAILED,
            error_summary="Evaluation execution exceeded configured timeout budget.",
            worker_owner=PROCESS_WORKER_OWNER,
        )
        await db.commit()
    except Exception as exc:
        await db.rollback()
        logger.warning(
            "Evaluation execution failed cleanly",
            extra={"evaluation_run_id": str(run_id), "error_type": type(exc).__name__},
        )
        await repo.mark_failed_or_cancelled(
            run_id=run_id,
            status=PersistedEvalRunStatus.FAILED,
            error_summary=f"Evaluation failed ({type(exc).__name__}).",
            worker_owner=PROCESS_WORKER_OWNER,
        )
        await db.commit()
    finally:
        if heartbeat_task is not None and not heartbeat_task.done():
            heartbeat_task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await heartbeat_task
