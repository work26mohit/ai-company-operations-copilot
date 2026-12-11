"""Unit tests for Phase 3 LiteLLM gateway, tool registry, structured outputs, and LangGraph."""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock

import litellm
import pytest
from app.agents.graph import (
    build_copilot_graph,
    route_after_generation,
    route_after_tools,
    route_after_validation,
    route_by_intent,
)
from app.agents.nodes import CopilotGraphNodes
from app.agents.schemas import IntentClassification, IntentType
from app.agents.state import AgentState
from app.core.config import Settings
from app.core.exceptions import ExternalServiceError, ExternalServicePermanentError
from app.llm.gateway import (
    ChatCompletionResult,
    LiteLLMGateway,
    StructuredCompletionResult,
    StructuredOutputValidationError,
    TokenUsage,
)
from app.models.user import UserRole
from app.tools.registry import ToolDefinition, ToolRegistry
from app.tools.safe_tools import build_phase3_tool_registry
from langchain_core.messages import AIMessage
from litellm import exceptions as litellm_exceptions
from pydantic import BaseModel, SecretStr


def _make_settings(**overrides: Any) -> Settings:
    defaults: dict[str, Any] = {
        "app_env": "test",
        "database_url": "postgresql+psycopg://copilot:testpass@postgres:5432/copilot_test",
        "redis_url": "redis://redis:6379/1",
        "jwt_secret_key": SecretStr("test-only-super-secret-jwt-key-minimum-32-chars-long"),
        "gemini_api_key": SecretStr("dummy-gemini-key"),
        "groq_api_key": SecretStr("dummy-groq-key"),
        "llm_primary_model": "gemini/gemini-2.5-flash",
        "llm_fallback_model": "groq/openai/gpt-oss-20b",
        "llm_max_retries": 1,
        "llm_fallback_enabled": True,
        "agent_max_steps": 6,
        "agent_max_tool_calls": 2,
        "agent_max_input_chars": 200,
    }
    defaults.update(overrides)
    return Settings(**defaults)


def _base_state(**overrides: Any) -> AgentState:
    state: AgentState = {
        "messages": [],
        "request_id": "req-1",
        "run_id": "run-1",
        "user_id": "user-1",
        "user_role": UserRole.EMPLOYEE.value,
        "user_input": "Hello",
        "intent": None,
        "intent_confidence": None,
        "intent_reason": None,
        "current_step": "init",
        "tool_calls": [],
        "tool_results": [],
        "tool_summaries": [],
        "final_response": None,
        "provider_used": None,
        "model_used": None,
        "fallback_used": False,
        "error": None,
        "error_category": None,
        "step_count": 0,
        "tool_call_count": 0,
        "token_usage": {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0},
        "max_steps": 6,
        "max_tool_calls": 2,
        "max_input_chars": 200,
    }
    state.update(overrides)  # type: ignore[typeddict-item]
    return state


class _FakeRunnable:
    def __init__(
        self, outcomes: list[Any], counter: list[str] | None = None, name: str = ""
    ) -> None:
        self._outcomes = outcomes
        self._idx = 0
        self._counter = counter
        self._name = name

    def bind_tools(self, _tools: Any) -> _FakeRunnable:
        return self

    def with_structured_output(self, *_args: Any, **_kwargs: Any) -> _FakeRunnable:
        return self

    async def ainvoke(self, _messages: Any) -> Any:
        if self._counter is not None:
            self._counter.append(self._name)
        item = self._outcomes[min(self._idx, len(self._outcomes) - 1)]
        self._idx += 1
        if isinstance(item, Exception):
            raise item
        return item


@pytest.mark.asyncio
async def test_gateway_missing_api_key_raises_permanent_error() -> None:
    gateway = LiteLLMGateway(_make_settings(gemini_api_key=None, groq_api_key=None))
    status = gateway.get_provider_status()
    assert status["primary_configured"] is False
    assert status["any_provider_configured"] is False

    with pytest.raises(ExternalServicePermanentError):
        await gateway.ainvoke_chat([])


@pytest.mark.asyncio
async def test_gateway_retries_transient_rate_limit_and_respects_retry_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    settings = _make_settings(llm_max_retries=1, llm_fallback_enabled=False)
    gateway = LiteLLMGateway(settings)

    calls: list[str] = []
    rate_err = litellm_exceptions.RateLimitError(
        message="429 retry in 0.1s",
        llm_provider="gemini",
        model="gemini/gemini-2.5-flash",
    )
    ok_msg = AIMessage(
        content="ok",
        usage_metadata={"input_tokens": 5, "output_tokens": 2, "total_tokens": 7},
    )
    fake = _FakeRunnable([rate_err, ok_msg], counter=calls, name="primary")
    monkeypatch.setattr(gateway, "_build_chat_model", lambda **_kw: fake)

    result = await gateway.ainvoke_chat([])
    assert calls == ["primary", "primary"]
    assert result.provider == "gemini"
    assert result.fallback_used is False
    assert result.token_usage.total_tokens == 7

    # Exhausted retries raise ExternalServiceError cleanly
    calls.clear()
    fake_fail = _FakeRunnable([rate_err, rate_err], counter=calls, name="primary")
    monkeypatch.setattr(gateway, "_build_chat_model", lambda **_kw: fake_fail)
    with pytest.raises(ExternalServiceError):
        await gateway.ainvoke_chat([])
    assert len(calls) == 2  # initial + 1 retry


