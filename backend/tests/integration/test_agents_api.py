"""Integration tests for Phase 3 LangGraph execution, tool calling, fallback, and telemetry."""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest
from app.agents.schemas import IntentClassification, IntentType
from app.core.config import Settings, get_settings
from app.llm.gateway import (
    ChatCompletionResult,
    LiteLLMGateway,
    StructuredCompletionResult,
    TokenUsage,
)
from app.models.agent_run import AgentRun
from app.models.tool_execution import ToolExecution
from httpx import AsyncClient
from langchain_core.messages import AIMessage, ToolMessage
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from tests.conftest import get_test_settings


async def _register_and_login(
    client: AsyncClient,
    *,
    email: str = "agentuser@company.com",
    full_name: str = "Agent User",
    password: str = "Password123",  # noqa: S107
) -> str:
    reg = await client.post(
        "/api/v1/auth/register",
        json={"email": email, "full_name": full_name, "password": password},
    )
    assert reg.status_code == 201
    login = await client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": password},
    )
    assert login.status_code == 200
    return str(login.json()["access_token"])


def _override_ai_settings(client: AsyncClient, **overrides: object) -> Settings:
    base = get_test_settings().model_dump()
    base.update(
        {
            "gemini_api_key": SecretStr("dummy-gemini-key"),
            "groq_api_key": SecretStr("dummy-groq-key"),
            "llm_primary_model": "gemini/gemini-2.5-flash",
            "llm_fallback_model": "groq/openai/gpt-oss-20b",
            "llm_fallback_enabled": True,
        }
    )
    base.update(overrides)
    test_settings = Settings(**base)
    client._transport.app.dependency_overrides[get_settings] = lambda: test_settings  # type: ignore[attr-defined]
    return test_settings


