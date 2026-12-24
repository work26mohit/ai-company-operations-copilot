"""Phase 6.1 unit tests for deadline-aware retries, fallback, and coroutine cleanup."""

from __future__ import annotations

import asyncio
import contextvars
import gc
import importlib
import time
import warnings
from typing import Any
from unittest.mock import AsyncMock

import litellm
import pytest
from app.agents.schemas import IntentClassification, IntentType
from app.core.config import Settings
from app.core.exceptions import ExternalServiceError
from app.llm.gateway import LiteLLMGateway, _load_litellm
from langchain_core.messages import AIMessage, HumanMessage
from litellm import exceptions as litellm_exceptions
from pydantic import SecretStr


def _make_settings(**overrides: Any) -> Settings:
    defaults: dict[str, Any] = {
        "app_env": "test",
        "database_url": "postgresql+psycopg://copilot:testpass@postgres:5432/copilot_test",
        "redis_url": "redis://redis:6379/1",
        "jwt_secret_key": SecretStr("test-only-super-secret-jwt-key-minimum-32-chars-long"),
        "gemini_api_key": SecretStr("dummy-gemini-key"),
        "groq_api_key": SecretStr("dummy-groq-key"),
        "llm_primary_model": "gemini/gemini-3.5-flash-lite",
        "llm_fallback_model": "groq/openai/gpt-oss-20b",
        "llm_request_timeout_seconds": 45,
        "llm_max_retries": 2,
        "llm_fallback_enabled": True,
    }
    defaults.update(overrides)
    return Settings(**defaults)


class _RecordingRunnable:
    def __init__(self, handler: Any) -> None:
        self._handler = handler

    def bind_tools(self, _tools: Any) -> _RecordingRunnable:
        return self

    def with_structured_output(self, *_args: Any, **_kwargs: Any) -> _RecordingRunnable:
        return self

    async def ainvoke(self, messages: Any) -> Any:
        return await self._handler(messages)


@pytest.mark.asyncio
async def test_primary_succeeds_and_deadline_propagates_request_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gateway = LiteLLMGateway(_make_settings(llm_request_timeout_seconds=45))
    seen_timeouts: list[float | None] = []

    def _build(*, model_id: str, request_timeout: float | None = None, **_kw: Any) -> Any:
        seen_timeouts.append(request_timeout)

        async def _ok(_msgs: Any) -> AIMessage:
            return AIMessage(
                content="Hello!",
                usage_metadata={"input_tokens": 5, "output_tokens": 2, "total_tokens": 7},
            )

        return _RecordingRunnable(_ok)

    monkeypatch.setattr(gateway, "_build_chat_model", _build)
    monkeypatch.setattr(litellm, "supports_function_calling", lambda model: True)
    monkeypatch.setattr(litellm, "supports_response_schema", lambda model: True)

    # Even with 45s config, primary cap is <=15s when fallback is active and tightens to deadline
    res1 = await gateway.ainvoke_chat(
        [HumanMessage(content="Hello")],
        deadline_monotonic=time.monotonic() + 56.0,
    )
    assert res1.provider == "gemini"
    assert res1.fallback_used is False
    assert seen_timeouts[0] is not None and seen_timeouts[0] <= 15.0

    # When only 12s remain (7s fallback reserve leaves ~5s primary budget), timeout shrinks further
    res2 = await gateway.ainvoke_chat(
        [HumanMessage(content="Second call")],
        deadline_monotonic=time.monotonic() + 12.0,
    )
    assert res2.provider == "gemini"
    assert seen_timeouts[1] is not None and seen_timeouts[1] < 8.0


