"""Stage 5 integration tests: telemetry path, tracing API, leases, and Tavily monthly budget."""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from app.agents.schemas import IntentClassification, IntentType
from app.core.security import hash_password
from app.core.test_isolation import cleanup_test_redis_namespace
from app.db.redis import RedisManager
from app.evaluation.datasets import load_dataset
from app.llm import gateway as gateway_module
from app.models.agent_run import AgentRun, AgentRunStatus
from app.models.evaluation import (
    EvaluationRun,
    LLMUsageEvent,
    PersistedEvalRunStatus,
)
from app.models.user import User, UserRole
from app.observability.postgres_sink import PostgresTelemetrySink
from app.repositories.evaluation_repository import EvaluationRepository
from app.security.rate_limiter import RedisRateLimiter
from httpx import AsyncClient
from langchain_core.messages import AIMessage
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from tests.conftest import get_test_settings


async def _create_and_login_admin(
    client: AsyncClient,
    db_engine: AsyncEngine,
    *,
    email: str = "stage5-admin@example.com",
) -> tuple[User, str]:
    factory = async_sessionmaker(bind=db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        user = User(
            id=uuid.uuid4(),
            email=email,
            full_name="Stage5 Admin",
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
async def test_live_telemetry_pipeline_end_to_end_via_agent_run(
    client: AsyncClient,
    db_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify FastAPI -> LangGraph -> LiteLLMGateway -> PostgresTelemetrySink -> Analytics."""
    _, token = await _create_and_login_admin(client, db_engine)
    headers = {"Authorization": f"Bearer {token}"}

    # Keep readiness and capability checks offline with mocked ChatLiteLLM runnable.
    monkeypatch.setattr(gateway_module, "_load_litellm", lambda: object())
    monkeypatch.setattr(gateway_module, "check_model_capabilities", lambda *a, **kw: True)
    monkeypatch.setattr(gateway_module, "resolve_api_key_for_model", lambda *a, **kw: "mock-key")

    class _FakeRunnable:
        def __init__(self, *, structured: bool) -> None:
            self._structured = structured

        def bind_tools(self, _tools: Any) -> _FakeRunnable:
            return self

        def with_structured_output(self, *_args: Any, **_kwargs: Any) -> _FakeRunnable:
            return _FakeRunnable(structured=True)

        async def ainvoke(self, _messages: Any) -> Any:
            if self._structured:
                return {
                    "parsed": IntentClassification(
                        intent=IntentType.GENERAL,
                        confidence=0.95,
                        reason="General greeting handled without tools",
                    ),
                    "raw": AIMessage(
                        content='{"intent":"general"}',
                        usage_metadata={
                            "input_tokens": 40,
                            "output_tokens": 12,
                            "total_tokens": 52,
                        },
                    ),
                    "parsing_error": None,
                }
            return AIMessage(
                content="Hello! Here is a safe offline mocked response.",
                usage_metadata={
                    "input_tokens": 60,
                    "output_tokens": 25,
                    "total_tokens": 85,
                },
            )

    monkeypatch.setattr(
        gateway_module.LiteLLMGateway,
        "_build_chat_model",
        lambda self, **kwargs: _FakeRunnable(structured=False),
    )

    secret_prompt_text = "SECRET_PROMPT_MARKER_DO_NOT_LEAK_IN_TELEMETRY"
    run_resp = await client.post(
        "/api/v1/agents/run",
        headers=headers,
        json={"message": f"Hello copilot ({secret_prompt_text})"},
    )
    assert run_resp.status_code == 200
    run_data = run_resp.json()
    run_id = run_data["run_id"]
    assert run_data["execution_status"] == "completed"

    # Flush the app's durable PostgreSQL sink deterministically before querying endpoints.
    asgi_app = client._transport.app  # type: ignore[attr-defined]
    sink = asgi_app.state.postgres_telemetry_sink
    assert isinstance(sink, PostgresTelemetrySink)
    await sink.flush(drain_all=True)
    sink_stats = sink.stats()
    assert sink_stats["dropped_queue_full"] == 0
    assert sink_stats["persisted_count"] >= 2

    events_resp = await client.get(
        f"/api/v1/evaluations/telemetry/events?agent_run_id={run_id}",
        headers=headers,
    )
    assert events_resp.status_code == 200
    events_body = events_resp.json()
    assert events_body["total"] == 2
    assert len(events_body["items"]) == 2
    assert secret_prompt_text not in events_resp.text
    assert "safe offline mocked response" not in events_resp.text

    total_tokens_sum = sum(int(item["total_tokens"] or 0) for item in events_body["items"])
    assert total_tokens_sum == 137
    for item in events_body["items"]:
        assert item["agent_run_id"] == run_id
        assert item["trace_id"]
        assert item["request_id"]
        assert item["invocation_id"]
        assert item["status"] == "succeeded"
        assert item["counts_toward_totals"] is True
        assert item["usage_source"] == "provider_reported"
        assert item["latency_ms"] >= 0

    usage_resp = await client.get("/api/v1/evaluations/analytics/llm-usage", headers=headers)
    assert usage_resp.status_code == 200
    usage_data = usage_resp.json()
    assert usage_data["physical_attempts"] == 2
    assert usage_data["known_total_tokens"] == 137

    overview_resp = await client.get("/api/v1/evaluations/analytics/overview", headers=headers)
    assert overview_resp.status_code == 200
    overview_data = overview_resp.json()
    assert overview_data["physical_llm_attempts"] == 2
    assert overview_data["known_total_tokens"] == 137


@pytest.mark.asyncio
async def test_telemetry_events_filters_pagination_and_abandoned_distinction(
    client: AsyncClient,
    db_engine: AsyncEngine,
) -> None:
    """Verify /telemetry/events filters, page limit<=100, and abandoned vs physical rows."""
    user, token = await _create_and_login_admin(
        client, db_engine, email="stage5-filters@example.com"
    )
    headers = {"Authorization": f"Bearer {token}"}
    factory = async_sessionmaker(bind=db_engine, class_=AsyncSession, expire_on_commit=False)

    run_id = uuid.uuid4()
    now = datetime.now(UTC)
    async with factory() as session:
        session.add(
            AgentRun(
                id=run_id,
                owner_user_id=user.id,
                request_id="req-filter-1",
                trace_id="trace-filter-1",
                workflow_name="copilot_foundation",
                detected_intent="knowledge",
                execution_status=AgentRunStatus.COMPLETED.value,
                requested_model="gemini/gemini-3.5-flash-lite",
                created_at=now,
            )
        )
        await session.flush()
        session.add_all(
            [
                LLMUsageEvent(
                    id=uuid.uuid4(),
                    idempotency_key="evt-phys-1",
                    invocation_id="inv-filter-1",
                    agent_run_id=run_id,
                    user_id=user.id,
                    request_id="req-filter-1",
                    trace_id="trace-filter-1",
                    span_id="span-1",
                    parent_span_id="root-1",
                    call_kind="chat",
                    operation_name="litellm.ainvoke_chat",
                    primary_provider="gemini",
                    provider="gemini",
                    model="gemini/gemini-3.5-flash-lite",
                    attempt_number=1,
                    repair_attempt=0,
                    is_retry=False,
                    is_fallback=False,
                    status="timeout",
                    error_category="timeout",
                    abandoned_executor_thread=True,
                    counts_toward_totals=False,
                    input_tokens=None,
                    output_tokens=None,
                    total_tokens=None,
                    usage_source="unavailable",
                    estimated_cost_usd=None,
                    cost_status="unknown",
                    latency_ms=19200,
                    started_at=now - timedelta(seconds=20),
                    ended_at=now - timedelta(seconds=1),
                    created_at=now - timedelta(seconds=1),
                ),
                LLMUsageEvent(
                    id=uuid.uuid4(),
                    idempotency_key="evt-abandoned-1",
                    invocation_id="inv-filter-1",
                    agent_run_id=run_id,
                    user_id=user.id,
                    request_id="req-filter-1",
                    trace_id="trace-filter-1",
                    span_id="span-1",
                    parent_span_id="root-1",
                    call_kind="chat",
                    operation_name="litellm.ainvoke_chat",
                    primary_provider="gemini",
                    provider="gemini",
                    model="gemini/gemini-3.5-flash-lite",
                    attempt_number=1,
                    repair_attempt=0,
                    is_retry=False,
                    is_fallback=False,
                    status="abandoned",
                    error_category="cancelled",
                    abandoned_executor_thread=True,
                    counts_toward_totals=False,
                    input_tokens=None,
                    output_tokens=None,
                    total_tokens=None,
                    usage_source="unavailable",
                    estimated_cost_usd=None,
                    cost_status="unknown",
                    latency_ms=25000,
                    started_at=now - timedelta(seconds=20),
                    ended_at=now,
                    created_at=now,
                ),
                LLMUsageEvent(
                    id=uuid.uuid4(),
                    idempotency_key="evt-phys-2",
                    invocation_id="inv-filter-1",
                    agent_run_id=run_id,
                    user_id=user.id,
                    request_id="req-filter-1",
                    trace_id="trace-filter-1",
                    span_id="span-2",
                    parent_span_id="root-1",
                    call_kind="chat",
                    operation_name="litellm.ainvoke_chat",
                    primary_provider="gemini",
                    provider="groq",
                    model="groq/openai/gpt-oss-20b",
                    attempt_number=2,
                    repair_attempt=0,
                    is_retry=False,
                    is_fallback=True,
                    status="succeeded",
                    error_category=None,
                    abandoned_executor_thread=False,
                    counts_toward_totals=True,
                    input_tokens=50,
                    output_tokens=20,
                    total_tokens=70,
                    usage_source="provider_reported",
                    estimated_cost_usd=Decimal("0.00001400"),
                    cost_status="known",
                    latency_ms=650,
                    started_at=now - timedelta(seconds=1),
                    ended_at=now,
                    created_at=now + timedelta(seconds=1),
                ),
            ]
        )
        await session.commit()

    # Provider filter + pagination
    p1 = await client.get(
        "/api/v1/evaluations/telemetry/events?trace_id=trace-filter-1&limit=2&offset=0",
        headers=headers,
    )
    assert p1.status_code == 200
    assert p1.json()["total"] == 3
    assert len(p1.json()["items"]) == 2
    assert p1.json()["items"][0]["provider"] == "groq"

    p2 = await client.get(
        "/api/v1/evaluations/telemetry/events?trace_id=trace-filter-1&limit=2&offset=2",
        headers=headers,
    )
    assert p2.status_code == 200
    assert len(p2.json()["items"]) == 1
    assert p2.json()["items"][0]["status"] == "timeout"

    abandoned = await client.get(
        "/api/v1/evaluations/telemetry/events?status=abandoned&provider=gemini",
        headers=headers,
    )
    assert abandoned.status_code == 200
    assert abandoned.json()["total"] == 1
    row = abandoned.json()["items"][0]
    assert row["abandoned_executor_thread"] is True
    assert row["counts_toward_totals"] is False
    assert row["total_tokens"] is None
    assert row["estimated_cost_usd"] is None


@pytest.mark.asyncio
async def test_evaluation_expired_lease_takeover_prevents_stale_completion_and_preserves_active(
    db_engine: AsyncEngine,
    db_session: AsyncSession,
) -> None:
    """Expired worker cannot overwrite newer owner; non-expired running run stays active."""
    _ = db_session
    factory = async_sessionmaker(bind=db_engine, class_=AsyncSession, expire_on_commit=False)
    loaded = load_dataset("knowledge")

    run_stolen_id = uuid.uuid4()
    run_active_id = uuid.uuid4()
    now = datetime.now(UTC)

    async with factory() as session:
        repo = EvaluationRepository(session)
        ds = await repo.sync_loaded_dataset(loaded)
        await repo.create_run(
            EvaluationRun(
                id=run_stolen_id,
                run_identifier=f"eval-{run_stolen_id.hex[:10]}",
                dataset_id=ds.id,
                status=PersistedEvalRunStatus.RUNNING.value,
                eval_mode="offline_deterministic",
                data_origin="synthetic_fixture",
                dataset_version=ds.version,
                worker_owner="worker-stale",
                lease_expires_at=now - timedelta(seconds=10),
                started_at=now - timedelta(minutes=1),
            )
        )
        await repo.create_run(
            EvaluationRun(
                id=run_active_id,
                run_identifier=f"eval-{run_active_id.hex[:10]}",
                dataset_id=ds.id,
                status=PersistedEvalRunStatus.RUNNING.value,
                eval_mode="offline_deterministic",
                data_origin="synthetic_fixture",
                dataset_version=ds.version,
                worker_owner="worker-live",
                lease_expires_at=now + timedelta(seconds=60),
                started_at=now,
            )
        )
        await session.commit()

    async with factory() as session:
        repo = EvaluationRepository(session)
        # Active run with fresh lease must NOT be reconciled!
        reconciled_ids = await repo.reconcile_interrupted_runs(now=now - timedelta(seconds=20))
        assert run_active_id not in reconciled_ids

        # Claim expired run under worker-new
        claimed = await repo.claim_run_for_execution(
            run_id=run_stolen_id,
            worker_owner="worker-new",
            lease_expires_at=now + timedelta(seconds=30),
        )
        assert claimed is True
        await session.commit()

    # Stale worker attempts late completion/failure -> rejected atomically (returns None)
    async with factory() as session:
        repo = EvaluationRepository(session)
        late_complete = await repo.complete_run_with_results(
            run_id=run_stolen_id,
            status=PersistedEvalRunStatus.COMPLETED,
            code_revision="stale",
            summary_metrics=[],
            total_cases=1,
            passed_cases=1,
            failed_cases=0,
            case_pass_rate=1.0,
            total_tokens=None,
            estimated_cost_usd=None,
            threshold_failures=[],
            trace_id="stale-trace",
            langfuse_exported=False,
            result_rows=[],
            worker_owner="worker-stale",
        )
        assert late_complete is None

        await repo.mark_failed_or_cancelled(
            run_id=run_stolen_id,
            status=PersistedEvalRunStatus.FAILED,
            error_summary="stale overwrite attempt",
            worker_owner="worker-stale",
        )
        await session.commit()

    async with factory() as session:
        cur = (
            await session.execute(
                select(EvaluationRun).where(EvaluationRun.id == run_stolen_id)
            )
        ).scalar_one()
        assert cur.status == PersistedEvalRunStatus.RUNNING.value
        assert cur.worker_owner == "worker-new"


@pytest.mark.asyncio
async def test_tavily_monthly_budget_atomic_concurrency_on_isolated_redis() -> None:
    """Concurrent search quota requests on isolated Redis DB /1 never exceed monthly cap."""
    settings = get_test_settings()
    settings.redis_key_prefix = f"{settings.redis_key_prefix}tavily_month_{uuid.uuid4().hex[:8]}:"
    settings.research_user_max_searches_per_hour = 20
    settings.research_global_daily_search_budget = 20
    settings.research_global_monthly_search_budget = 3

    redis_mgr = RedisManager(settings.redis_url, timeout_seconds=5.0)
    try:
        limiter = RedisRateLimiter(redis_manager=redis_mgr, settings=settings)

        async def _try_one(idx: int) -> tuple[bool, str | None]:
            return await limiter.consume_research_search_quota(
                user_id=f"concurrent-user-{idx}",
                attempts_requested=1,
                search_depth="basic",
            )

        outcomes = await asyncio.gather(*[_try_one(i) for i in range(5)])
        allowed_count = sum(1 for ok, _ in outcomes if ok)
        rejected = [reason for ok, reason in outcomes if not ok]
        assert allowed_count == 3
        assert len(rejected) == 2
        assert all(reason == "global_monthly_budget_exceeded" for reason in rejected)

        # Verify retry usage recording increments existing counter non-destructively
        await limiter.record_research_retry_usage(
            user_id="concurrent-user-0",
            attempts_used=1,
            search_depth="basic",
        )
        ok_after, reason_after = await limiter.consume_research_search_quota(
            user_id="concurrent-user-99",
            attempts_requested=1,
        )
        assert ok_after is False
        assert reason_after == "global_monthly_budget_exceeded"
    finally:
        await cleanup_test_redis_namespace(
            redis_mgr.client,
            redis_url=settings.redis_url,
            namespace=settings.redis_key_prefix,
        )
        await redis_mgr.close()
