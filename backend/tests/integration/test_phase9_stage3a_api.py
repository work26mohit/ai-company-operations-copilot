"""Integration tests for Phase 9 Stage 3A PostgreSQL persistence, APIs, and analytics."""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from app.core.exceptions import ConflictError
from app.core.security import hash_password
from app.evaluation.datasets import load_dataset
from app.models.agent_run import AgentRun, AgentRunStatus
from app.models.approval import ApprovalRequest, ApprovalStatus
from app.models.evaluation import (
    EvaluationDataset,
    EvaluationResult,
    EvaluationRun,
    LLMUsageEvent,
    PersistedEvalRunStatus,
)
from app.models.tool_execution import ToolExecution
from app.models.user import User, UserRole
from app.observability.postgres_sink import PostgresTelemetrySink
from app.observability.schemas import (
    LLMInvocationStatus,
    LLMUsageEventRecord,
    TelemetryUsageSource,
)
from app.repositories.evaluation_repository import EvaluationRepository
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from tests.conftest import get_test_settings


async def _login_admin(
    client: AsyncClient,
    db_engine: AsyncEngine,
    *,
    email: str = "stage3a-admin@example.com",
) -> tuple[User, str]:
    factory = async_sessionmaker(bind=db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        user = User(
            id=uuid.uuid4(),
            email=email,
            full_name="Stage3A Admin",
            hashed_password=hash_password("Password123"),
            role=UserRole.ADMIN,
            is_active=True,
        )
        session.add(user)
        await session.commit()
    resp = await client.post("/api/v1/auth/login", json={"email": email, "password": "Password123"})
    assert resp.status_code == 200
    return user, str(resp.json()["access_token"])


@pytest.mark.asyncio
async def test_postgres_sink_idempotency_and_fk_constraints(
    db_engine: AsyncEngine,
    db_session: AsyncSession,
) -> None:
    _ = db_session
    settings = get_test_settings()
    factory = async_sessionmaker(bind=db_engine, class_=AsyncSession, expire_on_commit=False)

    run_id = uuid.uuid4()
    user_id = uuid.uuid4()
    async with factory() as session:
        user = User(
            id=user_id,
            email="telemetry-owner@example.com",
            full_name="Telemetry Owner",
            hashed_password=hash_password("Password123"),
            role=UserRole.ADMIN,
            is_active=True,
        )
        session.add(user)
        run = AgentRun(
            id=run_id,
            owner_user_id=user_id,
            request_id="req-tele-1",
            trace_id="trace-tele-1",
            workflow_name="copilot_foundation",
            detected_intent="knowledge",
            execution_status=AgentRunStatus.COMPLETED.value,
            requested_model="gemini/gemini-2.5-flash",
            actual_provider="groq",
            actual_model="groq/llama-3.3-70b-versatile",
            fallback_used=True,
            duration_ms=850,
            estimated_cost_usd=Decimal("0.00042000"),
        )
        session.add(run)
        await session.commit()

        # Verify FK constraint enforcement on evaluation_runs -> evaluation_datasets
        bad_run = EvaluationRun(
            id=uuid.uuid4(),
            run_identifier="bad-fk-run",
            dataset_id=uuid.uuid4(),
            dataset_version="1.0.0",
        )
        with pytest.raises(IntegrityError):
            async with session.begin_nested():
                session.add(bad_run)
                await session.flush()

        # Verify FK constraint enforcement on evaluation_results -> evaluation_runs
        bad_result = EvaluationResult(
            id=uuid.uuid4(),
            evaluation_run_id=uuid.uuid4(),
            evaluation_case_id=uuid.uuid4(),
            case_identifier="nonexistent-case",
            category="knowledge",
            subcategory="direct",
            metric_name="recall@5",
            metric_tier="deterministic",
            metric_status="evaluated",
        )
        with pytest.raises(IntegrityError):
            async with session.begin_nested():
                session.add(bad_result)
                await session.flush()

    sink = PostgresTelemetrySink(
        session_factory=factory,
        settings=settings,
        auto_schedule_flush=False,
    )
    now = datetime.now(UTC).isoformat()
    fixed_evt = LLMUsageEventRecord(
        event_id="evt-idempotent-1",
        invocation_id="inv-1",
        trace_id="trace-tele-1",
        agent_run_id=str(run_id),
        user_id=str(user_id),
        call_kind="chat",
        operation_name="knowledge.answer",
        primary_provider="gemini",
        provider="gemini",
        model="gemini/gemini-2.5-flash",
        attempt_number=1,
        is_retry=False,
        is_fallback=False,
        status=LLMInvocationStatus.TIMEOUT,
        started_at=now,
        ended_at=now,
        latency_ms=5000,
        input_tokens=None,
        output_tokens=None,
        total_tokens=None,
        usage_source=TelemetryUsageSource.UNAVAILABLE,
        estimated_cost_usd=None,
        error_category="timeout",
        abandoned_executor_thread=True,
        counts_toward_totals=False,
    )
    # Emit same event_id twice to verify ON CONFLICT (idempotency_key) DO NOTHING.
    sink.emit_llm_usage(fixed_evt)
    sink.emit_llm_usage(fixed_evt)
    sink.emit_llm_usage(
        LLMUsageEventRecord(
            event_id="evt-idempotent-2",
            invocation_id="inv-1",
            trace_id="trace-tele-1",
            agent_run_id=str(run_id),
            user_id=str(user_id),
            call_kind="chat",
            operation_name="knowledge.answer",
            primary_provider="gemini",
            provider="groq",
            model="groq/llama-3.3-70b-versatile",
            attempt_number=2,
            is_retry=True,
            is_fallback=True,
            status=LLMInvocationStatus.SUCCEEDED,
            started_at=now,
            ended_at=now,
            latency_ms=320,
            input_tokens=200,
            output_tokens=100,
            total_tokens=300,
            usage_source=TelemetryUsageSource.PROVIDER_REPORTED,
            estimated_cost_usd=0.00042,
            counts_toward_totals=True,
        )
    )
    inserted = await sink.flush(drain_all=True)
    assert inserted == 2

    async with factory() as session:
        rows = list(
            (
                await session.execute(
                    select(LLMUsageEvent)
                    .where(LLMUsageEvent.agent_run_id == run_id)
                    .order_by(LLMUsageEvent.attempt_number.asc())
                )
            )
            .scalars()
            .all()
        )
        assert len(rows) == 2
        assert rows[0].status == "timeout"
        assert rows[0].estimated_cost_usd is None
        assert rows[0].cost_status == "unknown"
        assert rows[0].abandoned_executor_thread is True
        assert rows[1].is_fallback is True
        assert rows[1].cost_status == "known"
        assert rows[1].estimated_cost_usd == Decimal("0.00042000")


@pytest.mark.asyncio
async def test_evaluation_lifecycle_idempotency_cancellation_and_comparison(
    client: AsyncClient,
    db_engine: AsyncEngine,
) -> None:
    _, token = await _login_admin(client, db_engine)
    headers = {"Authorization": f"Bearer {token}"}

    # GET /datasets must be strictly read-only and empty before explicit sync.
    pre_sync_resp = await client.get("/api/v1/evaluations/datasets", headers=headers)
    assert pre_sync_resp.status_code == 200
    assert pre_sync_resp.json()["total"] == 0

    sync_resp = await client.post("/api/v1/evaluations/datasets/sync", headers=headers)
    assert sync_resp.status_code == 200

    ds_resp = await client.get("/api/v1/evaluations/datasets", headers=headers)
    assert ds_resp.status_code == 200
    ds_body = ds_resp.json()
    assert ds_body["data_origin"] == "synthetic_fixture"
    names = {item["name"] for item in ds_body["items"]}
    assert {
        "copilot_knowledge_eval",
        "copilot_operations_and_hitl_eval",
        "copilot_research_eval",
        "copilot_security_eval",
    }.issubset(names)

    # Reject conflicting dataset content under existing (name, version).
    loaded_kb = load_dataset("knowledge")
    conflicting = loaded_kb.model_copy(update={"checksum_sha256": "f" * 64})
    factory_chk = async_sessionmaker(bind=db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory_chk() as session:
        with pytest.raises(ConflictError):
            await EvaluationRepository(session).sync_loaded_dataset(conflicting)

    # Start synchronous offline evaluation run with idempotency key
    idem_key = f"run-key-{uuid.uuid4().hex[:12]}"
    create_resp = await client.post(
        "/api/v1/evaluations/runs",
        headers=headers,
        json={
            "dataset_name": "knowledge",
            "k_values": [3, 5, 10],
            "idempotency_key": idem_key,
            "execute_async": False,
        },
    )
    assert create_resp.status_code == 201
    run_1 = create_resp.json()
    assert run_1["status"] == "completed"
    assert run_1["data_origin"] == "synthetic_fixture"
    assert run_1["eval_mode"] == "offline_deterministic"
    assert run_1["total_cases"] >= 8
    assert run_1["passed_cases"] == run_1["total_cases"]
    assert run_1["estimated_cost_usd"] is None

    # Duplicate request with identical parameters returns original run with 200 OK.
    dup_resp = await client.post(
        "/api/v1/evaluations/runs",
        headers=headers,
        json={
            "dataset_name": "knowledge",
            "k_values": [3, 5, 10],
            "idempotency_key": idem_key,
            "execute_async": False,
        },
    )
    assert dup_resp.status_code == 200
    assert dup_resp.json()["id"] == run_1["id"]

    # Reusing same idempotency_key with different parameters returns 409 Conflict.
    mismatch_resp = await client.post(
        "/api/v1/evaluations/runs",
        headers=headers,
        json={
            "dataset_name": "operations",
            "k_values": [3, 5, 10],
            "idempotency_key": idem_key,
            "execute_async": False,
        },
    )
    assert mismatch_resp.status_code == 409

    # Different admin using the exact same idempotency_key cannot receive Admin 1's run.
    _, token_b = await _login_admin(client, db_engine, email="stage3b-admin2@example.com")
    admin2_resp = await client.post(
        "/api/v1/evaluations/runs",
        headers={"Authorization": f"Bearer {token_b}"},
        json={
            "dataset_name": "knowledge",
            "k_values": [3, 5, 10],
            "idempotency_key": idem_key,
            "execute_async": False,
        },
    )
    assert admin2_resp.status_code == 201
    assert admin2_resp.json()["id"] != run_1["id"]

    # Results pagination & filtering
    res_resp = await client.get(
        f"/api/v1/evaluations/runs/{run_1['id']}/results",
        headers=headers,
        params={"limit": 10, "offset": 0, "metric_name": "recall@5"},
    )
    assert res_resp.status_code == 200
    res_body = res_resp.json()
    assert res_body["evaluation_run_id"] == run_1["id"]
    assert all(r["metric_name"] == "recall@5" for r in res_body["items"])

    # Cannot cancel an already completed run -> 409 Conflict
    cancel_completed = await client.post(
        f"/api/v1/evaluations/runs/{run_1['id']}/cancel", headers=headers
    )
    assert cancel_completed.status_code == 409

    # Create second run with baseline reference and compare
    create_2 = await client.post(
        "/api/v1/evaluations/runs",
        headers=headers,
        json={
            "dataset_name": "knowledge",
            "k_values": [3, 5, 10],
            "baseline_run_id": run_1["id"],
            "execute_async": False,
        },
    )
    assert create_2.status_code == 201
    run_2 = create_2.json()

    comp_resp = await client.get(
        f"/api/v1/evaluations/runs/{run_2['id']}/compare/{run_1['id']}",
        headers=headers,
    )
    assert comp_resp.status_code == 200
    comp_body = comp_resp.json()
    assert comp_body["data_origin"] == "synthetic_fixture"
    assert comp_body["regressions"] == []
    assert comp_body["pass_rate_delta"] == 0.0

    # Background async run + cancellation verification on a pending run seeded directly
    factory = async_sessionmaker(bind=db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        kb_ds = (
            await session.execute(
                select(EvaluationDataset).where(
                    EvaluationDataset.name == "copilot_operations_and_hitl_eval"
                )
            )
        ).scalar_one()
        pending_id = uuid.uuid4()
        session.add(
            EvaluationRun(
                id=pending_id,
                run_identifier=f"pending-{pending_id.hex[:8]}",
                dataset_id=kb_ds.id,
                status="pending",
                dataset_version=kb_ds.version,
                k_values=[3, 5],
            )
        )
        await session.commit()

    cancel_pending = await client.post(
        f"/api/v1/evaluations/runs/{pending_id}/cancel", headers=headers
    )
    assert cancel_pending.status_code == 200
    assert cancel_pending.json()["status"] == "cancelled"

    # Async background execution endpoint returns 202 and finishes cleanly
    async_resp = await client.post(
        "/api/v1/evaluations/runs",
        headers=headers,
        json={"dataset_name": "security", "execute_async": True},
    )
    assert async_resp.status_code == 202
    async_run_id = async_resp.json()["id"]
    for _ in range(30):
        poll = await client.get(f"/api/v1/evaluations/runs/{async_run_id}", headers=headers)
        assert poll.status_code == 200
        if poll.json()["status"] in {"completed", "threshold_failed", "failed"}:
            break
        await asyncio.sleep(0.05)
    assert poll.json()["status"] == "completed"


@pytest.mark.asyncio
async def test_admin_analytics_endpoints_and_null_vs_zero_accuracy(
    client: AsyncClient,
    db_engine: AsyncEngine,
) -> None:
    admin_user, token = await _login_admin(client, db_engine)
    headers = {"Authorization": f"Bearer {token}"}

    # Verify empty-window metrics return None rather than fabricated 0s
    empty_start = (datetime.now(UTC).date() - timedelta(days=20)).isoformat()
    empty_end = (datetime.now(UTC).date() - timedelta(days=15)).isoformat()
    empty_overview = await client.get(
        "/api/v1/evaluations/analytics/overview",
        headers=headers,
        params={"start_date": empty_start, "end_date": empty_end},
    )
    assert empty_overview.status_code == 200
    e_body = empty_overview.json()
    assert e_body["total_runs"] == 0
    assert e_body["workflow_success_rate"] is None
    assert e_body["avg_latency_ms"] is None
    assert e_body["p95_latency_ms"] is None
    assert e_body["known_total_tokens"] is None
    assert e_body["known_cost_usd"] is None

    # Sync datasets explicitly, then execute a knowledge evaluation so RAG metrics exist
    sync_resp = await client.post("/api/v1/evaluations/datasets/sync", headers=headers)
    assert sync_resp.status_code == 200
    eval_resp = await client.post(
        "/api/v1/evaluations/runs",
        headers=headers,
        json={"dataset_name": "knowledge", "execute_async": False},
    )
    assert eval_resp.status_code == 201

    # Seed realistic runtime runs, tool executions, approvals, and LLM events
    factory = async_sessionmaker(bind=db_engine, class_=AsyncSession, expire_on_commit=False)
    now = datetime.now(UTC)
    run_ok_id = uuid.uuid4()
    run_fail_id = uuid.uuid4()
    run_active_id = uuid.uuid4()
    async with factory() as session:
        session.add_all(
            [
                AgentRun(
                    id=run_ok_id,
                    owner_user_id=admin_user.id,
                    trace_id="trace-1",
                    workflow_name="copilot_foundation",
                    detected_intent="knowledge",
                    execution_status=AgentRunStatus.COMPLETED.value,
                    requested_model="gemini/gemini-2.5-flash",
                    actual_provider="gemini",
                    actual_model="gemini/gemini-2.5-flash",
                    fallback_used=False,
                    duration_ms=400,
                    retrieval_duration_ms=45,
                    retrieved_candidate_count=6,
                    selected_evidence_count=3,
                    citation_count=2,
                    answer_status="answered",
                    approval_wait_ms=1200,
                    estimated_cost_usd=Decimal("0.00100000"),
                ),
                AgentRun(
                    id=run_fail_id,
                    owner_user_id=admin_user.id,
                    trace_id="trace-2",
                    workflow_name="copilot_foundation",
                    detected_intent="operations",
                    execution_status=AgentRunStatus.TIMED_OUT.value,
                    requested_model="gemini/gemini-2.5-flash",
                    fallback_used=False,
                    duration_ms=1000,
                    safe_error_category="execution_timeout",
                ),
                AgentRun(
                    id=run_active_id,
                    owner_user_id=admin_user.id,
                    trace_id="trace-3",
                    workflow_name="copilot_foundation",
                    detected_intent="operations",
                    execution_status=AgentRunStatus.RUNNING.value,
                    requested_model="gemini/gemini-2.5-flash",
                    fallback_used=False,
                ),
            ]
        )
        await session.flush()

        session.add_all(
            [
                ToolExecution(
                    agent_run_id=run_ok_id,
                    tool_name="lookup_order",
                    execution_status="completed",
                    duration_ms=25,
                ),
                ToolExecution(
                    agent_run_id=run_fail_id,
                    tool_name="lookup_order",
                    execution_status="failed",
                    duration_ms=80,
                    safe_error_category="timeout",
                ),
                ApprovalRequest(
                    agent_run_id=run_ok_id,
                    owner_user_id=admin_user.id,
                    thread_id="thread-1",
                    action_type="request_refund",
                    action_payload={"order_id": "100"},
                    action_summary="Refund order 100",
                    risk_level="high",
                    status=ApprovalStatus.APPROVED.value,
                    expires_at=now + timedelta(hours=1),
                ),
            ]
        )
        await session.execute(
            pg_insert(LLMUsageEvent).values(
                [
                    {
                        "id": uuid.uuid4(),
                        "idempotency_key": "analytics-evt-1",
                        "invocation_id": "inv-a",
                        "agent_run_id": run_ok_id,
                        "call_kind": "chat",
                        "operation_name": "knowledge.answer",
                        "primary_provider": "gemini",
                        "provider": "gemini",
                        "model": "gemini/gemini-2.5-flash",
                        "attempt_number": 1,
                        "is_retry": False,
                        "is_fallback": False,
                        "status": "succeeded",
                        "counts_toward_totals": True,
                        "input_tokens": 100,
                        "output_tokens": 50,
                        "total_tokens": 150,
                        "usage_source": "provider_reported",
                        "estimated_cost_usd": Decimal("0.00100000"),
                        "cost_status": "known",
                        "latency_ms": 300,
                    },
                    {
                        "id": uuid.uuid4(),
                        "idempotency_key": "analytics-evt-2",
                        "invocation_id": "inv-b",
                        "agent_run_id": run_fail_id,
                        "call_kind": "chat",
                        "operation_name": "operations.plan",
                        "primary_provider": "gemini",
                        "provider": "groq",
                        "model": "groq/llama-3.3-70b-versatile",
                        "attempt_number": 2,
                        "is_retry": True,
                        "is_fallback": True,
                        "status": "timeout",
                        "counts_toward_totals": False,
                        "input_tokens": None,
                        "output_tokens": None,
                        "total_tokens": None,
                        "usage_source": "unavailable",
                        "estimated_cost_usd": None,
                        "cost_status": "unknown",
                        "latency_ms": 950,
                    },
                    {
                        "id": uuid.uuid4(),
                        "idempotency_key": "analytics-evt-2-abandoned",
                        "invocation_id": "inv-b",
                        "agent_run_id": run_fail_id,
                        "call_kind": "chat",
                        "operation_name": "operations.plan",
                        "primary_provider": "gemini",
                        "provider": "groq",
                        "model": "groq/llama-3.3-70b-versatile",
                        "attempt_number": 2,
                        "is_retry": True,
                        "is_fallback": True,
                        "status": "abandoned",
                        "abandoned_executor_thread": True,
                        "counts_toward_totals": False,
                        "input_tokens": None,
                        "output_tokens": None,
                        "total_tokens": None,
                        "usage_source": "unavailable",
                        "estimated_cost_usd": None,
                        "cost_status": "unknown",
                        "latency_ms": 1800,
                    },
                    {
                        "id": uuid.uuid4(),
                        "idempotency_key": "analytics-evt-3-failed-paid",
                        "invocation_id": "inv-c",
                        "agent_run_id": run_fail_id,
                        "call_kind": "chat",
                        "operation_name": "operations.plan",
                        "primary_provider": "gemini",
                        "provider": "gemini",
                        "model": "gemini/gemini-2.5-flash",
                        "attempt_number": 1,
                        "is_retry": False,
                        "is_fallback": False,
                        "status": "provider_error",
                        "counts_toward_totals": False,
                        "input_tokens": 80,
                        "output_tokens": 0,
                        "total_tokens": 80,
                        "usage_source": "provider_reported",
                        "estimated_cost_usd": Decimal("0.00050000"),
                        "cost_status": "known",
                        "latency_ms": 200,
                    },
                    {
                        "id": uuid.uuid4(),
                        "idempotency_key": "analytics-evt-4-cancelled",
                        "invocation_id": "inv-d",
                        "agent_run_id": run_fail_id,
                        "call_kind": "chat",
                        "operation_name": "operations.plan",
                        "primary_provider": "gemini",
                        "provider": "gemini",
                        "model": "gemini/gemini-2.5-flash",
                        "attempt_number": 1,
                        "is_retry": False,
                        "is_fallback": False,
                        "status": "cancelled",
                        "counts_toward_totals": False,
                        "input_tokens": None,
                        "output_tokens": None,
                        "total_tokens": None,
                        "usage_source": "unavailable",
                        "estimated_cost_usd": None,
                        "cost_status": "unknown",
                        "latency_ms": 50,
                    },
                ]
            )
        )
        await session.commit()

    ov = (await client.get("/api/v1/evaluations/analytics/overview", headers=headers)).json()
    assert ov["total_runs"] == 3
    assert ov["succeeded_runs"] == 1
    assert ov["timed_out_runs"] == 1
    assert ov["running_runs"] == 1
    assert ov["success_rate_denominator"] == 2
    assert ov["workflow_success_rate"] == pytest.approx(0.5)
    assert ov["avg_latency_ms"] == pytest.approx(700.0)
    assert ov["p95_latency_ms"] is not None
    assert ov["physical_llm_attempts"] == 4
    assert ov["secondary_abandoned_notifications"] == 1
    assert ov["known_total_tokens"] == 150
    assert ov["unknown_token_event_count"] == 2
    assert ov["known_cost_usd"] == pytest.approx(0.0015)
    assert ov["known_cost_event_count"] == 2
    assert ov["unknown_cost_event_count"] == 2
    assert ov["known_cost_coverage_rate"] == pytest.approx(0.5)

    llm = (await client.get("/api/v1/evaluations/analytics/llm-usage", headers=headers)).json()
    assert llm["physical_attempts"] == 4
    assert llm["total_attempts"] == 4
    assert llm["succeeded_count"] == 1
    assert llm["failed_count"] == 1
    assert llm["retry_count"] == 1
    assert llm["fallback_count"] == 1
    assert llm["timeout_count"] == 1
    assert llm["cancelled_count"] == 1
    assert llm["secondary_abandoned_notifications"] == 1
    assert llm["known_cost_usd"] == pytest.approx(0.0015)
    assert llm["known_cost_attempts"] == 2
    assert llm["unknown_cost_attempts"] == 2
    assert llm["known_cost_coverage_rate"] == pytest.approx(0.5)
    assert llm["known_usage_attempts"] == 2
    assert llm["unknown_token_attempts"] == 2
    assert llm["known_usage_coverage_rate"] == pytest.approx(0.5)

    rag = (await client.get("/api/v1/evaluations/analytics/rag-quality", headers=headers)).json()
    assert rag["synthetic_evaluation"]["data_origin"] == "synthetic_fixture"
    assert rag["synthetic_evaluation"]["dataset_name"] == "copilot_knowledge_eval"
    assert rag["live_runtime_retrieval"]["data_origin"] == "live_production_telemetry"
    assert rag["live_runtime_retrieval"]["total_knowledge_runs"] == 1

    perf = (
        await client.get("/api/v1/evaluations/analytics/agent-performance", headers=headers)
    ).json()
    assert perf["approval_status_counts"]["approved"] == 1
    assert perf["avg_approval_wait_ms"] == pytest.approx(1200.0)
    assert len(perf["tool_metrics"]) == 1
    tool_m = perf["tool_metrics"][0]
    assert tool_m["tool_name"] == "lookup_order"
    assert tool_m["succeeded_calls"] == 1
    assert tool_m["failed_calls"] == 1
    assert tool_m["success_rate"] == pytest.approx(0.5)


@pytest.mark.asyncio
async def test_evaluation_restart_recovery_and_lease_race_protection(
    client: AsyncClient,
    db_engine: AsyncEngine,
) -> None:
    _, token = await _login_admin(client, db_engine, email="reconcile-admin@example.com")
    headers = {"Authorization": f"Bearer {token}"}
    sync_r = await client.post("/api/v1/evaluations/datasets/sync", headers=headers)
    assert sync_r.status_code == 200

    factory = async_sessionmaker(bind=db_engine, class_=AsyncSession, expire_on_commit=False)
    now = datetime.now(UTC)
    expired_id = uuid.uuid4()
    active_other_id = uuid.uuid4()
    completed_id = uuid.uuid4()
    race_id = uuid.uuid4()

    async with factory() as session:
        ds = (
            await session.execute(
                select(EvaluationDataset).where(EvaluationDataset.name == "copilot_knowledge_eval")
            )
        ).scalar_one()
        session.add_all(
            [
                EvaluationRun(
                    id=expired_id,
                    run_identifier="expired-worker-run",
                    dataset_id=ds.id,
                    dataset_version=ds.version,
                    status="running",
                    worker_owner="dead-host:999:abcd1234",
                    lease_expires_at=now - timedelta(seconds=60),
                    started_at=now - timedelta(seconds=90),
                ),
                EvaluationRun(
                    id=active_other_id,
                    run_identifier="active-other-worker-run",
                    dataset_id=ds.id,
                    dataset_version=ds.version,
                    status="running",
                    worker_owner="live-host:888:efgh5678",
                    lease_expires_at=now + timedelta(seconds=120),
                    started_at=now - timedelta(seconds=5),
                ),
                EvaluationRun(
                    id=completed_id,
                    run_identifier="already-completed-run",
                    dataset_id=ds.id,
                    dataset_version=ds.version,
                    status="completed",
                    total_cases=8,
                    passed_cases=8,
                    failed_cases=0,
                    case_pass_rate=1.0,
                    completed_at=now - timedelta(seconds=10),
                ),
                EvaluationRun(
                    id=race_id,
                    run_identifier="cancel-race-run",
                    dataset_id=ds.id,
                    dataset_version=ds.version,
                    status="running",
                    worker_owner="local-worker",
                    lease_expires_at=now + timedelta(seconds=60),
                ),
            ]
        )
        await session.commit()

    rec_resp = await client.post("/api/v1/evaluations/runs/reconcile", headers=headers)
    assert rec_resp.status_code == 200
    rec_body = rec_resp.json()
    assert str(expired_id) in rec_body["reconciled_run_ids"]
    assert str(active_other_id) not in rec_body["reconciled_run_ids"]
    assert str(completed_id) not in rec_body["reconciled_run_ids"]

    async with factory() as session:
        repo = EvaluationRepository(session)
        exp_row = await repo.get_run_by_id(run_id=expired_id)
        act_row = await repo.get_run_by_id(run_id=active_other_id)
        comp_row = await repo.get_run_by_id(run_id=completed_id)
        assert exp_row is not None and exp_row.status == "failed"
        assert act_row is not None and act_row.status == "running"
        assert comp_row is not None and comp_row.status == "completed"

        # Cancellation wins atomically and blocks late complete_run_with_results write.
        cancelled, _ = await repo.cancel_run_atomically(run_id=race_id)
        assert cancelled is True
        await session.commit()
        late = await repo.complete_run_with_results(
            run_id=race_id,
            status=PersistedEvalRunStatus.COMPLETED,
            code_revision=None,
            summary_metrics=[],
            total_cases=1,
            passed_cases=1,
            failed_cases=0,
            case_pass_rate=1.0,
            total_tokens=None,
            estimated_cost_usd=None,
            threshold_failures=[],
            trace_id=None,
            langfuse_exported=False,
            result_rows=[],
            worker_owner="local-worker",
        )
        assert late is None
        final_race = await repo.get_run_by_id(run_id=race_id)
        assert final_race is not None and final_race.status == "cancelled"