@pytest.mark.asyncio
async def test_gateway_permanent_error_does_not_retry_or_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = _make_settings(llm_max_retries=3, llm_fallback_enabled=True)
    gateway = LiteLLMGateway(settings)
    calls: list[str] = []

    auth_err = litellm_exceptions.AuthenticationError(
        message="Invalid API key",
        llm_provider="gemini",
        model="gemini/gemini-2.5-flash",
    )
    fake = _FakeRunnable([auth_err], counter=calls, name="primary")
    monkeypatch.setattr(gateway, "_build_chat_model", lambda model_id, **_kw: fake)

    with pytest.raises(ExternalServicePermanentError):
        await gateway.ainvoke_chat([])
    assert calls == ["primary"]


@pytest.mark.asyncio
async def test_gateway_eligible_fallback_and_capability_guard(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    settings = _make_settings(llm_max_retries=0, llm_fallback_enabled=True)
    gateway = LiteLLMGateway(settings)

    calls: list[str] = []
    timeout_err = litellm_exceptions.Timeout(
        message="Timeout",
        model="gemini/gemini-2.5-flash",
        llm_provider="gemini",
    )
    primary_fake = _FakeRunnable([timeout_err], counter=calls, name="primary")
    fallback_fake = _FakeRunnable(
        [AIMessage(content="Fallback worked")],
        counter=calls,
        name="fallback",
    )

    monkeypatch.setattr(
        gateway,
        "_build_chat_model",
        lambda model_id, **_kw: primary_fake if "gemini" in model_id else fallback_fake,
    )
    monkeypatch.setattr(litellm, "supports_function_calling", lambda model: True)
    monkeypatch.setattr(litellm, "supports_response_schema", lambda model: True)

    res = await gateway.ainvoke_chat([], tools=[{"name": "calculate"}])
    assert res.fallback_used is True
    assert res.provider == "groq"
    assert res.model == "groq/openai/gpt-oss-20b"
    assert calls == ["primary", "fallback"]

    # If fallback model does NOT support tool calling, refuse fallback cleanly.
    calls.clear()
    monkeypatch.setattr(litellm, "supports_function_calling", lambda model: False)
    with pytest.raises(ExternalServiceError):
        await gateway.ainvoke_chat([], tools=[{"name": "calculate"}])
    assert calls == ["primary"]


@pytest.mark.asyncio
async def test_gateway_structured_output_validation_and_repair(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = _make_settings(llm_max_retries=0, llm_fallback_enabled=False)
    gateway = LiteLLMGateway(settings)

    valid_intent = IntentClassification(
        intent=IntentType.GENERAL,
        confidence=0.92,
        reason="General math query.",
    )
    # First attempt fails parsing; bounded repair succeeds
    fake = _FakeRunnable(
        [
            {
                "raw": AIMessage(content="bad json"),
                "parsed": None,
                "parsing_error": ValueError("bad"),
            },
            {"raw": AIMessage(content="{}"), "parsed": valid_intent, "parsing_error": None},
        ]
    )
    monkeypatch.setattr(gateway, "_build_chat_model", lambda **_kw: fake)
    res = await gateway.ainvoke_structured([], schema=IntentClassification, max_repair_attempts=1)
    assert res.repaired is True
    assert isinstance(res.parsed, IntentClassification)
    assert res.parsed.intent == IntentType.GENERAL

    # Repeated invalid responses fail with StructuredOutputValidationError
    fake_bad = _FakeRunnable(
        [
            {"raw": AIMessage(content="bad"), "parsed": {"intent": "bogus"}, "parsing_error": None},
            {
                "raw": AIMessage(content="still bad"),
                "parsed": {"intent": "bogus"},
                "parsing_error": None,
            },
        ]
    )
    monkeypatch.setattr(gateway, "_build_chat_model", lambda **_kw: fake_bad)
    with pytest.raises(StructuredOutputValidationError):
        await gateway.ainvoke_structured([], schema=IntentClassification, max_repair_attempts=1)


def test_graph_conditional_routing_functions() -> None:
    assert route_after_validation(_base_state(error="bad")) == "handle_error"
    assert route_after_validation(_base_state(error=None)) == "classify_intent"

    assert route_by_intent(_base_state(intent=IntentType.GENERAL.value)) == "generate_response"
    assert (
        route_by_intent(_base_state(intent=IntentType.KNOWLEDGE.value))
        == "handle_unavailable_intent"
    )
    assert (
        route_by_intent(_base_state(intent=IntentType.OPERATIONS.value))
        == "handle_unavailable_intent"
    )

    assert (
        route_after_generation(
            _base_state(tool_calls=[{"name": "calculate"}], tool_call_count=0, max_tool_calls=2)
        )
        == "execute_tools"
    )
    assert (
        route_after_generation(
            _base_state(tool_calls=[{"name": "calculate"}], tool_call_count=2, max_tool_calls=2)
        )
        == "format_final_response"
    )
    assert route_after_generation(_base_state(tool_calls=[])) == "format_final_response"

    assert route_after_tools(_base_state(step_count=6, max_steps=6)) == "format_final_response"
    assert route_after_tools(_base_state(step_count=2, max_steps=6)) == "generate_response"


@pytest.mark.asyncio
async def test_tool_registry_validation_rbac_unknown_and_timeout() -> None:
    registry = build_phase3_tool_registry()

    ok = await registry.execute_tool(
        tool_name="calculate",
        raw_arguments={"operation": "multiply", "a": 6, "b": 7},
        user_role=UserRole.EMPLOYEE,
    )
    assert ok.status == "completed"
    assert '"result":42.0' in ok.output_json

    unknown = await registry.execute_tool(
        tool_name="drop_database",
        raw_arguments={},
        user_role=UserRole.ADMIN,
    )
    assert unknown.status == "denied"
    assert unknown.safe_error_category == "unknown_tool"

    bad_args = await registry.execute_tool(
        tool_name="calculate",
        raw_arguments={"operation": "eval", "a": 1, "b": 2},
        user_role=UserRole.EMPLOYEE,
    )
    assert bad_args.status == "failed"
    assert bad_args.safe_error_category == "invalid_tool_arguments"

    div_zero = await registry.execute_tool(
        tool_name="calculate",
        raw_arguments={"operation": "divide", "a": 5, "b": 0},
        user_role=UserRole.EMPLOYEE,
    )
    assert div_zero.status == "failed"
    assert div_zero.safe_error_category == "tool_domain_error"

    # RBAC + Timeout checks on custom registered tools
    class _EmptyIn(BaseModel):
        pass

    class _EmptyOut(BaseModel):
        ok: bool

    async def _slow_handler(_args: BaseModel) -> _EmptyOut:
        await asyncio.sleep(0.25)
        return _EmptyOut(ok=True)

    custom = ToolRegistry()
    custom.register(
        ToolDefinition(
            name="admin_slow_tool",
            description="Admin-only slow tool",
            input_schema=_EmptyIn,
            output_schema=_EmptyOut,
            required_permission="admin:read",
            allowed_roles=frozenset({UserRole.ADMIN}),
            handler=_slow_handler,
            timeout_seconds=0.05,
        )
    )
    denied = await custom.execute_tool(
        tool_name="admin_slow_tool",
        raw_arguments={},
        user_role=UserRole.EMPLOYEE,
    )
    assert denied.status == "denied"
    assert denied.safe_error_category == "permission_denied"

    timed_out = await custom.execute_tool(
        tool_name="admin_slow_tool",
        raw_arguments={},
        user_role=UserRole.ADMIN,
    )
    assert timed_out.status == "timed_out"
    assert timed_out.safe_error_category == "tool_timeout"


@pytest.mark.asyncio
async def test_graph_enforces_max_tool_calls_and_node_isolation() -> None:
    gateway = LiteLLMGateway(_make_settings())
    registry = build_phase3_tool_registry()

    gateway.ainvoke_structured = AsyncMock(  # type: ignore[method-assign]
        return_value=StructuredCompletionResult(
            parsed=IntentClassification(
                intent=IntentType.GENERAL, confidence=0.95, reason="General."
            ),
            provider="gemini",
            model="gemini/gemini-2.5-flash",
            fallback_used=False,
            token_usage=TokenUsage(10, 5, 15),
            duration_ms=10,
        )
    )
    # Model tries to loop forever requesting calculate repeatedly.
    looping_msg = AIMessage(
        content="",
        tool_calls=[
            {"id": "c1", "name": "calculate", "args": {"operation": "add", "a": 1, "b": 2}}
        ],
        usage_metadata={"input_tokens": 5, "output_tokens": 5, "total_tokens": 10},
    )
    gateway.ainvoke_chat = AsyncMock(  # type: ignore[method-assign]
        return_value=ChatCompletionResult(
            message=looping_msg,
            provider="gemini",
            model="gemini/gemini-2.5-flash",
            fallback_used=False,
            token_usage=TokenUsage(5, 5, 10),
            duration_ms=10,
        )
    )

    graph = build_copilot_graph(gateway=gateway, tool_registry=registry)
    final_state = await graph.ainvoke(
        _base_state(user_input="Add 1 + 2", max_tool_calls=2, max_steps=10)
    )
    assert final_state["tool_call_count"] == 2
    assert len(final_state["tool_summaries"]) == 2
    assert final_state["final_response"] is not None

    # Test single node directly
    nodes = CopilotGraphNodes(gateway=gateway, tool_registry=registry)
    too_long = await nodes.validate_input(_base_state(user_input="x" * 205, max_input_chars=200))
    assert too_long["error_category"] == "input_too_long"
