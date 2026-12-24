"""Integration tests for Phase 9 Stage 1 end-to-end tracing and error isolation."""

from __future__ import annotations

from typing import Any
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
from app.observability import LangfuseAdapter, ObservabilityTracer, SpanKind, SpanStatus
from httpx import AsyncClient
from langchain_core.messages import AIMessage
from pydantic import SecretStr
from tests.conftest import get_test_settings


async def _register_and_login(client: AsyncClient) -> str:
    reg = await client.post(
        "/api/v1/auth/register",
        json={
            "email": "obs_user@company.com",
            "full_name": "Obs Tester",
            "password": "Password123",
        },
    )
    assert reg.status_code == 201
    login = await client.post(
        "/api/v1/auth/login",
        json={"email": "obs_user@company.com", "password": "Password123"},
    )
    assert login.status_code == 200
    return str(login.json()["access_token"])


def _configure_settings(client: AsyncClient) -> Settings:
    base = get_test_settings().model_dump()
    base.update(
        {
            "gemini_api_key": SecretStr("dummy-gemini-key"),
            "groq_api_key": SecretStr("dummy-groq-key"),
            "llm_primary_model": "gemini/gemini-2.5-flash",
            "llm_fallback_model": "groq/llama-3.3-70b-versatile",
            "llm_fallback_enabled": True,
        }
    )
    test_settings = Settings(**base)
    client._transport.app.dependency_overrides[get_settings] = lambda: test_settings  # type: ignore[attr-defined]
    return test_settings


@pytest.mark.asyncio
async def test_agent_run_emits_correlated_span_tree_and_resists_langfuse_errors(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """HTTP /agents/run propagates X-Request-ID across workflow nodes/tools when Langfuse fails."""
    test_settings = _configure_settings(client)
    token = await _register_and_login(client)

    # Inject a failing Langfuse exporter onto the app's tracer
    class _CrashingLangfuse:
        def span(self, **_kwargs: Any) -> None:
            raise RuntimeError("langfuse ingest unavailable")

        def generation(self, **_kwargs: Any) -> None:
            raise RuntimeError("langfuse ingest unavailable")

        def flush(self) -> None:
            raise RuntimeError("langfuse flush unavailable")

    broken_adapter = LangfuseAdapter(
        test_settings.model_copy(
            update={
                "langfuse_enabled": True,
                "langfuse_public_key": "pk-test",
                "langfuse_secret_key": SecretStr("sk-test"),
            }
        ),
        client=_CrashingLangfuse(),
    )
    app_tracer = ObservabilityTracer(
        test_settings,
        langfuse_adapter=broken_adapter,
        emit_structured_logs=False,
    )
    client._transport.app.state.observability_tracer = app_tracer  # type: ignore[attr-defined]

    async def _fake_structured(*_args: Any, **_kwargs: Any) -> StructuredCompletionResult:
        return StructuredCompletionResult(
            parsed=IntentClassification(
                intent=IntentType.GENERAL,
                confidence=0.95,
                reason="math calculation",
            ),
            provider="gemini",
            model="gemini/gemini-2.5-flash",
            fallback_used=False,
            token_usage=TokenUsage(input_tokens=40, output_tokens=15, total_tokens=55),
            duration_ms=12,
        )

    chat_responses = [
        ChatCompletionResult(
            message=AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "calculate",
                        "args": {"operation": "multiply", "a": 6, "b": 7},
                        "id": "tc-1",
                    }
                ],
            ),
            provider="gemini",
            model="gemini/gemini-2.5-flash",
            fallback_used=False,
            token_usage=TokenUsage(input_tokens=50, output_tokens=20, total_tokens=70),
            duration_ms=18,
        ),
        ChatCompletionResult(
            message=AIMessage(content="The answer is 42."),
            provider="gemini",
            model="gemini/gemini-2.5-flash",
            fallback_used=False,
            token_usage=TokenUsage(input_tokens=60, output_tokens=12, total_tokens=72),
            duration_ms=14,
        ),
    ]

    monkeypatch.setattr(
        LiteLLMGateway, "ainvoke_structured", AsyncMock(side_effect=_fake_structured)
    )
    monkeypatch.setattr(
        LiteLLMGateway, "ainvoke_chat", AsyncMock(side_effect=chat_responses)
    )

    custom_req_id = "req-phase9-e2e-001"
    res = await client.post(
        "/api/v1/agents/run",
        headers={
            "Authorization": f"Bearer {token}",
            "X-Request-ID": custom_req_id,
        },
        json={"message": "What is 6 * 7?"},
    )
    assert res.status_code == 200
    assert res.headers.get("X-Request-ID") == custom_req_id
    body = res.json()
    assert body["execution_status"] == "completed"
    assert "42" in body["final_response"]

    await app_tracer.flush()

    spans = app_tracer.memory_sink.get_spans(trace_id=custom_req_id)
    assert len(spans) >= 5
    kinds = {s.kind for s in spans}
    assert SpanKind.HTTP_REQUEST in kinds
    assert SpanKind.AGENT_RUN in kinds
    assert SpanKind.WORKFLOW in kinds
    assert SpanKind.WORKFLOW_NODE in kinds
    assert SpanKind.TOOL_EXECUTION in kinds

    tool_span = next(s for s in spans if s.kind == SpanKind.TOOL_EXECUTION)
    assert tool_span.name == "tool.calculate"
    assert tool_span.tool_execution_id is not None
    assert tool_span.status == SpanStatus.OK
    assert tool_span.agent_run_id == body["run_id"]
    assert "dummy-gemini-key" not in str(spans)

    # Probe routes must not emit HTTP span noise
    health_res = await client.get("/api/v1/health", headers={"X-Request-ID": "probe-ignore"})
    assert health_res.status_code == 200
    assert app_tracer.memory_sink.get_spans(trace_id="probe-ignore") == []
