"""Phase 8 integration tests: readiness, deadlines, PoolTimeout, rate limits, & reconciliation."""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock

import pytest
from app.agents.research.schemas import (
    ResearchComparisonRow,
    ResearchEvidenceAssessment,
    ResearchFinding,
    ResearchPlan,
    ResearchReportOutput,
    ResearchReportSection,
    ResearchReportStatus,
)
from app.agents.schemas import IntentClassification, IntentType
from app.cli.seed_business_data import seed_business_dataset
from app.core.config import Settings, get_settings
from app.core.security import hash_password
from app.core.test_isolation import cleanup_test_redis_namespace
from app.integrations.search.schemas import RawSearchResult, SearchProviderResponse
from app.integrations.search.tavily import TavilySearchProvider
from app.llm.gateway import (
    ChatCompletionResult,
    LiteLLMGateway,
    StructuredCompletionResult,
    TokenUsage,
)
from app.llm.readiness import AIRuntimeState
from app.main import create_app
from app.models.agent_run import AgentRun, AgentRunStatus
from app.models.approval import ApprovalStatus
from app.models.security_event import SecurityEvent
from app.models.user import User, UserRole
from httpx import ASGITransport, AsyncClient
from langchain_core.messages import AIMessage
from psycopg_pool import PoolTimeout
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from tests.conftest import get_test_settings


def _configure_settings(client: AsyncClient, **overrides: Any) -> Settings:
    base = get_test_settings().model_dump()
    base.update(
        {
            "gemini_api_key": SecretStr("dummy-gemini-key"),
            "groq_api_key": SecretStr("dummy-groq-key"),
            "tavily_api_key": SecretStr("tvly-dummy-integration-key"),
            "research_enabled": True,
            "rate_limit_enabled": False,
        }
    )
    base.update(overrides)
    updated = Settings(**base)
    client._transport.app.dependency_overrides[get_settings] = lambda: updated  # type: ignore[attr-defined]
    return updated


async def _register_and_login(
    client: AsyncClient,
    db_engine: AsyncEngine,
    *,
    email: str,
    role: UserRole = UserRole.EMPLOYEE,
) -> tuple[User, str]:
    factory = async_sessionmaker(bind=db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        user = User(
            id=uuid.uuid4(),
            email=email,
            full_name=email.split("@")[0],
            hashed_password=hash_password("Password123"),
            role=role,
            is_active=True,
        )
        session.add(user)
        await session.commit()
    login = await client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": "Password123"},
    )
    assert login.status_code == 200
    return user, str(login.json()["access_token"])


@pytest.mark.asyncio
async def test_health_readiness_and_security_headers(
    client: AsyncClient,
    db_engine: AsyncEngine,
) -> None:
    _configure_settings(client)
    _, token = await _register_and_login(client, db_engine, email="readiness@company.com")

    health_res = await client.get("/api/v1/health")
    assert health_res.status_code == 200
    assert health_res.headers.get("X-Content-Type-Options") == "nosniff"
    assert health_res.headers.get("X-Frame-Options") == "DENY"
    assert health_res.headers.get("Referrer-Policy") == "strict-origin-when-cross-origin"

    ready_res = await client.get("/api/v1/readiness")
    assert ready_res.status_code == 200
    body = ready_res.json()
    assert body["status"] in ("ready", "degraded", "initializing")
    assert "dummy-gemini-key" not in ready_res.text

    # Initializing state returns 503 on AI run without blocking /health
    mgr = client._transport.app.state.ai_readiness  # type: ignore[attr-defined]
    mgr.set_status_for_test(AIRuntimeState.INITIALIZING)
    _configure_settings(client, ai_readiness_wait_seconds=0.05)
    try:
        run_res = await client.post(
            "/api/v1/agents/run",
            headers={"Authorization": f"Bearer {token}"},
            json={"message": "Hello"},
        )
        assert run_res.status_code == 503
        assert run_res.json()["code"] == "ai_runtime_initializing"
        assert (await client.get("/api/v1/health")).status_code == 200
    finally:
        mgr.set_status_for_test(AIRuntimeState.READY)


