"""Unit tests for Phase 9 Stage 3A durable telemetry sink, schemas, and analytics logic."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from app.observability.postgres_sink import PostgresTelemetrySink
from app.observability.schemas import (
    LLMInvocationStatus,
    LLMUsageEventRecord,
    TelemetryUsageSource,
)
from app.observability.tracer import ObservabilityTracer
from app.schemas.evaluation import AnalyticsWindow, EvaluationRunCreateRequest
from app.services.agent_service import AgentExecutionService
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError
from tests.conftest import get_test_settings


def _sample_llm_event(
    *,
    event_id: str | None = None,
    agent_run_id: str | None = None,
    status: LLMInvocationStatus = LLMInvocationStatus.SUCCEEDED,
    cost: float | None = 0.00125,
    counts_toward_totals: bool = True,
    error_category: str | None = None,
) -> LLMUsageEventRecord:
    now = datetime.now(UTC).isoformat()
    return LLMUsageEventRecord(
        event_id=event_id or f"evt-{uuid.uuid4().hex}",
        invocation_id=f"inv-{uuid.uuid4().hex[:8]}",
        trace_id="trace-stage3a-unit",
        span_id="span-1",
        agent_run_id=agent_run_id,
        call_kind="chat",
        operation_name="test.chat",
        primary_provider="gemini",
        provider="gemini",
        model="gemini/gemini-2.5-flash",
        attempt_number=1,
        status=status,
        started_at=now,
        ended_at=now,
        latency_ms=42,
        input_tokens=100 if cost is not None else None,
        output_tokens=50 if cost is not None else None,
        total_tokens=150 if cost is not None else None,
        usage_source=(
            TelemetryUsageSource.PROVIDER_REPORTED
            if cost is not None
            else TelemetryUsageSource.UNAVAILABLE
        ),
        estimated_cost_usd=cost,
        error_category=error_category,
        counts_toward_totals=counts_toward_totals,
    )


def test_postgres_sink_preserves_unknown_cost_and_bounds_queue() -> None:
    settings = get_test_settings().model_copy(update={"telemetry_max_queue_size": 50})
    dummy_factory = MagicMock()
    sink = PostgresTelemetrySink(
        session_factory=dummy_factory,
        settings=settings,
        auto_schedule_flush=False,
    )

    unknown_evt = _sample_llm_event(
        status=LLMInvocationStatus.TIMEOUT,
        cost=None,
        error_category="timeout_Authorization: Bearer secret-jwt-12345",
    )
    row = sink._to_row(unknown_evt)
    assert row["estimated_cost_usd"] is None
    assert row["cost_status"] == "unknown"
    assert row["input_tokens"] is None
    assert row["total_tokens"] is None
    assert "secret-jwt-12345" not in str(row["error_category"])

    for idx in range(60):
        sink.emit_llm_usage(_sample_llm_event(event_id=f"evt-{idx}"))

    stats = sink.stats()
    assert stats["queued_events"] == 50
    assert stats["dropped_queue_full"] == 10
    assert stats["enqueued_count"] == 60


@pytest.mark.asyncio
async def test_postgres_sink_degrades_gracefully_on_db_outage() -> None:
    settings = get_test_settings()
    failing_session = AsyncMock()
    failing_session.execute.side_effect = SQLAlchemyError("db unavailable")

    class _Ctx:
        async def __aenter__(self) -> AsyncMock:
            return failing_session

        async def __aexit__(self, *args: Any) -> None:
            return None

    sink = PostgresTelemetrySink(
        session_factory=lambda: _Ctx(),  # type: ignore[arg-type]
        settings=settings,
        auto_schedule_flush=False,
    )
    sink._schema_checked = True
    sink._schema_ready = True
    sink.emit_llm_usage(_sample_llm_event(event_id="evt-retry-backoff"))

    inserted = await sink.flush(drain_all=True, ignore_circuit=True)
    assert inserted == 0
    stats = sink.stats()
    assert stats["failed_batches"] == 1
    assert stats["consecutive_failures"] == 1
    assert stats["queued_events"] == 1


@pytest.mark.asyncio
async def test_postgres_sink_schema_readiness_disables_when_0009_missing() -> None:
    settings = get_test_settings()
    scalar_res = MagicMock()
    scalar_res.scalar_one_or_none.return_value = None
    missing_session = AsyncMock()
    missing_session.execute.return_value = scalar_res

    class _Ctx:
        async def __aenter__(self) -> AsyncMock:
            return missing_session

        async def __aexit__(self, *args: Any) -> None:
            return None

    sink = PostgresTelemetrySink(
        session_factory=lambda: _Ctx(),  # type: ignore[arg-type]
        settings=settings,
        auto_schedule_flush=False,
    )
    sink.emit_llm_usage(_sample_llm_event(event_id="evt-pre-0009"))
    assert await sink.flush(drain_all=True) == 0
    stats = sink.stats()
    assert stats["schema_checked"] is True
    assert stats["schema_ready"] is False
    assert stats["queued_events"] == 0
    assert missing_session.execute.await_count == 1

    # Subsequent events do not trigger repeated DB queries against 0008.
    sink.emit_llm_usage(_sample_llm_event(event_id="evt-pre-0009-2"))
    assert await sink.flush(drain_all=True) == 0
    assert missing_session.execute.await_count == 1


def test_analytics_window_and_run_request_validation() -> None:
    today = date(2026, 5, 10)
    ok = AnalyticsWindow(start_date=today - timedelta(days=90), end_date=today)
    assert ok.start_date < ok.end_date

    with pytest.raises(ValidationError):
        AnalyticsWindow(start_date=today, end_date=today - timedelta(days=1))

    with pytest.raises(ValidationError):
        AnalyticsWindow(start_date=today - timedelta(days=91), end_date=today)

    with pytest.raises(ValidationError):
        EvaluationRunCreateRequest(dataset_name="knowledge", k_values=[0])

    with pytest.raises(ValidationError):
        EvaluationRunCreateRequest.model_validate(
            {"dataset_name": "knowledge", "unexpected_field": True}
        )


def test_agent_service_cost_aggregation_avoids_double_counting_and_null_coercion() -> None:
    settings = get_test_settings()
    tracer = ObservabilityTracer(settings, emit_structured_logs=False)
    run_id = str(uuid.uuid4())

    tracer.record_llm_usage(
        _sample_llm_event(
            agent_run_id=run_id,
            status=LLMInvocationStatus.PROVIDER_ERROR,
            cost=0.002,
            counts_toward_totals=False,
        )
    )
    tracer.record_llm_usage(
        _sample_llm_event(
            agent_run_id=run_id,
            status=LLMInvocationStatus.SUCCEEDED,
            cost=0.0015,
            counts_toward_totals=True,
        )
    )

    dummy_service = object.__new__(AgentExecutionService)
    dummy_service._tracer = tracer
    computed = dummy_service._compute_run_cost_usd(run_id_str=run_id)
    assert computed == Decimal("0.0015")

    # Run with only unknown-cost attempts must yield None, never 0.
    unknown_run_id = str(uuid.uuid4())
    tracer.record_llm_usage(
        _sample_llm_event(
            agent_run_id=unknown_run_id,
            status=LLMInvocationStatus.TIMEOUT,
            cost=None,
            counts_toward_totals=True,
        )
    )
    assert dummy_service._compute_run_cost_usd(run_id_str=unknown_run_id) is None
