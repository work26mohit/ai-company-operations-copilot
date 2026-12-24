"""Unit tests for Phase 3 LiteLLM gateway, tool registry, structured outputs, and LangGraph."""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock

import litellm
import pytest
from app.agents.graph import (
    build_copilot_graph,
    route_after_citation_validation,
    route_after_evidence_validation,
    route_after_generation,
    route_after_grounded_generation,
    route_after_retrieval,
    route_after_tools,
    route_after_validation,
    route_by_intent,
)
from app.agents.nodes import CopilotGraphNodes
from app.agents.schemas import AnswerStatus, IntentClassification, IntentType
from app.agents.state import AgentState
from app.core.config import Settings
from app.core.exceptions import ExternalServiceError, ExternalServicePermanentError
from app.core.runtime import configure_numerical_threads
from app.llm.gateway import (
    ChatCompletionResult,
    LiteLLMGateway,
    StructuredCompletionResult,
    StructuredOutputValidationError,
    TokenUsage,
    is_litellm_loaded,
    prewarm_litellm_runtime,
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
        "limit_reached": False,
        "error": None,
        "error_category": None,
        "step_count": 0,
        "tool_call_count": 0,
        "token_usage": {"input_tokens": None, "output_tokens": None, "total_tokens": None},
        "max_steps": 6,
        "max_tool_calls": 2,
        "max_input_chars": 200,
        "knowledge_query": None,
        "knowledge_rewrites_used": 0,
        "retrieval_mode": None,
        "retrieval_duration_ms": None,
        "retrieved_candidate_count": None,
        "evidence_items": [],
        "has_accessible_documents": None,
        "documents_processing_count": 0,
        "evidence_sufficient": False,
        "answer_status": None,
        "citation_ids": [],
        "citations": [],
        "generation_duration_ms": None,
        "citation_correction_used": False,
        "knowledge_status": None,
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
    monkeypatch.setattr(
        litellm,
        "supports_function_calling",
        lambda model: "gemini" in model,
    )
    with pytest.raises(ExternalServiceError):
        await gateway.ainvoke_chat([], tools=[{"name": "calculate"}])
    assert calls == ["primary"]

    # If primary model itself lacks required capabilities, fail permanently before calling.
    calls.clear()
    monkeypatch.setattr(litellm, "supports_function_calling", lambda *_, **__: False)
    with pytest.raises(ExternalServicePermanentError):
        await gateway.ainvoke_chat([], tools=[{"name": "calculate"}])
    assert calls == []


def test_build_chat_model_omits_only_unsupported_optional_temperature(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gateway = LiteLLMGateway(_make_settings(llm_temperature=0.35))
    monkeypatch.setattr(
        litellm,
        "get_supported_openai_params",
        lambda model: (
            ["max_tokens", "tools", "response_format"]
            if "3.5" in model
            else ["temperature", "max_tokens", "tools", "response_format"]
        ),
    )
    gem35 = gateway._build_chat_model(model_id="gemini/gemini-3.5-flash-lite", api_key="k")
    assert gem35.temperature is None
    assert gem35.max_tokens == 1024

    groq = gateway._build_chat_model(model_id="groq/openai/gpt-oss-20b", api_key="k")
    assert groq.temperature == pytest.approx(0.35)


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
    # First attempt fails parsing; bounded repair succeeds and tokens sum across both attempts
    fake = _FakeRunnable(
        [
            {
                "raw": AIMessage(
                    content="bad json",
                    usage_metadata={"input_tokens": 11, "output_tokens": 4, "total_tokens": 15},
                ),
                "parsed": None,
                "parsing_error": ValueError("bad"),
            },
            {
                "raw": AIMessage(
                    content="{}",
                    usage_metadata={"input_tokens": 20, "output_tokens": 7, "total_tokens": 27},
                ),
                "parsed": valid_intent,
                "parsing_error": None,
            },
        ]
    )
    monkeypatch.setattr(gateway, "_build_chat_model", lambda **_kw: fake)
    res = await gateway.ainvoke_structured([], schema=IntentClassification, max_repair_attempts=1)
    assert res.repaired is True
    assert isinstance(res.parsed, IntentClassification)
    assert res.parsed.intent == IntentType.GENERAL
    assert res.token_usage.input_tokens == 31
    assert res.token_usage.output_tokens == 11
    assert res.token_usage.total_tokens == 42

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
        route_by_intent(_base_state(intent=IntentType.KNOWLEDGE.value)) == "prepare_knowledge_query"
    )
    assert route_by_intent(_base_state(intent=IntentType.OPERATIONS.value)) == "operations_agent"
    assert route_by_intent(_base_state(intent=IntentType.RESEARCH.value)) == "initialize_research"
    assert (
        route_by_intent(_base_state(intent=IntentType.UNSUPPORTED.value))
        == "handle_unavailable_intent"
    )
    assert (
        route_after_retrieval(_base_state(has_accessible_documents=False, evidence_items=[]))
        == "handle_insufficient_evidence"
    )
    assert (
        route_after_retrieval(
            _base_state(has_accessible_documents=True, evidence_items=[{"evidence_id": "EV-1"}])
        )
        == "validate_retrieved_evidence"
    )
    assert (
        route_after_evidence_validation(_base_state(evidence_sufficient=True, step_count=4))
        == "generate_grounded_answer"
    )
    assert (
        route_after_grounded_generation(
            _base_state(answer_status=AnswerStatus.INSUFFICIENT_EVIDENCE.value)
        )
        == "handle_insufficient_evidence"
    )
    assert (
        route_after_grounded_generation(_base_state(answer_status=AnswerStatus.ANSWERED.value))
        == "validate_citations"
    )
    assert (
        route_after_citation_validation(_base_state(knowledge_status="citation_validation_failed"))
        == "handle_insufficient_evidence"
    )
    assert (
        route_after_citation_validation(_base_state(knowledge_status="grounded"))
        == "format_final_response"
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
        == "handle_execution_limit"
    )
    assert route_after_generation(_base_state(tool_calls=[])) == "format_final_response"

    assert route_after_tools(_base_state(step_count=6, max_steps=6)) == "handle_execution_limit"
    assert route_after_tools(_base_state(limit_reached=True, step_count=2, max_steps=6)) == (
        "handle_execution_limit"
    )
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
    assert final_state["limit_reached"] is True
    assert final_state["error_category"] == "max_tool_calls_exceeded"
    assert "budget" in str(final_state["final_response"]).lower()

    # Single-turn multi-tool batch cannot exceed max_tool_calls and terminates explicitly.
    multi_batch_msg = AIMessage(
        content="",
        tool_calls=[
            {"id": "b1", "name": "calculate", "args": {"operation": "add", "a": 1, "b": 1}},
            {"id": "b2", "name": "calculate", "args": {"operation": "add", "a": 2, "b": 2}},
            {"id": "b3", "name": "calculate", "args": {"operation": "add", "a": 3, "b": 3}},
        ],
    )
    gateway.ainvoke_chat = AsyncMock(  # type: ignore[method-assign]
        return_value=ChatCompletionResult(
            message=multi_batch_msg,
            provider="gemini",
            model="gemini/gemini-2.5-flash",
            fallback_used=False,
            token_usage=TokenUsage(None, None, None),
            duration_ms=5,
        )
    )
    batch_state = await graph.ainvoke(
        _base_state(user_input="Do 3 calculations", max_tool_calls=2, max_steps=10)
    )
    assert batch_state["tool_call_count"] == 2
    assert batch_state["limit_reached"] is True
    assert batch_state["error_category"] == "max_tool_calls_exceeded"
    assert [s["status"] for s in batch_state["tool_summaries"]] == [
        "completed",
        "completed",
        "denied",
    ]
    assert batch_state["token_usage"]["total_tokens"] == 15  # Only from classify_intent, no zeros

    # Test single node directly
    nodes = CopilotGraphNodes(gateway=gateway, tool_registry=registry)
    too_long = await nodes.validate_input(_base_state(user_input="x" * 205, max_input_chars=200))
    assert too_long["error_category"] == "input_too_long"


def test_runtime_threads_and_prewarm_helper(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OMP_NUM_THREADS", raising=False)
    monkeypatch.delenv("LITELLM_LOCAL_MODEL_COST_MAP", raising=False)
    configure_numerical_threads(1)
    import os

    assert os.environ["OMP_NUM_THREADS"] == "1"
    assert os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] == "True"
    assert prewarm_litellm_runtime() is True
    assert is_litellm_loaded() is True


@pytest.mark.asyncio
async def test_agent_service_concurrency_semaphore_caps_parallel_runs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import uuid
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    from app.schemas.agent import AgentRunRequest
    from app.services import agent_service as svc_mod
    from app.services.agent_service import AgentExecutionService

    settings = _make_settings(agent_max_concurrent_runs=2)
    fake_db = MagicMock()
    fake_db.commit = AsyncMock()
    service = AgentExecutionService(db=fake_db, settings=settings, gateway=LiteLLMGateway(settings))

    async def _assign_id_create_run(run: Any) -> Any:
        if run.id is None:
            run.id = uuid.uuid4()
        return run

    service._repo = MagicMock()
    service._repo.create_run = AsyncMock(side_effect=_assign_id_create_run)
    service._repo.finish_run = AsyncMock()

    active = 0
    max_active = 0

    class _FakeGraph:
        async def ainvoke(self, state: dict[str, Any], config: dict[str, Any]) -> dict[str, Any]:
            nonlocal active, max_active
            active += 1
            max_active = max(max_active, active)
            await asyncio.sleep(0.05)
            active -= 1
            return {
                **state,
                "intent": IntentType.GENERAL.value,
                "intent_confidence": 0.9,
                "provider_used": "gemini",
                "model_used": settings.llm_primary_model,
                "final_response": "ok",
                "tool_summaries": [],
                "token_usage": {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2},
            }

    monkeypatch.setattr(svc_mod, "build_copilot_graph", lambda **_kw: _FakeGraph())
    user = SimpleNamespace(id=uuid.uuid4(), role=UserRole.EMPLOYEE)

    results = await asyncio.gather(
        *[
            service.run_agent(user=user, payload=AgentRunRequest(message=f"hi {i}"))  # type: ignore[arg-type]
            for i in range(4)
        ]
    )
    assert len(results) == 4
    assert max_active == 2