@pytest.mark.asyncio
async def test_capabilities_endpoint_returns_phase3_tools_and_models(client: AsyncClient) -> None:
    _override_ai_settings(client)
    token = await _register_and_login(client)

    res = await client.get(
        "/api/v1/agents/capabilities",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["active_phase"] == "Phase 7"
    assert body["primary_model"] == "gemini/gemini-2.5-flash"
    assert body["primary_configured"] is True
    assert {"general", "knowledge", "operations"}.issubset(set(body["supported_intents"]))
    assert "research" in body["supported_intents"] or body["unavailable_future_intents"] == [
        "research"
    ]
    assert "research_max_search_calls" in body["limits"]
    assert "knowledge_retrieval_top_k" in body["limits"]
    assert "approval_expiration_hours" in body["limits"]
    assert "dummy-gemini-key" not in str(body)
    tool_names = {t["name"] for t in body["available_tools"]}
    by_name = {t["name"]: t for t in body["available_tools"]}
    assert by_name["request_refund"]["action_classification"] == "approval_required"
    assert by_name["create_support_ticket"]["action_classification"] == "approval_required"
    assert by_name["get_order"]["action_classification"] == "read_only"
    assert {
        "calculate",
        "get_current_datetime",
        "get_platform_capabilities",
        "get_customer",
        "search_customers",
        "get_order",
        "list_customer_orders",
        "get_invoice",
        "get_payment_status",
        "get_support_ticket",
        "check_refund_eligibility",
    }.issubset(tool_names)


@pytest.mark.asyncio
async def test_agent_run_general_conversation_and_persistence(
    client: AsyncClient,
    db_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _override_ai_settings(client)
    token = await _register_and_login(client)

    monkeypatch.setattr(
        LiteLLMGateway,
        "ainvoke_structured",
        AsyncMock(
            return_value=StructuredCompletionResult(
                parsed=IntentClassification(
                    intent=IntentType.GENERAL,
                    confidence=0.98,
                    reason="General platform question.",
                ),
                provider="gemini",
                model="gemini/gemini-2.5-flash",
                fallback_used=False,
                token_usage=TokenUsage(12, 8, 20),
                duration_ms=15,
            )
        ),
    )
    monkeypatch.setattr(
        LiteLLMGateway,
        "ainvoke_chat",
        AsyncMock(
            return_value=ChatCompletionResult(
                message=AIMessage(content="Hello! I am ready to help with Phase 3 capabilities."),
                provider="gemini",
                model="gemini/gemini-2.5-flash",
                fallback_used=False,
                token_usage=TokenUsage(30, 15, 45),
                duration_ms=25,
            )
        ),
    )

    run_res = await client.post(
        "/api/v1/agents/run",
        headers={"Authorization": f"Bearer {token}"},
        json={"message": "Hello, what can you do?"},
    )
    assert run_res.status_code == 200
    body = run_res.json()
    assert body["detected_intent"] == "general"
    assert body["execution_status"] == "completed"
    assert body["actual_provider"] == "gemini"
    assert body["token_usage"]["total_tokens"] == 65
    assert body["final_response"].startswith("Hello!")

    # Verify list & detail endpoints
    list_res = await client.get(
        "/api/v1/agents/runs",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert list_res.status_code == 200
    assert list_res.json()["total"] == 1

    detail_res = await client.get(
        f"/api/v1/agents/runs/{body['run_id']}",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert detail_res.status_code == 200
    assert detail_res.json()["detected_intent"] == "general"

    # Verify PostgreSQL row exists
    factory = async_sessionmaker(bind=db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        rows = (await session.execute(select(AgentRun))).scalars().all()
        assert len(rows) == 1
        assert rows[0].execution_status == "completed"
        assert rows[0].total_tokens == 65


@pytest.mark.asyncio
async def test_agent_run_executes_tool_passes_result_and_persists_telemetry(
    client: AsyncClient,
    db_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _override_ai_settings(client)
    token = await _register_and_login(client)

    monkeypatch.setattr(
        LiteLLMGateway,
        "ainvoke_structured",
        AsyncMock(
            return_value=StructuredCompletionResult(
                parsed=IntentClassification(
                    intent=IntentType.GENERAL,
                    confidence=0.95,
                    reason="Arithmetic request.",
                ),
                provider="gemini",
                model="gemini/gemini-2.5-flash",
                fallback_used=False,
                token_usage=TokenUsage(10, 5, 15),
                duration_ms=10,
            )
        ),
    )

    seen_tool_messages: list[str] = []

    async def fake_ainvoke_chat(
        _self: LiteLLMGateway,
        messages: list[object],
        **_kwargs: object,
    ) -> ChatCompletionResult:
        tool_msgs = [m for m in messages if isinstance(m, ToolMessage)]
        if not tool_msgs:
            return ChatCompletionResult(
                message=AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "id": "call_calc_1",
                            "name": "calculate",
                            "args": {"operation": "multiply", "a": 12, "b": 4},
                        }
                    ],
                ),
                provider="groq",
                model="groq/openai/gpt-oss-20b",
                fallback_used=True,
                token_usage=TokenUsage(20, 10, 30),
                duration_ms=18,
            )
        seen_tool_messages.append(str(tool_msgs[-1].content))
        return ChatCompletionResult(
            message=AIMessage(content="12 multiplied by 4 equals 48."),
            provider="groq",
            model="groq/openai/gpt-oss-20b",
            fallback_used=True,
            token_usage=TokenUsage(25, 12, 37),
            duration_ms=20,
        )

    monkeypatch.setattr(LiteLLMGateway, "ainvoke_chat", fake_ainvoke_chat)

    res = await client.post(
        "/api/v1/agents/run",
        headers={"Authorization": f"Bearer {token}"},
        json={"message": "What is 12 * 4?"},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["fallback_used"] is True
    assert body["actual_provider"] == "groq"
    assert body["actual_model"] == "groq/openai/gpt-oss-20b"
    assert len(body["tool_executions"]) == 1
    assert body["tool_executions"][0]["tool_name"] == "calculate"
    assert body["tool_executions"][0]["status"] == "completed"
    assert "48" in body["final_response"]
    assert seen_tool_messages and '"result":48.0' in seen_tool_messages[0]

    factory = async_sessionmaker(bind=db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        tool_rows = (await session.execute(select(ToolExecution))).scalars().all()
        assert len(tool_rows) == 1
        assert tool_rows[0].tool_name == "calculate"
        assert tool_rows[0].execution_status == "completed"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("intent", "expected_fragment"),
    [
        (IntentType.UNSUPPORTED, "unsupported or restricted operation"),
    ],
)
async def test_agent_run_handles_future_phase_intents_without_fabrication(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    intent: IntentType,
    expected_fragment: str,
) -> None:
    _override_ai_settings(client)
    token = await _register_and_login(client, email=f"{intent.value}@company.com")

    monkeypatch.setattr(
        LiteLLMGateway,
        "ainvoke_structured",
        AsyncMock(
            return_value=StructuredCompletionResult(
                parsed=IntentClassification(intent=intent, confidence=0.91, reason="Future phase"),
                provider="gemini",
                model="gemini/gemini-2.5-flash",
                fallback_used=False,
                token_usage=TokenUsage(10, 5, 15),
                duration_ms=12,
            )
        ),
    )
    chat_spy = AsyncMock()
    monkeypatch.setattr(LiteLLMGateway, "ainvoke_chat", chat_spy)

    res = await client.post(
        "/api/v1/agents/run",
        headers={"Authorization": f"Bearer {token}"},
        json={"message": "Handle future capability"},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["detected_intent"] == intent.value
    assert expected_fragment in body["final_response"]
    chat_spy.assert_not_called()


@pytest.mark.asyncio
async def test_agent_run_marks_limit_reached_as_failed_without_fabricating_usage(
    client: AsyncClient,
    db_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _override_ai_settings(client, agent_max_tool_calls=1, agent_max_steps=8)
    token = await _register_and_login(client, email="limitcheck@company.com")

    monkeypatch.setattr(
        LiteLLMGateway,
        "ainvoke_structured",
        AsyncMock(
            return_value=StructuredCompletionResult(
                parsed=IntentClassification(
                    intent=IntentType.GENERAL, confidence=0.9, reason="General."
                ),
                provider="gemini",
                model="gemini/gemini-2.5-flash",
                fallback_used=False,
                token_usage=TokenUsage(None, None, None),
                duration_ms=8,
            )
        ),
    )
    monkeypatch.setattr(
        LiteLLMGateway,
        "ainvoke_chat",
        AsyncMock(
            return_value=ChatCompletionResult(
                message=AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "id": "t1",
                            "name": "calculate",
                            "args": {"operation": "add", "a": 1, "b": 1},
                        },
                        {
                            "id": "t2",
                            "name": "calculate",
                            "args": {"operation": "add", "a": 2, "b": 2},
                        },
                    ],
                ),
                provider="gemini",
                model="gemini/gemini-2.5-flash",
                fallback_used=False,
                token_usage=TokenUsage(None, None, None),
                duration_ms=10,
            )
        ),
    )

    res = await client.post(
        "/api/v1/agents/run",
        headers={"Authorization": f"Bearer {token}"},
        json={"message": "Run two tools in one turn"},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["execution_status"] == "failed"
    assert "budget" in body["final_response"].lower() or "limit" in body["final_response"].lower()
    assert body["token_usage"]["total_tokens"] is None
    assert [t["status"] for t in body["tool_executions"]] == ["completed", "denied"]

    factory = async_sessionmaker(bind=db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        run_row = (await session.execute(select(AgentRun))).scalar_one()
        assert run_row.execution_status == "failed"
        assert run_row.safe_error_category == "max_tool_calls_exceeded"
        assert run_row.total_tokens is None
