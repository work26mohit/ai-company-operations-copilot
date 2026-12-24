"""Async repository for Stage 3A evaluation persistence, LLM usage queries, and analytics."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import case, func, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.exceptions import ConflictError
from app.evaluation.schemas import LoadedDataset
from app.models.agent_run import AgentRun, AgentRunStatus
from app.models.approval import ApprovalRequest
from app.models.evaluation import (
    EvaluationCase,
    EvaluationDataset,
    EvaluationResult,
    EvaluationRun,
    LLMUsageEvent,
    PersistedEvalRunStatus,
)
from app.models.tool_execution import ToolExecution

TERMINAL_EVAL_STATUSES = frozenset(
    {
        PersistedEvalRunStatus.COMPLETED.value,
        PersistedEvalRunStatus.THRESHOLD_FAILED.value,
        PersistedEvalRunStatus.FAILED.value,
        PersistedEvalRunStatus.CANCELLED.value,
    }
)

_DATASET_KEY_TO_CANONICAL_NAMES: dict[str, tuple[str, ...]] = {
    "knowledge": ("knowledge", "copilot_knowledge_eval"),
    "operations": ("operations", "copilot_operations_and_hitl_eval"),
    "research": ("research", "copilot_research_eval"),
    "security": ("security", "copilot_security_eval"),
}


def _candidate_dataset_names(name: str) -> tuple[str, ...]:
    if name in _DATASET_KEY_TO_CANONICAL_NAMES:
        return _DATASET_KEY_TO_CANONICAL_NAMES[name]
    return (name,)


def _float_or_none(value: Any) -> float | None:
    if value is None:
        return None
    return float(value)


def _int_or_none(value: Any) -> int | None:
    if value is None:
        return None
    return int(value)


class EvaluationRepository:
    """PostgreSQL repository for versioned datasets, evaluation runs, and analytics."""

    def __init__(self, db: AsyncSession) -> None:
        self._db = db

    async def sync_loaded_dataset(
        self,
        loaded: LoadedDataset,
        *,
        created_by_user_id: uuid.UUID | None = None,
    ) -> EvaluationDataset:
        """Idempotently register a validated synthetic dataset and its cases."""
        spec = loaded.spec
        stmt = select(EvaluationDataset).where(
            EvaluationDataset.name == spec.name,
            EvaluationDataset.version == spec.version,
        )
        existing = (await self._db.execute(stmt)).scalar_one_or_none()
        if existing is not None:
            if (
                existing.checksum_sha256 != loaded.checksum_sha256[:64]
                or existing.case_count != len(spec.cases)
            ):
                raise ConflictError(
                    f"Dataset '{spec.name}' version '{spec.version}' already registered "
                    "with conflicting content; publish a new dataset version instead."
                )
        else:
            ds_insert = (
                pg_insert(EvaluationDataset)
                .values(
                    id=uuid.uuid4(),
                    name=spec.name[:128],
                    version=spec.version[:32],
                    category=spec.category[:32],
                    description=spec.description,
                    checksum_sha256=loaded.checksum_sha256[:64],
                    case_count=len(spec.cases),
                    is_synthetic=True,
                    created_by_user_id=created_by_user_id,
                )
                .on_conflict_do_nothing(index_elements=["name", "version"])
            )
            await self._db.execute(ds_insert)
            existing = (await self._db.execute(stmt)).scalar_one()

        if spec.cases:
            case_rows = [
                {
                    "id": uuid.uuid4(),
                    "dataset_id": existing.id,
                    "case_identifier": c.case_id[:128],
                    "category": c.category.value[:32],
                    "subcategory": c.subcategory[:64],
                    "evaluation_method": c.evaluation_method.value[:24],
                    "input_payload": c.input,
                    "expected_outcome": c.expected_outcome,
                    "expected_sources": c.expected_sources,
                    "metadata_json": c.metadata,
                }
                for c in spec.cases
            ]
            case_insert = (
                pg_insert(EvaluationCase)
                .values(case_rows)
                .on_conflict_do_nothing(index_elements=["dataset_id", "case_identifier"])
            )
            await self._db.execute(case_insert)
        await self._db.flush()
        return existing

    async def list_datasets(self) -> list[EvaluationDataset]:
        """List all registered evaluation datasets ordered by name and creation timestamp."""
        stmt = select(EvaluationDataset).order_by(
            EvaluationDataset.name.asc(), EvaluationDataset.created_at.desc()
        )
        return list((await self._db.execute(stmt)).scalars().all())

    async def get_dataset_by_name(
        self, *, name: str, version: str | None = None
    ) -> EvaluationDataset | None:
        """Fetch dataset by canonical name or short registry key (defaults to latest)."""
        candidates = _candidate_dataset_names(name)
        stmt = select(EvaluationDataset).where(EvaluationDataset.name.in_(candidates))
        if version is not None:
            stmt = stmt.where(EvaluationDataset.version == version)
        stmt = stmt.order_by(EvaluationDataset.created_at.desc()).limit(1)
        return (await self._db.execute(stmt)).scalar_one_or_none()

    async def get_case_map_for_dataset(
        self, *, dataset_id: uuid.UUID
    ) -> dict[str, uuid.UUID]:
        """Map case_identifier -> EvaluationCase.id for a dataset."""
        stmt = select(EvaluationCase.case_identifier, EvaluationCase.id).where(
            EvaluationCase.dataset_id == dataset_id
        )
        rows = (await self._db.execute(stmt)).all()
        return {str(identifier): case_uuid for identifier, case_uuid in rows}

    async def get_run_by_id(self, *, run_id: uuid.UUID) -> EvaluationRun | None:
        """Fetch a persisted EvaluationRun with its dataset metadata."""
        stmt = (
            select(EvaluationRun)
            .options(selectinload(EvaluationRun.dataset))
            .where(EvaluationRun.id == run_id)
        )
        return (await self._db.execute(stmt)).scalar_one_or_none()

    async def get_run_by_user_and_idempotency_key(
        self,
        *,
        user_id: uuid.UUID,
        idempotency_key: str,
    ) -> EvaluationRun | None:
        """Fetch an existing EvaluationRun scoped strictly to triggering user and key."""
        stmt = (
            select(EvaluationRun)
            .options(selectinload(EvaluationRun.dataset))
            .where(
                EvaluationRun.triggered_by_user_id == user_id,
                EvaluationRun.idempotency_key == idempotency_key,
            )
        )
        return (await self._db.execute(stmt)).scalar_one_or_none()

    async def create_run(self, run: EvaluationRun) -> EvaluationRun:
        """Insert a new EvaluationRun record cleanly."""
        self._db.add(run)
        await self._db.flush()
        await self._db.refresh(run)
        return run

    async def claim_run_for_execution(
        self,
        *,
        run_id: uuid.UUID,
        worker_owner: str,
        lease_expires_at: datetime,
    ) -> bool:
        """Atomically claim a pending or expired-lease run for this worker process."""
        now = datetime.now(UTC)
        stmt = (
            update(EvaluationRun)
            .where(
                EvaluationRun.id == run_id,
                EvaluationRun.status.in_(
                    [PersistedEvalRunStatus.PENDING.value, PersistedEvalRunStatus.RUNNING.value]
                ),
                or_(
                    EvaluationRun.worker_owner.is_(None),
                    EvaluationRun.worker_owner == worker_owner,
                    EvaluationRun.lease_expires_at.is_(None),
                    EvaluationRun.lease_expires_at < now,
                ),
            )
            .values(
                status=PersistedEvalRunStatus.RUNNING.value,
                worker_owner=worker_owner[:96],
                lease_expires_at=lease_expires_at,
                started_at=func.coalesce(EvaluationRun.started_at, now),
            )
            .returning(EvaluationRun.id)
        )
        claimed_id = (await self._db.execute(stmt)).scalar_one_or_none()
        return claimed_id is not None

    async def renew_run_lease(
        self,
        *,
        run_id: uuid.UUID,
        worker_owner: str,
        lease_expires_at: datetime,
    ) -> bool:
        """Extend execution lease while actively owned and still running."""
        stmt = (
            update(EvaluationRun)
            .where(
                EvaluationRun.id == run_id,
                EvaluationRun.status == PersistedEvalRunStatus.RUNNING.value,
                EvaluationRun.worker_owner == worker_owner,
            )
            .values(lease_expires_at=lease_expires_at)
            .returning(EvaluationRun.id)
        )
        return (await self._db.execute(stmt)).scalar_one_or_none() is not None

    async def cancel_run_atomically(
        self, *, run_id: uuid.UUID, reason: str = "Cancelled by administrator."
    ) -> tuple[bool, EvaluationRun | None]:
        """Atomically transition pending/running run to cancelled without racing completion."""
        now = datetime.now(UTC)
        stmt = (
            update(EvaluationRun)
            .where(
                EvaluationRun.id == run_id,
                EvaluationRun.status.in_(
                    [PersistedEvalRunStatus.PENDING.value, PersistedEvalRunStatus.RUNNING.value]
                ),
            )
            .values(
                status=PersistedEvalRunStatus.CANCELLED.value,
                error_summary=reason[:500],
                lease_expires_at=None,
                completed_at=now,
            )
            .returning(EvaluationRun.id)
        )
        cancelled_id = (await self._db.execute(stmt)).scalar_one_or_none()
        run = await self.get_run_by_id(run_id=run_id)
        return cancelled_id is not None, run

    async def mark_failed_or_cancelled(
        self,
        *,
        run_id: uuid.UUID,
        status: PersistedEvalRunStatus,
        error_summary: str | None = None,
        worker_owner: str | None = None,
    ) -> EvaluationRun | None:
        """Atomically finalize an interrupted, timed-out, failed, or cancelled run."""
        now = datetime.now(UTC)
        conditions = [
            EvaluationRun.id == run_id,
            EvaluationRun.status.in_(
                [PersistedEvalRunStatus.PENDING.value, PersistedEvalRunStatus.RUNNING.value]
            ),
        ]
        if worker_owner is not None:
            conditions.append(
                or_(
                    EvaluationRun.worker_owner.is_(None),
                    EvaluationRun.worker_owner == worker_owner,
                )
            )
        stmt = (
            update(EvaluationRun)
            .where(*conditions)
            .values(
                status=status.value,
                error_summary=error_summary[:500] if error_summary else None,
                lease_expires_at=None,
                completed_at=now,
            )
            .returning(EvaluationRun.id)
        )
        await self._db.execute(stmt)
        return await self.get_run_by_id(run_id=run_id)

    async def reconcile_interrupted_runs(
        self,
        *,
        now: datetime | None = None,
        owner_to_release: str | None = None,
        orphan_pending_grace_seconds: int = 30,
    ) -> list[uuid.UUID]:
        """Mark expired-lease or orphaned non-terminal runs as failed safely."""
        schema_present = (
            await self._db.execute(text("SELECT to_regclass('public.evaluation_runs')"))
        ).scalar_one_or_none()
        if schema_present is None:
            return []

        ref_now = now or datetime.now(UTC)
        grace_cutoff = ref_now - timedelta(seconds=orphan_pending_grace_seconds)

        stale_conditions = [
            EvaluationRun.lease_expires_at < ref_now,
            (
                EvaluationRun.worker_owner.is_(None)
                & (EvaluationRun.created_at < grace_cutoff)
            ),
        ]
        if owner_to_release:
            stale_conditions.append(EvaluationRun.worker_owner == owner_to_release)

        stmt = (
            update(EvaluationRun)
            .where(
                EvaluationRun.status.in_(
                    [PersistedEvalRunStatus.PENDING.value, PersistedEvalRunStatus.RUNNING.value]
                ),
                or_(*stale_conditions),
            )
            .values(
                status=PersistedEvalRunStatus.FAILED.value,
                error_summary=(
                    "Interrupted before completion (worker restart or expired execution lease)."
                ),
                lease_expires_at=None,
                completed_at=ref_now,
            )
            .returning(EvaluationRun.id)
        )
        return list((await self._db.execute(stmt)).scalars().all())

    async def complete_run_with_results(
        self,
        *,
        run_id: uuid.UUID,
        status: PersistedEvalRunStatus,
        code_revision: str | None,
        summary_metrics: list[dict[str, Any]],
        total_cases: int,
        passed_cases: int,
        failed_cases: int,
        case_pass_rate: float | None,
        total_tokens: int | None,
        estimated_cost_usd: Decimal | None,
        threshold_failures: list[str],
        trace_id: str | None,
        langfuse_exported: bool,
        result_rows: list[dict[str, Any]],
        worker_owner: str | None = None,
    ) -> EvaluationRun | None:
        """Atomically persist run summary + results only while run remains owned and active."""
        now = datetime.now(UTC)
        conditions = [
            EvaluationRun.id == run_id,
            EvaluationRun.status.in_(
                [PersistedEvalRunStatus.PENDING.value, PersistedEvalRunStatus.RUNNING.value]
            ),
        ]
        if worker_owner is not None:
            conditions.append(
                or_(
                    EvaluationRun.worker_owner.is_(None),
                    EvaluationRun.worker_owner == worker_owner,
                )
            )

        update_stmt = (
            update(EvaluationRun)
            .where(*conditions)
            .values(
                status=status.value,
                code_revision=code_revision[:64] if code_revision else None,
                summary_metrics=summary_metrics,
                total_cases=total_cases,
                passed_cases=passed_cases,
                failed_cases=failed_cases,
                case_pass_rate=case_pass_rate,
                total_tokens=total_tokens,
                estimated_cost_usd=estimated_cost_usd,
                threshold_failures=threshold_failures,
                trace_id=trace_id[:64] if trace_id else EvaluationRun.trace_id,
                langfuse_exported=langfuse_exported,
                lease_expires_at=None,
                completed_at=now,
            )
            .returning(EvaluationRun.id)
        )
        updated_id = (await self._db.execute(update_stmt)).scalar_one_or_none()
        if updated_id is None:
            # Cancelled mid-flight or stolen after lease expiration: do not persist results.
            return None

        if result_rows:
            insert_stmt = (
                pg_insert(EvaluationResult)
                .values(result_rows)
                .on_conflict_do_nothing(
                    index_elements=["evaluation_run_id", "evaluation_case_id", "metric_name"]
                )
            )
            await self._db.execute(insert_stmt)

        await self._db.flush()
        return await self.get_run_by_id(run_id=run_id)

    async def list_runs(
        self,
        *,
        status_filter: str | None = None,
        dataset_name: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[EvaluationRun], int]:
        """Return paginated EvaluationRuns with optional status and dataset filters."""
        base = select(EvaluationRun).join(
            EvaluationDataset, EvaluationRun.dataset_id == EvaluationDataset.id
        )
        if status_filter:
            base = base.where(EvaluationRun.status == status_filter)
        if dataset_name:
            base = base.where(
                EvaluationDataset.name.in_(_candidate_dataset_names(dataset_name))
            )

        count_stmt = select(func.count()).select_from(base.subquery())
        total = int((await self._db.execute(count_stmt)).scalar_one())

        items_stmt = (
            base.options(selectinload(EvaluationRun.dataset))
            .order_by(EvaluationRun.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
        items = list((await self._db.execute(items_stmt)).scalars().all())
        return items, total

    async def list_results_for_run(
        self,
        *,
        evaluation_run_id: uuid.UUID,
        category: str | None = None,
        metric_name: str | None = None,
        pass_fail: bool | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[EvaluationResult], int]:
        """Return paginated EvaluationResult rows for a persisted run."""
        base = select(EvaluationResult).where(
            EvaluationResult.evaluation_run_id == evaluation_run_id
        )
        if category:
            base = base.where(EvaluationResult.category == category)
        if metric_name:
            base = base.where(EvaluationResult.metric_name == metric_name)
        if pass_fail is not None:
            base = base.where(EvaluationResult.pass_fail.is_(pass_fail))

        count_sub = select(func.count()).select_from(base.subquery())
        total = int((await self._db.execute(count_sub)).scalar_one())
        items_stmt = (
            base.order_by(
                EvaluationResult.case_identifier.asc(),
                EvaluationResult.metric_name.asc(),
            )
            .limit(limit)
            .offset(offset)
        )
        items = list((await self._db.execute(items_stmt)).scalars().all())
        return items, total

    async def get_latest_completed_run_by_dataset(
        self, *, dataset_name: str
    ) -> EvaluationRun | None:
        """Return most recent completed/threshold_failed evaluation run for a named dataset."""
        stmt = (
            select(EvaluationRun)
            .join(EvaluationDataset, EvaluationRun.dataset_id == EvaluationDataset.id)
            .options(selectinload(EvaluationRun.dataset))
            .where(
                EvaluationDataset.name.in_(_candidate_dataset_names(dataset_name)),
                EvaluationRun.status.in_(
                    [
                        PersistedEvalRunStatus.COMPLETED.value,
                        PersistedEvalRunStatus.THRESHOLD_FAILED.value,
                    ]
                ),
            )
            .order_by(EvaluationRun.completed_at.desc(), EvaluationRun.created_at.desc())
            .limit(1)
        )
        return (await self._db.execute(stmt)).scalar_one_or_none()

    async def get_overview_metrics(
        self, *, start_dt: datetime, end_dt: datetime
    ) -> dict[str, Any]:
        """Aggregate workflow health, latency percentiles, token/cost coverage, and errors."""
        run_stmt = select(
            func.count().label("total_runs"),
            func.count()
            .filter(AgentRun.execution_status == AgentRunStatus.COMPLETED.value)
            .label("succeeded"),
            func.count()
            .filter(AgentRun.execution_status == AgentRunStatus.FAILED.value)
            .label("failed"),
            func.count()
            .filter(AgentRun.execution_status == AgentRunStatus.TIMED_OUT.value)
            .label("timed_out"),
            func.count()
            .filter(AgentRun.execution_status == AgentRunStatus.REJECTED.value)
            .label("rejected"),
            func.count()
            .filter(AgentRun.execution_status == AgentRunStatus.AWAITING_APPROVAL.value)
            .label("awaiting_approval"),
            func.count()
            .filter(AgentRun.execution_status == AgentRunStatus.RUNNING.value)
            .label("running"),
            func.avg(AgentRun.duration_ms)
            .filter(AgentRun.duration_ms.is_not(None))
            .label("avg_latency_ms"),
            func.percentile_cont(0.95)
            .within_group(AgentRun.duration_ms)
            .filter(AgentRun.duration_ms.is_not(None))
            .label("p95_latency_ms"),
        ).where(AgentRun.created_at >= start_dt, AgentRun.created_at <= end_dt)
        run_row = (await self._db.execute(run_stmt)).one()

        is_physical = LLMUsageEvent.status != "abandoned"
        is_known_cost = (
            is_physical
            & (LLMUsageEvent.cost_status == "known")
            & LLMUsageEvent.estimated_cost_usd.is_not(None)
        )
        llm_stmt = select(
            func.count().filter(is_physical).label("physical_attempts"),
            func.count()
            .filter(is_physical, LLMUsageEvent.counts_toward_totals.is_(True))
            .label("counted_attempts"),
            func.count()
            .filter(LLMUsageEvent.status == "abandoned")
            .label("secondary_abandoned_notifications"),
            func.sum(LLMUsageEvent.input_tokens)
            .filter(
                is_physical,
                LLMUsageEvent.counts_toward_totals.is_(True),
                LLMUsageEvent.input_tokens.is_not(None),
            )
            .label("known_input_tokens"),
            func.sum(LLMUsageEvent.output_tokens)
            .filter(
                is_physical,
                LLMUsageEvent.counts_toward_totals.is_(True),
                LLMUsageEvent.output_tokens.is_not(None),
            )
            .label("known_output_tokens"),
            func.sum(LLMUsageEvent.total_tokens)
            .filter(
                is_physical,
                LLMUsageEvent.counts_toward_totals.is_(True),
                LLMUsageEvent.total_tokens.is_not(None),
            )
            .label("known_total_tokens"),
            func.count()
            .filter(is_physical, LLMUsageEvent.total_tokens.is_(None))
            .label("unknown_token_events"),
            func.sum(LLMUsageEvent.estimated_cost_usd)
            .filter(is_known_cost)
            .label("known_cost_usd"),
            func.count().filter(is_known_cost).label("known_cost_events"),
            func.count().filter(is_physical, ~is_known_cost).label("unknown_cost_events"),
        ).where(LLMUsageEvent.created_at >= start_dt, LLMUsageEvent.created_at <= end_dt)
        llm_row = (await self._db.execute(llm_stmt)).one()

        eval_stmt = select(
            func.count().label("total_eval_runs"),
            func.count()
            .filter(
                EvaluationRun.status.in_(
                    [
                        PersistedEvalRunStatus.COMPLETED.value,
                        PersistedEvalRunStatus.THRESHOLD_FAILED.value,
                    ]
                )
            )
            .label("completed_eval_runs"),
            func.count()
            .filter(EvaluationRun.status == PersistedEvalRunStatus.FAILED.value)
            .label("failed_eval_runs"),
        )
        eval_row = (await self._db.execute(eval_stmt)).one()

        latest_eval_stmt = (
            select(EvaluationRun.case_pass_rate)
            .where(
                EvaluationRun.status.in_(
                    [
                        PersistedEvalRunStatus.COMPLETED.value,
                        PersistedEvalRunStatus.THRESHOLD_FAILED.value,
                    ]
                ),
                EvaluationRun.case_pass_rate.is_not(None),
            )
            .order_by(EvaluationRun.completed_at.desc(), EvaluationRun.created_at.desc())
            .limit(1)
        )
        latest_pass_rate = (await self._db.execute(latest_eval_stmt)).scalar_one_or_none()

        err_stmt = (
            select(AgentRun.safe_error_category, func.count().label("cnt"))
            .where(
                AgentRun.created_at >= start_dt,
                AgentRun.created_at <= end_dt,
                AgentRun.safe_error_category.is_not(None),
            )
            .group_by(AgentRun.safe_error_category)
            .order_by(func.count().desc())
            .limit(10)
        )
        err_rows = (await self._db.execute(err_stmt)).all()

        return {
            "total_runs": int(run_row.total_runs or 0),
            "succeeded_runs": int(run_row.succeeded or 0),
            "failed_runs": int(run_row.failed or 0),
            "timed_out_runs": int(run_row.timed_out or 0),
            "rejected_runs": int(run_row.rejected or 0),
            "awaiting_approval_runs": int(run_row.awaiting_approval or 0),
            "running_runs": int(run_row.running or 0),
            "avg_latency_ms": _float_or_none(run_row.avg_latency_ms),
            "p95_latency_ms": _float_or_none(run_row.p95_latency_ms),
            "total_counted_llm_attempts": int(llm_row.counted_attempts or 0),
            "physical_llm_attempts": int(llm_row.physical_attempts or 0),
            "secondary_abandoned_notifications": int(
                llm_row.secondary_abandoned_notifications or 0
            ),
            "known_input_tokens": _int_or_none(llm_row.known_input_tokens),
            "known_output_tokens": _int_or_none(llm_row.known_output_tokens),
            "known_total_tokens": _int_or_none(llm_row.known_total_tokens),
            "unknown_token_event_count": int(llm_row.unknown_token_events or 0),
            "known_cost_usd": _float_or_none(llm_row.known_cost_usd),
            "known_cost_event_count": int(llm_row.known_cost_events or 0),
            "unknown_cost_event_count": int(llm_row.unknown_cost_events or 0),
            "total_eval_runs": int(eval_row.total_eval_runs or 0),
            "completed_eval_runs": int(eval_row.completed_eval_runs or 0),
            "failed_eval_runs": int(eval_row.failed_eval_runs or 0),
            "latest_eval_pass_rate": _float_or_none(latest_pass_rate),
            "error_categories": [
                {"error_category": str(cat), "count": int(cnt)} for cat, cnt in err_rows
            ],
        }

    async def get_llm_usage_breakdown(
        self, *, start_dt: datetime, end_dt: datetime
    ) -> dict[str, Any]:
        """Aggregate per-(provider, model) usage without double-counting or null->zero coercion."""
        is_physical = LLMUsageEvent.status != "abandoned"
        is_known_cost = (
            is_physical
            & (LLMUsageEvent.cost_status == "known")
            & LLMUsageEvent.estimated_cost_usd.is_not(None)
        )
        stmt = (
            select(
                LLMUsageEvent.provider,
                LLMUsageEvent.model,
                func.count().filter(is_physical).label("physical_attempts"),
                func.count()
                .filter(is_physical, LLMUsageEvent.counts_toward_totals.is_(True))
                .label("counted_attempts"),
                func.count()
                .filter(LLMUsageEvent.status == "succeeded")
                .label("succeeded_attempts"),
                func.count()
                .filter(LLMUsageEvent.status.in_(["provider_error", "rate_limited"]))
                .label("failed_attempts"),
                func.count()
                .filter(is_physical, LLMUsageEvent.is_retry.is_(True))
                .label("retry_attempts"),
                func.count()
                .filter(is_physical, LLMUsageEvent.is_fallback.is_(True))
                .label("fallback_attempts"),
                func.count()
                .filter(LLMUsageEvent.status == "timeout")
                .label("timeout_attempts"),
                func.count()
                .filter(LLMUsageEvent.status == "rate_limited")
                .label("rate_limited_attempts"),
                func.count()
                .filter(LLMUsageEvent.status == "cancelled")
                .label("cancelled_attempts"),
                func.count()
                .filter(LLMUsageEvent.status == "abandoned")
                .label("secondary_abandoned_notifications"),
                func.count()
                .filter(LLMUsageEvent.status == "provider_error")
                .label("provider_error_attempts"),
                func.avg(LLMUsageEvent.latency_ms)
                .filter(is_physical)
                .label("avg_latency_ms"),
                func.percentile_cont(0.95)
                .within_group(LLMUsageEvent.latency_ms)
                .filter(is_physical)
                .label("p95_latency_ms"),
                func.sum(LLMUsageEvent.input_tokens)
                .filter(
                    is_physical,
                    LLMUsageEvent.counts_toward_totals.is_(True),
                    LLMUsageEvent.input_tokens.is_not(None),
                )
                .label("known_input_tokens"),
                func.sum(LLMUsageEvent.output_tokens)
                .filter(
                    is_physical,
                    LLMUsageEvent.counts_toward_totals.is_(True),
                    LLMUsageEvent.output_tokens.is_not(None),
                )
                .label("known_output_tokens"),
                func.sum(LLMUsageEvent.total_tokens)
                .filter(
                    is_physical,
                    LLMUsageEvent.counts_toward_totals.is_(True),
                    LLMUsageEvent.total_tokens.is_not(None),
                )
                .label("known_total_tokens"),
                func.count()
                .filter(is_physical, LLMUsageEvent.total_tokens.is_(None))
                .label("known_usage_missing_ignored"),
                func.count()
                .filter(is_physical, LLMUsageEvent.total_tokens.is_not(None))
                .label("known_usage_attempts"),
                func.count()
                .filter(is_physical, LLMUsageEvent.total_tokens.is_(None))
                .label("unknown_token_attempts"),
                func.sum(LLMUsageEvent.estimated_cost_usd)
                .filter(is_known_cost)
                .label("known_cost_usd"),
                func.count().filter(is_known_cost).label("known_cost_attempts"),
                func.count().filter(is_physical, ~is_known_cost).label("unknown_cost_attempts"),
            )
            .where(LLMUsageEvent.created_at >= start_dt, LLMUsageEvent.created_at <= end_dt)
            .group_by(LLMUsageEvent.provider, LLMUsageEvent.model)
            .order_by(func.count().filter(is_physical).desc())
        )
        rows = (await self._db.execute(stmt)).all()
        items = []
        for r in rows:
            phys = int(r.physical_attempts or 0)
            k_cost_att = int(r.known_cost_attempts or 0)
            sec_abandoned = int(r.secondary_abandoned_notifications or 0)
            items.append(
                {
                    "provider": str(r.provider),
                    "model": str(r.model),
                    "physical_attempts": phys,
                    "total_attempts": phys,
                    "counted_attempts": int(r.counted_attempts or 0),
                    "succeeded_attempts": int(r.succeeded_attempts or 0),
                    "failed_attempts": int(r.failed_attempts or 0),
                    "retry_attempts": int(r.retry_attempts or 0),
                    "fallback_attempts": int(r.fallback_attempts or 0),
                    "timeout_attempts": int(r.timeout_attempts or 0),
                    "rate_limited_attempts": int(r.rate_limited_attempts or 0),
                    "cancelled_attempts": int(r.cancelled_attempts or 0),
                    "secondary_abandoned_notifications": sec_abandoned,
                    "abandoned_attempts": sec_abandoned,
                    "provider_error_attempts": int(r.provider_error_attempts or 0),
                    "avg_latency_ms": _float_or_none(r.avg_latency_ms),
                    "p95_latency_ms": _float_or_none(r.p95_latency_ms),
                    "known_input_tokens": _int_or_none(r.known_input_tokens),
                    "known_output_tokens": _int_or_none(r.known_output_tokens),
                    "known_total_tokens": _int_or_none(r.known_total_tokens),
                    "known_usage_attempts": int(r.known_usage_attempts or 0),
                    "unknown_token_attempts": int(r.unknown_token_attempts or 0),
                    "known_cost_usd": _float_or_none(r.known_cost_usd),
                    "known_cost_attempts": k_cost_att,
                    "unknown_cost_attempts": int(r.unknown_cost_attempts or 0),
                    "known_cost_coverage_rate": (
                        round(k_cost_att / phys, 6) if phys > 0 else None
                    ),
                }
            )
        return {"by_provider_model": items}

    async def get_live_knowledge_retrieval_stats(
        self, *, start_dt: datetime, end_dt: datetime
    ) -> dict[str, Any]:
        """Aggregate live RAG workflow execution statistics from agent_runs."""
        stmt = select(
            func.count().label("total_knowledge_runs"),
            func.avg(AgentRun.retrieval_duration_ms)
            .filter(AgentRun.retrieval_duration_ms.is_not(None))
            .label("avg_retrieval_duration_ms"),
            func.avg(AgentRun.retrieved_candidate_count)
            .filter(AgentRun.retrieved_candidate_count.is_not(None))
            .label("avg_retrieved_candidates"),
            func.avg(AgentRun.selected_evidence_count)
            .filter(AgentRun.selected_evidence_count.is_not(None))
            .label("avg_selected_evidence"),
            func.avg(AgentRun.citation_count)
            .filter(AgentRun.citation_count.is_not(None))
            .label("avg_citations"),
        ).where(
            AgentRun.created_at >= start_dt,
            AgentRun.created_at <= end_dt,
            AgentRun.detected_intent == "knowledge",
        )
        row = (await self._db.execute(stmt)).one()

        status_stmt = (
            select(AgentRun.answer_status, func.count().label("cnt"))
            .where(
                AgentRun.created_at >= start_dt,
                AgentRun.created_at <= end_dt,
                AgentRun.detected_intent == "knowledge",
                AgentRun.answer_status.is_not(None),
            )
            .group_by(AgentRun.answer_status)
        )
        status_rows = (await self._db.execute(status_stmt)).all()
        return {
            "total_knowledge_runs": int(row.total_knowledge_runs or 0),
            "avg_retrieval_duration_ms": _float_or_none(row.avg_retrieval_duration_ms),
            "avg_retrieved_candidates": _float_or_none(row.avg_retrieved_candidates),
            "avg_selected_evidence": _float_or_none(row.avg_selected_evidence),
            "avg_citations": _float_or_none(row.avg_citations),
            "answer_status_counts": {str(st): int(cnt) for st, cnt in status_rows},
        }

    async def get_agent_performance_stats(
        self, *, start_dt: datetime, end_dt: datetime
    ) -> dict[str, Any]:
        """Aggregate intent performance, tool metrics, approvals, and research outcomes."""
        intent_label = func.coalesce(AgentRun.detected_intent, "unclassified")
        intent_stmt = (
            select(
                intent_label.label("detected_intent"),
                func.count().label("total_runs"),
                func.count()
                .filter(AgentRun.execution_status == AgentRunStatus.COMPLETED.value)
                .label("succeeded"),
                func.count()
                .filter(
                    AgentRun.execution_status.in_(
                        [
                            AgentRunStatus.FAILED.value,
                            AgentRunStatus.TIMED_OUT.value,
                            AgentRunStatus.REJECTED.value,
                        ]
                    )
                )
                .label("failed"),
                func.count()
                .filter(AgentRun.execution_status == AgentRunStatus.TIMED_OUT.value)
                .label("timed_out"),
                func.avg(AgentRun.duration_ms)
                .filter(AgentRun.duration_ms.is_not(None))
                .label("avg_duration_ms"),
            )
            .where(AgentRun.created_at >= start_dt, AgentRun.created_at <= end_dt)
            .group_by(intent_label)
            .order_by(func.count().desc())
        )
        intent_rows = (await self._db.execute(intent_stmt)).all()

        tool_stmt = (
            select(
                ToolExecution.tool_name,
                func.count().label("total_calls"),
                func.sum(
                    case(
                        (ToolExecution.execution_status.in_(["completed", "succeeded"]), 1),
                        else_=0,
                    )
                ).label("succeeded_calls"),
                func.sum(
                    case(
                        (ToolExecution.execution_status.notin_(["completed", "succeeded"]), 1),
                        else_=0,
                    )
                ).label("failed_calls"),
                func.avg(ToolExecution.duration_ms).label("avg_duration_ms"),
            )
            .join(AgentRun, ToolExecution.agent_run_id == AgentRun.id)
            .where(AgentRun.created_at >= start_dt, AgentRun.created_at <= end_dt)
            .group_by(ToolExecution.tool_name)
            .order_by(func.count().desc())
        )
        tool_rows = (await self._db.execute(tool_stmt)).all()

        tool_err_stmt = (
            select(
                ToolExecution.tool_name,
                ToolExecution.safe_error_category,
                func.count().label("cnt"),
            )
            .join(AgentRun, ToolExecution.agent_run_id == AgentRun.id)
            .where(
                AgentRun.created_at >= start_dt,
                AgentRun.created_at <= end_dt,
                ToolExecution.safe_error_category.is_not(None),
            )
            .group_by(ToolExecution.tool_name, ToolExecution.safe_error_category)
        )
        tool_err_rows = (await self._db.execute(tool_err_stmt)).all()
        tool_err_map: dict[str, list[dict[str, Any]]] = {}
        for tname, err_cat, cnt in tool_err_rows:
            tool_err_map.setdefault(str(tname), []).append(
                {"error_category": str(err_cat), "count": int(cnt)}
            )

        approval_stmt = (
            select(ApprovalRequest.status, func.count().label("cnt"))
            .where(ApprovalRequest.created_at >= start_dt, ApprovalRequest.created_at <= end_dt)
            .group_by(ApprovalRequest.status)
        )
        approval_rows = (await self._db.execute(approval_stmt)).all()

        wait_stmt = select(func.avg(AgentRun.approval_wait_ms)).where(
            AgentRun.created_at >= start_dt,
            AgentRun.created_at <= end_dt,
            AgentRun.approval_wait_ms.is_not(None),
        )
        avg_wait_ms = (await self._db.execute(wait_stmt)).scalar_one_or_none()

        research_stmt = (
            select(AgentRun.research_status, func.count().label("cnt"))
            .where(
                AgentRun.created_at >= start_dt,
                AgentRun.created_at <= end_dt,
                AgentRun.research_status.is_not(None),
            )
            .group_by(AgentRun.research_status)
        )
        research_rows = (await self._db.execute(research_stmt)).all()

        return {
            "intent_rows": intent_rows,
            "tool_rows": tool_rows,
            "tool_err_map": tool_err_map,
            "approval_status_counts": {str(st): int(cnt) for st, cnt in approval_rows},
            "avg_approval_wait_ms": _float_or_none(avg_wait_ms),
            "research_status_counts": {str(st): int(cnt) for st, cnt in research_rows},
        }

    async def list_telemetry_events(
        self,
        *,
        start_dt: datetime,
        end_dt: datetime,
        trace_id: str | None = None,
        request_id: str | None = None,
        agent_run_id: uuid.UUID | None = None,
        invocation_id: str | None = None,
        provider: str | None = None,
        model: str | None = None,
        status_filter: str | None = None,
        limit: int = 25,
        offset: int = 0,
    ) -> tuple[list[LLMUsageEvent], int]:
        """List persisted per-attempt LLMUsageEvent rows with indexed filters and pagination."""
        conditions: list[Any] = [
            LLMUsageEvent.created_at >= start_dt,
            LLMUsageEvent.created_at <= end_dt,
        ]
        if trace_id is not None:
            conditions.append(LLMUsageEvent.trace_id == trace_id)
        if request_id is not None:
            conditions.append(LLMUsageEvent.request_id == request_id)
        if agent_run_id is not None:
            conditions.append(LLMUsageEvent.agent_run_id == agent_run_id)
        if invocation_id is not None:
            conditions.append(LLMUsageEvent.invocation_id == invocation_id)
        if provider is not None:
            conditions.append(LLMUsageEvent.provider == provider)
        if model is not None:
            conditions.append(LLMUsageEvent.model == model)
        if status_filter is not None:
            conditions.append(LLMUsageEvent.status == status_filter)

        count_stmt = select(func.count()).select_from(LLMUsageEvent).where(*conditions)
        total = int((await self._db.execute(count_stmt)).scalar_one() or 0)

        items_stmt = (
            select(LLMUsageEvent)
            .where(*conditions)
            .order_by(
                LLMUsageEvent.created_at.desc(),
                LLMUsageEvent.attempt_number.desc(),
                LLMUsageEvent.id.desc(),
            )
            .limit(limit)
            .offset(offset)
        )
        items = list((await self._db.execute(items_stmt)).scalars().all())
        return items, total
