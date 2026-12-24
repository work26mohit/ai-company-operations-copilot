"""Stage 5 security tests: telemetry endpoint RBAC, filter validation, redaction, and retention."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest
from app.cli.inspect_retention import inspect_retention_report
from app.core.security import hash_password
from app.models.evaluation import LLMUsageEvent
from app.models.user import User, UserRole
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker


async def _login_role(
    client: AsyncClient,
    db_engine: AsyncEngine,
    *,
    role: UserRole,
) -> str:
    factory = async_sessionmaker(bind=db_engine, class_=AsyncSession, expire_on_commit=False)
    email = f"{role.value}-{uuid.uuid4().hex[:8]}@example.com"
    async with factory() as session:
        session.add(
            User(
                id=uuid.uuid4(),
                email=email,
                full_name=f"Stage5 {role.value}",
                hashed_password=hash_password("Password123"),
                role=role,
                is_active=True,
            )
        )
        await session.commit()
    resp = await client.post("/api/v1/auth/login", json={"email": email, "password": "Password123"})
    assert resp.status_code == 200
    return str(resp.json()["access_token"])


@pytest.mark.asyncio
async def test_telemetry_events_endpoint_rbac_and_validation(
    client: AsyncClient,
    db_engine: AsyncEngine,
) -> None:
    """Enforce 401 unauth, 403 employee, and strict filter/page/window validation for admin."""
    unauth = await client.get("/api/v1/evaluations/telemetry/events")
    assert unauth.status_code == 401

    emp_token = await _login_role(client, db_engine, role=UserRole.EMPLOYEE)
    emp_resp = await client.get(
        "/api/v1/evaluations/telemetry/events",
        headers={"Authorization": f"Bearer {emp_token}"},
    )
    assert emp_resp.status_code == 403

    admin_token = await _login_role(client, db_engine, role=UserRole.ADMIN)
    admin_headers = {"Authorization": f"Bearer {admin_token}"}

    # Limit > 100 rejected
    too_many = await client.get(
        "/api/v1/evaluations/telemetry/events?limit=101",
        headers=admin_headers,
    )
    assert too_many.status_code == 422

    # Date range > 90 days rejected with ValidationAppError (400)
    bad_range = await client.get(
        "/api/v1/evaluations/telemetry/events?start_date=2026-01-01&end_date=2026-12-01",
        headers=admin_headers,
    )
    assert bad_range.status_code == 400

    # Injection / malformed trace_id filter rejected with ValidationAppError (400)
    bad_filter = await client.get(
        "/api/v1/evaluations/telemetry/events?trace_id=abc%27%3B%20DROP%20TABLE",
        headers=admin_headers,
    )
    assert bad_filter.status_code == 400


@pytest.mark.asyncio
async def test_telemetry_events_sanitizes_secret_like_metadata_on_read(
    client: AsyncClient,
    db_engine: AsyncEngine,
) -> None:
    """Ensure even if legacy/raw metadata has secret patterns, /telemetry/events scrubs it."""
    admin_token = await _login_role(client, db_engine, role=UserRole.ADMIN)
    factory = async_sessionmaker(bind=db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        session.add(
            LLMUsageEvent(
                id=uuid.uuid4(),
                idempotency_key="sec-sanitize-1",
                invocation_id="inv-sec-1",
                trace_id="trace-sec-1",
                call_kind="chat",
                operation_name="litellm Bearer eyJhbGciOiJIUzI1NiJ9.payload.sig",
                primary_provider="gemini",
                provider="gemini",
                model="gemini/gemini-3.5-flash-lite",
                attempt_number=1,
                repair_attempt=0,
                is_retry=False,
                is_fallback=False,
                status="provider_error",
                error_category="AIzaSyFakeLeakyKey1234567890",
                abandoned_executor_thread=False,
                counts_toward_totals=False,
                usage_source="unavailable",
                cost_status="unknown",
                latency_ms=100,
                created_at=datetime.now(UTC),
            )
        )
        await session.commit()

    resp = await client.get(
        "/api/v1/evaluations/telemetry/events?trace_id=trace-sec-1",
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert resp.status_code == 200
    assert "eyJhbGciOiJIUzI1NiJ9" not in resp.text
    assert "AIzaSyFakeLeakyKey1234567890" not in resp.text


def test_retention_inspection_cli_uses_isolated_db_and_is_read_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Retention dry-run inspector never mutates tables and targets test DB when configured."""
    from tests.conftest import get_test_settings

    test_settings = get_test_settings()
    monkeypatch.setattr("app.cli.inspect_retention.get_settings", lambda: test_settings)

    report = inspect_retention_report()
    assert report["database"] == "copilot_test"
    assert report["automatic_cleanup_enabled"] is False
    table_names = {entry["table_name"] for entry in report["tables"]}
    assert {
        "llm_usage_events",
        "evaluation_runs",
        "evaluation_results",
        "agent_runs",
        "security_events",
        "checkpoints",
    }.issubset(table_names)
