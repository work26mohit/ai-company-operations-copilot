"""Security and RBAC verification for Phase 9 Stage 3A endpoints and telemetry redaction."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from app.core.security import hash_password
from app.models.evaluation import LLMUsageEvent
from app.models.user import User, UserRole
from app.observability.postgres_sink import PostgresTelemetrySink
from app.observability.schemas import (
    LLMInvocationStatus,
    LLMUsageEventRecord,
    TelemetryUsageSource,
)
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from tests.conftest import get_test_settings


async def _create_and_login_employee(
    client: AsyncClient,
    db_engine: AsyncEngine,
) -> str:
    factory = async_sessionmaker(bind=db_engine, class_=AsyncSession, expire_on_commit=False)
    email = f"emp-{uuid.uuid4().hex[:8]}@example.com"
    async with factory() as session:
        session.add(
            User(
                id=uuid.uuid4(),
                email=email,
                full_name="Regular Employee",
                hashed_password=hash_password("Password123"),
                role=UserRole.EMPLOYEE,
                is_active=True,
            )
        )
        await session.commit()
    login = await client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": "Password123"},
    )
    assert login.status_code == 200
    return str(login.json()["access_token"])


@pytest.mark.asyncio
async def test_all_stage3a_endpoints_enforce_admin_rbac(
    client: AsyncClient,
    db_engine: AsyncEngine,
) -> None:
    sample_id = uuid.uuid4()
    baseline_id = uuid.uuid4()
    endpoints: list[tuple[str, str, dict[str, object] | None]] = [
        ("GET", "/api/v1/evaluations/datasets", None),
        ("POST", "/api/v1/evaluations/datasets/sync", None),
        ("POST", "/api/v1/evaluations/runs", {"dataset_name": "knowledge"}),
        ("POST", "/api/v1/evaluations/runs/reconcile", None),
        ("GET", "/api/v1/evaluations/runs", None),
        ("GET", f"/api/v1/evaluations/runs/{sample_id}", None),
        ("POST", f"/api/v1/evaluations/runs/{sample_id}/cancel", None),
        ("GET", f"/api/v1/evaluations/runs/{sample_id}/results", None),
        ("GET", f"/api/v1/evaluations/runs/{sample_id}/compare/{baseline_id}", None),
        ("GET", "/api/v1/evaluations/analytics/overview", None),
        ("GET", "/api/v1/evaluations/analytics/llm-usage", None),
        ("GET", "/api/v1/evaluations/analytics/rag-quality", None),
        ("GET", "/api/v1/evaluations/analytics/agent-performance", None),
    ]

    # 1. Unauthenticated access must fail with 401
    for method, path, body in endpoints:
        resp = await client.request(method, path, json=body)
        assert resp.status_code == 401, f"Expected 401 for unauthenticated {method} {path}"

    # 2. Employee user must fail with 403 across all admin evaluation/analytics endpoints
    emp_token = await _create_and_login_employee(client, db_engine)
    emp_headers = {"Authorization": f"Bearer {emp_token}"}
    for method, path, body in endpoints:
        resp = await client.request(method, path, headers=emp_headers, json=body)
        assert resp.status_code == 403, f"Expected 403 for employee {method} {path}"


@pytest.mark.asyncio
async def test_analytics_bounds_and_telemetry_secret_redaction(
    client: AsyncClient,
    db_engine: AsyncEngine,
) -> None:
    factory = async_sessionmaker(bind=db_engine, class_=AsyncSession, expire_on_commit=False)
    admin_email = f"sec-admin-{uuid.uuid4().hex[:8]}@example.com"
    async with factory() as session:
        session.add(
            User(
                id=uuid.uuid4(),
                email=admin_email,
                full_name="Security Admin",
                hashed_password=hash_password("Password123"),
                role=UserRole.ADMIN,
                is_active=True,
            )
        )
        await session.commit()
    login = await client.post(
        "/api/v1/auth/login", json={"email": admin_email, "password": "Password123"}
    )
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    # Date window > 90 days must fail cleanly with 400 (ValidationAppError)
    today = datetime.now(UTC).date()
    oversized_resp = await client.get(
        "/api/v1/evaluations/analytics/overview",
        headers=headers,
        params={
            "start_date": (today - timedelta(days=120)).isoformat(),
            "end_date": today.isoformat(),
        },
    )
    assert oversized_resp.status_code == 400

    # Telemetry sink must redact secrets embedded in error_category / operation_name
    settings = get_test_settings()
    sink = PostgresTelemetrySink(
        session_factory=factory,
        settings=settings,
        auto_schedule_flush=False,
    )
    secret_jwt = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.secretpayload.signature"
    secret_api_key = "AIzaSySecretTestKey987654321"
    now = datetime.now(UTC).isoformat()
    sink.emit_llm_usage(
        LLMUsageEventRecord(
            event_id=f"sec-redact-{uuid.uuid4().hex}",
            invocation_id="inv-sec-1",
            trace_id="trace-sec-1",
            call_kind="chat",
            operation_name=f"op?api_key={secret_api_key}",
            primary_provider="gemini",
            provider="gemini",
            model="gemini/gemini-2.5-flash",
            attempt_number=1,
            status=LLMInvocationStatus.PROVIDER_ERROR,
            started_at=now,
            ended_at=now,
            latency_ms=10,
            usage_source=TelemetryUsageSource.UNAVAILABLE,
            error_category=f"auth_error_Bearer {secret_jwt}",
            counts_toward_totals=False,
        )
    )
    await sink.flush(drain_all=True)

    async with factory() as session:
        stored = (
            await session.execute(
                select(LLMUsageEvent).where(LLMUsageEvent.invocation_id == "inv-sec-1")
            )
        ).scalar_one()
        assert secret_jwt not in (stored.error_category or "")
        assert secret_api_key not in stored.operation_name