@pytest.mark.asyncio
async def test_workflow_specific_deadlines_general_60s_vs_research_120s_model(
    client: AsyncClient,
    db_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configure_settings(
        client,
        agent_max_execution_seconds=5,
        research_max_execution_seconds=15,
    )
    _, token = await _register_and_login(client, db_engine, email="deadlines@company.com")

    async def slow_general_structured(*_a: Any, schema: type[Any], **_kw: Any) -> Any:
        if schema.__name__ == "IntentClassification":
            return StructuredCompletionResult(
                parsed=IntentClassification(
                    intent=IntentType.GENERAL, confidence=0.95, reason="General"
                ),
                provider="gemini",
                model="gemini/gemini-3.5-flash-lite",
                fallback_used=False,
                token_usage=TokenUsage(5, 5, 10),
                duration_ms=5,
            )
        raise AssertionError("Unexpected schema")

    async def slow_chat(*_a: Any, **_kw: Any) -> ChatCompletionResult:
        await asyncio.sleep(6.2)
        return ChatCompletionResult(
            message=AIMessage(content="Too late"),
            provider="gemini",
            model="gemini/gemini-3.5-flash-lite",
            fallback_used=False,
            token_usage=TokenUsage(5, 5, 10),
            duration_ms=6200,
        )

    monkeypatch.setattr(LiteLLMGateway, "ainvoke_structured", slow_general_structured)
    monkeypatch.setattr(LiteLLMGateway, "ainvoke_chat", slow_chat)

    res_gen = await client.post(
        "/api/v1/agents/run",
        headers={"Authorization": f"Bearer {token}"},
        json={"message": "Say hello"},
    )
    assert res_gen.status_code == 502

    # Research sleeps 5.6s (> 5s general budget!) and STILL completes within 15s research budget!
    async def research_structured(*_a: Any, schema: type[Any], **_kw: Any) -> Any:
        if schema.__name__ == "IntentClassification":
            return StructuredCompletionResult(
                parsed=IntentClassification(
                    intent=IntentType.RESEARCH, confidence=0.96, reason="Research"
                ),
                provider="gemini",
                model="gemini/gemini-3.5-flash-lite",
                fallback_used=False,
                token_usage=TokenUsage(10, 5, 15),
                duration_ms=5,
            )
        if schema.__name__ == "ResearchPlan":
            await asyncio.sleep(5.6)
            return StructuredCompletionResult(
                parsed=ResearchPlan(
                    objective="LangGraph checkpointer reliability",
                    research_questions=["How does AsyncPostgresSaver work?"],
                    search_queries=["LangGraph AsyncPostgresSaver guide"],
                    expected_report_sections=["Overview"],
                    requires_new_search=True,
                ),
                provider="gemini",
                model="gemini/gemini-3.5-flash-lite",
                fallback_used=False,
                token_usage=TokenUsage(10, 10, 20),
                duration_ms=5600,
            )
        if schema.__name__ == "ResearchEvidenceAssessment":
            return StructuredCompletionResult(
                parsed=ResearchEvidenceAssessment(
                    covered_questions=["How does AsyncPostgresSaver work?"],
                    unanswered_questions=[],
                    conflicting_evidence=[],
                    additional_search_queries=[],
                    should_continue=False,
                ),
                provider="gemini",
                model="gemini/gemini-3.5-flash-lite",
                fallback_used=False,
                token_usage=TokenUsage(10, 10, 20),
                duration_ms=5,
            )
        return StructuredCompletionResult(
            parsed=ResearchReportOutput(
                title="LangGraph Checkpointer Report",
                objective="LangGraph checkpointer reliability",
                executive_summary="Checkpoints persist state safely [SRC-1].",
                key_findings=[
                    ResearchFinding(statement="Persists state [SRC-1]", source_ids=["SRC-1"])
                ],
                sections=[
                    ResearchReportSection(
                        heading="Overview",
                        content="AsyncPostgresSaver persists checkpoints [SRC-1].",
                        source_ids=["SRC-1"],
                    )
                ],
                comparison=[
                    ResearchComparisonRow(
                        criterion="Durability", details=["High"], source_ids=["SRC-1"]
                    )
                ],
                conclusion="Summary complete [SRC-1].",
                recommendations=["Use bounded pool"],
                limitations=[],
                unanswered_questions=[],
                citations=["SRC-1"],
                status=ResearchReportStatus.COMPLETED,
            ),
            provider="gemini",
            model="gemini/gemini-3.5-flash-lite",
            fallback_used=False,
            token_usage=TokenUsage(20, 20, 40),
            duration_ms=10,
        )

    monkeypatch.setattr(LiteLLMGateway, "ainvoke_structured", research_structured)
    monkeypatch.setattr(
        TavilySearchProvider,
        "search",
        AsyncMock(
            return_value=SearchProviderResponse(
                provider="tavily",
                query="LangGraph AsyncPostgresSaver guide",
                search_depth="basic",
                retrieved_at=datetime.now(UTC),
                results=[
                    RawSearchResult(
                        title="LangGraph Docs",
                        url="https://docs.langchain.com/langgraph",
                        content="AsyncPostgresSaver saves checkpoints in PostgreSQL.",
                        score=0.95,
                    )
                ],
                duration_ms=10,
            )
        ),
    )

    res_research = await client.post(
        "/api/v1/agents/run",
        headers={"Authorization": f"Bearer {token}"},
        json={"message": "Research LangGraph AsyncPostgresSaver reliability"},
    )
    assert res_research.status_code == 200
    assert res_research.json()["detected_intent"] == "research"
    assert res_research.json()["research_status"] == "completed"


@pytest.mark.asyncio
async def test_checkpoint_pool_timeout_returns_safe_503_and_audits(
    client: AsyncClient,
    db_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configure_settings(client)
    user, token = await _register_and_login(client, db_engine, email="pooltimeout@company.com")

    class _PoolBusyGraph:
        async def ainvoke(self, *_a: Any, **_kw: Any) -> Any:
            raise PoolTimeout("couldn't get a connection after 10.00 sec")

    monkeypatch.setattr(
        "app.services.agent_service.AgentExecutionService._compile_graph",
        lambda *_a, **_kw: _PoolBusyGraph(),
    )

    res = await client.post(
        "/api/v1/agents/run",
        headers={"Authorization": f"Bearer {token}"},
        json={"message": "Hello"},
    )
    assert res.status_code == 503
    assert res.json()["code"] == "checkpoint_pool_timeout"

    factory = async_sessionmaker(bind=db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        runs = list(
            (await session.execute(select(AgentRun).where(AgentRun.owner_user_id == user.id)))
            .scalars()
            .all()
        )
        assert runs[-1].execution_status == AgentRunStatus.FAILED.value
        assert runs[-1].safe_error_category == "checkpoint_pool_timeout"
        events = list((await session.execute(select(SecurityEvent))).scalars().all())
        assert any(e.reason_code == "checkpoint_pool_timeout" for e in events)


@pytest.mark.asyncio
async def test_approval_resumption_timeout_enters_pending_reconciliation_then_recovers(
    client: AsyncClient,
    db_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configure_settings(client)
    emp, emp_tok = await _register_and_login(client, db_engine, email="emp_rec@company.com")
    _, admin_tok = await _register_and_login(
        client, db_engine, email="admin_rec@company.com", role=UserRole.ADMIN
    )

    factory = async_sessionmaker(bind=db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        await seed_business_dataset(db=session, owner_user_id=emp.id)
        await session.commit()

    calls = 0

    async def fake_structured(*_a: Any, **_kw: Any) -> StructuredCompletionResult:
        return StructuredCompletionResult(
            parsed=IntentClassification(
                intent=IntentType.OPERATIONS, confidence=0.95, reason="Ticket request"
            ),
            provider="gemini",
            model="gemini/gemini-3.5-flash-lite",
            fallback_used=False,
            token_usage=TokenUsage(10, 5, 15),
            duration_ms=5,
        )

    async def fake_chat(*_a: Any, **_kw: Any) -> ChatCompletionResult:
        nonlocal calls
        calls += 1
        if calls == 1:
            return ChatCompletionResult(
                message=AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "id": "call-tkt",
                            "name": "create_support_ticket",
                            "args": {
                                "customer_reference": "CUST-1001",
                                "subject": "Late shipment follow-up",
                                "description": "Package delayed two days.",
                                "priority": "high",
                            },
                        }
                    ],
                ),
                provider="gemini",
                model="gemini/gemini-3.5-flash-lite",
                fallback_used=False,
                token_usage=TokenUsage(20, 20, 40),
                duration_ms=10,
            )
        return ChatCompletionResult(
            message=AIMessage(content="Proposed support ticket creation."),
            provider="gemini",
            model="gemini/gemini-3.5-flash-lite",
            fallback_used=False,
            token_usage=TokenUsage(15, 10, 25),
            duration_ms=8,
        )

    monkeypatch.setattr(LiteLLMGateway, "ainvoke_structured", fake_structured)
    monkeypatch.setattr(LiteLLMGateway, "ainvoke_chat", fake_chat)

    propose_res = await client.post(
        "/api/v1/agents/run",
        headers={"Authorization": f"Bearer {emp_tok}"},
        json={"message": "Create high priority support ticket for CUST-1001 delivery delay"},
    )
    assert propose_res.status_code == 200
    assert propose_res.json()["requires_approval"] is True
    approval_id = propose_res.json()["pending_approval"]["id"]

    # Force a PoolTimeout on graph resume during /approve
    orig_aget_tuple = None
    saver = client._transport.app.state.checkpoint_manager.saver  # type: ignore[attr-defined]
    if saver is not None:
        orig_aget_tuple = saver.aget_tuple

    class _TimeoutResumeGraph:
        async def ainvoke(self, *_a: Any, **_kw: Any) -> Any:
            raise TimeoutError("Resume timeout")

    monkeypatch.setattr(
        "app.services.agent_service.AgentExecutionService._compile_graph",
        lambda *_a, **_kw: _TimeoutResumeGraph(),
    )
    approve_res = await client.post(
        f"/api/v1/approvals/{approval_id}/approve",
        headers={"Authorization": f"Bearer {admin_tok}"},
        json={"reason": "Approved"},
    )
    assert approve_res.status_code == 200
    assert approve_res.json()["execution_outcome"] == "pending_reconciliation"
    assert approve_res.json()["approval"]["status"] == ApprovalStatus.APPROVED.value

    # Recover cleanly with real execution
    monkeypatch.undo()
    if saver is not None and orig_aget_tuple is not None:
        saver.aget_tuple = orig_aget_tuple
    rec_res = await client.post(
        f"/api/v1/approvals/{approval_id}/recover",
        headers={"Authorization": f"Bearer {admin_tok}"},
    )
    assert rec_res.status_code == 200
    assert rec_res.json()["execution_outcome"] == "approved_executed"
    assert rec_res.json()["approval"]["status"] == ApprovalStatus.EXECUTED.value


@pytest.mark.asyncio
async def test_request_body_size_limit_returns_413_and_rate_limiter_enforces_429(
    db_engine: AsyncEngine,
) -> None:
    base = get_test_settings().model_dump()
    base["max_request_body_bytes"] = 4096
    base["rate_limit_enabled"] = True
    base["rate_limit_login_per_window"] = 2
    base["rate_limit_window_seconds"] = 60
    tight_settings = Settings(**base)

    app = create_app(tight_settings)
    app.dependency_overrides[get_settings] = lambda: tight_settings

    async with app.router.lifespan_context(app):
        redis_mgr = app.state.redis_manager
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://localhost:5173",
        ) as c:
            too_big = await c.post(
                "/api/v1/auth/login",
                json={"email": "nobody@company.com", "password": "A" * 4500},
            )
            assert too_big.status_code == 413
            assert too_big.json()["code"] == "payload_too_large"

            # Rate limit after 2 auth attempts (clean only isolated test namespace)
            await cleanup_test_redis_namespace(
                redis_mgr.client,
                redis_url=tight_settings.redis_url,
                namespace=tight_settings.redis_key_prefix,
            )
            r1 = await c.post("/api/v1/auth/login", json={"email": "x@y.com", "password": "wrong"})
            r2 = await c.post("/api/v1/auth/login", json={"email": "x@y.com", "password": "wrong"})
            r3 = await c.post("/api/v1/auth/login", json={"email": "x@y.com", "password": "wrong"})
            assert r1.status_code == 401
            assert r2.status_code == 401
            assert r3.status_code == 429
            assert int(r3.headers.get("Retry-After", "0")) >= 1
            await cleanup_test_redis_namespace(
                redis_mgr.client,
                redis_url=tight_settings.redis_url,
                namespace=tight_settings.redis_key_prefix,
            )