@pytest.mark.asyncio
async def test_primary_timeout_triggers_prompt_fallback_without_sleep(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sleep_mock = AsyncMock()
    monkeypatch.setattr(asyncio, "sleep", sleep_mock)
    gateway = LiteLLMGateway(_make_settings(llm_request_timeout_seconds=45, llm_max_retries=2))

    calls: list[tuple[str, float | None]] = []

    def _build(*, model_id: str, request_timeout: float | None = None, **_kw: Any) -> Any:
        async def _run(_msgs: Any) -> AIMessage:
            calls.append((model_id, request_timeout))
            if "gemini" in model_id:
                raise litellm_exceptions.Timeout(
                    message="Timed out",
                    model=model_id,
                    llm_provider="gemini",
                )
            return AIMessage(content="Groq fallback hello!")

        return _RecordingRunnable(_run)

    monkeypatch.setattr(gateway, "_build_chat_model", _build)
    monkeypatch.setattr(litellm, "supports_function_calling", lambda model: True)
    monkeypatch.setattr(litellm, "supports_response_schema", lambda model: True)

    res = await gateway.ainvoke_chat(
        [HumanMessage(content="Hello")],
        deadline_monotonic=time.monotonic() + 56.0,
    )
    assert res.fallback_used is True
    assert res.provider == "groq"
    assert res.primary_error_category == "timeout"
    assert [c[0] for c in calls] == [
        "gemini/gemini-3.5-flash-lite",
        "groq/openai/gpt-oss-20b",
    ]
    assert sleep_mock.await_count == 0


@pytest.mark.asyncio
async def test_provider_unavailable_retries_within_budget_then_falls_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sleep_mock = AsyncMock()
    monkeypatch.setattr(asyncio, "sleep", sleep_mock)
    gateway = LiteLLMGateway(_make_settings(llm_max_retries=1, llm_fallback_enabled=True))
    calls: list[str] = []

    def _build(*, model_id: str, **_kw: Any) -> Any:
        async def _run(_msgs: Any) -> AIMessage:
            calls.append(model_id)
            if "gemini" in model_id:
                raise litellm_exceptions.ServiceUnavailableError(
                    message="503",
                    model=model_id,
                    llm_provider="gemini",
                )
            return AIMessage(content="Recovered on Groq")

        return _RecordingRunnable(_run)

    monkeypatch.setattr(gateway, "_build_chat_model", _build)
    res = await gateway.ainvoke_chat(
        [HumanMessage(content="Explain workflows")],
        deadline_monotonic=time.monotonic() + 45.0,
    )
    assert res.fallback_used is True
    assert res.provider == "groq"
    assert res.primary_error_category == "provider_unavailable"
    assert calls == [
        "gemini/gemini-3.5-flash-lite",
        "gemini/gemini-3.5-flash-lite",
        "groq/openai/gpt-oss-20b",
    ]
    assert sleep_mock.await_count == 1


@pytest.mark.asyncio
async def test_retry_budget_exhaustion_and_both_providers_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sleep_mock = AsyncMock()
    monkeypatch.setattr(asyncio, "sleep", sleep_mock)
    # Tight budget (~4s) with fallback disabled -> must NOT sleep & must raise cleanly
    gateway = LiteLLMGateway(_make_settings(llm_max_retries=3, llm_fallback_enabled=False))
    calls: list[str] = []

    def _build(*, model_id: str, **_kw: Any) -> Any:
        async def _run(_msgs: Any) -> AIMessage:
            calls.append(model_id)
            raise litellm_exceptions.ServiceUnavailableError(
                message="503", model=model_id, llm_provider="gemini"
            )

        return _RecordingRunnable(_run)

    monkeypatch.setattr(gateway, "_build_chat_model", _build)
    with pytest.raises(ExternalServiceError):
        await gateway.ainvoke_chat(
            [HumanMessage(content="Hello")],
            deadline_monotonic=time.monotonic() + 3.5,
        )
    assert len(calls) == 1
    assert sleep_mock.await_count == 0

    # Both primary and fallback unavailable -> controlled ExternalServiceError
    both_gw = LiteLLMGateway(_make_settings(llm_max_retries=0, llm_fallback_enabled=True))
    both_calls: list[str] = []

    def _build_both(*, model_id: str, **_kw: Any) -> Any:
        async def _run(_msgs: Any) -> AIMessage:
            both_calls.append(model_id)
            raise litellm_exceptions.ServiceUnavailableError(
                message="down", model=model_id, llm_provider="provider"
            )

        return _RecordingRunnable(_run)

    monkeypatch.setattr(both_gw, "_build_chat_model", _build_both)
    monkeypatch.setattr(litellm, "supports_function_calling", lambda model: True)
    with pytest.raises(ExternalServiceError):
        await both_gw.ainvoke_chat(
            [HumanMessage(content="Hello")],
            deadline_monotonic=time.monotonic() + 30.0,
        )
    assert both_calls == [
        "gemini/gemini-3.5-flash-lite",
        "groq/openai/gpt-oss-20b",
    ]


@pytest.mark.asyncio
async def test_structured_output_and_tool_calling_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    gateway = LiteLLMGateway(_make_settings(llm_max_retries=0, llm_fallback_enabled=True))

    def _build_struct(*, model_id: str, **_kw: Any) -> Any:
        async def _run(_msgs: Any) -> Any:
            if "gemini" in model_id:
                raise litellm_exceptions.Timeout(
                    message="slow", model=model_id, llm_provider="gemini"
                )
            return {
                "raw": AIMessage(
                    content="{}",
                    usage_metadata={"input_tokens": 12, "output_tokens": 5, "total_tokens": 17},
                ),
                "parsed": IntentClassification(
                    intent=IntentType.GENERAL, confidence=0.95, reason="fallback structured"
                ),
                "parsing_error": None,
            }

        return _RecordingRunnable(_run)

    monkeypatch.setattr(gateway, "_build_chat_model", _build_struct)
    monkeypatch.setattr(litellm, "supports_function_calling", lambda model: True)
    monkeypatch.setattr(litellm, "supports_response_schema", lambda model: True)

    struct_res = await gateway.ainvoke_structured(
        [HumanMessage(content="Hello")],
        schema=IntentClassification,
        deadline_monotonic=time.monotonic() + 50.0,
    )
    assert struct_res.fallback_used is True
    assert struct_res.provider == "groq"
    assert struct_res.parsed.intent == IntentType.GENERAL  # type: ignore[attr-defined]

    def _build_tools(*, model_id: str, **_kw: Any) -> Any:
        async def _run(_msgs: Any) -> AIMessage:
            if "gemini" in model_id:
                raise litellm_exceptions.ServiceUnavailableError(
                    message="503", model=model_id, llm_provider="gemini"
                )
            return AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "call_1",
                        "name": "calculate",
                        "args": {"operation": "multiply", "a": 145, "b": 24},
                    }
                ],
            )

        return _RecordingRunnable(_run)

    monkeypatch.setattr(gateway, "_build_chat_model", _build_tools)
    tool_res = await gateway.ainvoke_chat(
        [HumanMessage(content="Calculate 145 * 24")],
        tools=[{"name": "calculate"}],
        deadline_monotonic=time.monotonic() + 50.0,
    )
    assert tool_res.fallback_used is True
    assert tool_res.provider == "groq"
    assert len(tool_res.message.tool_calls or []) == 1


@pytest.mark.asyncio
async def test_cancellation_closes_unawaited_litellm_coroutine_without_warning(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify cancelling an executor-backed completion leaves zero unawaited coroutine warnings."""
    _load_litellm()
    litellm_main: Any = importlib.import_module("litellm.main")

    async def _simulated_vertex_async_completion() -> str:
        await asyncio.sleep(0)
        return "never reached"

    def _slow_sync_returning_coro(*_args: Any, **_kwargs: Any) -> Any:
        time.sleep(0.15)
        return _simulated_vertex_async_completion()

    # Replace underlying completion and re-install cancel guard cleanly for deterministic test
    monkeypatch.setattr(litellm_main, "completion", _slow_sync_returning_coro)
    from app.llm import gateway as gw_mod

    gw_mod._install_cancel_cleanup_wrapper()

    gateway = LiteLLMGateway(_make_settings(llm_max_retries=0, llm_fallback_enabled=False))

    def _build(*, model_id: str, **_kw: Any) -> Any:
        async def _run(_msgs: Any) -> AIMessage:
            loop = asyncio.get_running_loop()
            ctx = contextvars.copy_context()
            coro = await loop.run_in_executor(None, ctx.run, lambda: litellm_main.completion())
            if coro is not None:
                await coro
            return AIMessage(content="ok")

        return _RecordingRunnable(_run)

    monkeypatch.setattr(gateway, "_build_chat_model", _build)

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", RuntimeWarning)
        task = asyncio.create_task(gateway.ainvoke_chat([HumanMessage(content="Hello")]))
        await asyncio.sleep(0.03)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        # Allow the worker thread to finish returning the coroutine after cancellation
        await asyncio.sleep(0.22)
        gc.collect()

    unawaited = [
        w
        for w in caught
        if issubclass(w.category, RuntimeWarning) and "was never awaited" in str(w.message)
    ]
    assert unawaited == []


@pytest.mark.asyncio
async def test_cancellation_cancels_inner_invoke_task_without_leaking_followup_work(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cancelling an active LLM call must cancel its inner invoke_task so no late call runs."""
    gateway = LiteLLMGateway(_make_settings(llm_max_retries=0, llm_fallback_enabled=False))
    completed_after_sleep = False

    def _build(*, model_id: str, **_kw: Any) -> Any:
        async def _slow_async(_msgs: Any) -> AIMessage:
            nonlocal completed_after_sleep
            await asyncio.sleep(0.25)
            completed_after_sleep = True
            return AIMessage(content="should be cancelled")

        return _RecordingRunnable(_slow_async)

    monkeypatch.setattr(gateway, "_build_chat_model", _build)

    task = asyncio.create_task(gateway.ainvoke_chat([HumanMessage(content="Hello")]))
    await asyncio.sleep(0.03)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.sleep(0.3)
    assert completed_after_sleep is False
