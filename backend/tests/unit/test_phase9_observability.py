"""Stage 1 unit tests for Phase 9 observability, gateway telemetry, and checkpoints."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any
from unittest.mock import patch

import pytest
from app.agents.research.schemas import ResearchReportOutput, ResearchReportStatus
from app.core.config import Settings
from app.core.exceptions import ExternalServiceError
from app.core.logging import JsonLogFormatter
from app.llm.gateway import LiteLLMGateway, TokenUsage
from app.observability import (
    BoundedMemoryTelemetrySink,
    LangfuseAdapter,
    LLMInvocationStatus,
    ObservabilityTracer,
    SpanKind,
    SpanRecord,
    SpanStatus,
    TelemetryUsageSource,
    estimate_llm_cost_usd,
    get_current_trace_snapshot,
)
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from pydantic import BaseModel, SecretStr


def _make_settings(**overrides: Any) -> Settings:
    base: dict[str, Any] = {
        "app_env": "test",
        "database_url": "postgresql+asyncpg://test:test@localhost:5432/copilot_test",
        "redis_url": "redis://localhost:6379/1",
        "redis_key_prefix": "copilot_test",
        "jwt_secret_key": "test-secret-key-with-at-least-32-characters-long",
        "gemini_api_key": SecretStr("dummy-gemini-test-key"),
        "groq_api_key": SecretStr("dummy-groq-test-key"),
        "llm_primary_model": "gemini/gemini-2.5-flash",
        "llm_fallback_model": "groq/llama-3.3-70b-versatile",
        "llm_fallback_enabled": True,
        "llm_max_retries": 1,
        "llm_request_timeout_seconds": 5.0,
        "observability_enabled": True,
        "observability_max_buffer_events": 100,
        "langfuse_enabled": False,
        "langfuse_include_text_payloads": False,
    }
    base.update(overrides)
    return Settings(**base)


def test_trace_span_hierarchy_and_correlation_reuse() -> None:
    """Verify nested spans reuse upstream request/run IDs and preserve parent linkage."""
    settings = _make_settings()
    tracer = ObservabilityTracer(settings, emit_structured_logs=False)

    with tracer.start_span(
        "http.POST",
        kind=SpanKind.HTTP_REQUEST,
        trace_id="req-stable-123",
    ) as http_scope:
        with tracer.start_span(
            "agent.run",
            kind=SpanKind.AGENT_RUN,
            agent_run_id="run-abc",
            user_id="user-1",
        ) as agent_scope:
            with tracer.start_span(
                "node.retrieve_knowledge_evidence",
                kind=SpanKind.WORKFLOW_NODE,
            ) as node_scope:
                snap = get_current_trace_snapshot()
                assert snap.trace_id == "req-stable-123"
                assert snap.span_id == node_scope.snapshot.span_id
                assert snap.parent_span_id == agent_scope.snapshot.span_id
                assert snap.agent_run_id == "run-abc"

    # ContextVars must be cleanly restored outside spans
    outside = get_current_trace_snapshot()
    assert outside.trace_id is None
    assert outside.span_id is None

    spans = tracer.memory_sink.get_spans()
    assert len(spans) == 3
    by_name = {s.name: s for s in spans}
    assert by_name["agent.run"].parent_span_id == http_scope.snapshot.span_id
    assert (
        by_name["node.retrieve_knowledge_evidence"].parent_span_id == agent_scope.snapshot.span_id
    )
    assert all(s.trace_id == "req-stable-123" for s in spans)


@pytest.mark.asyncio
async def test_async_context_propagation_across_concurrent_tasks() -> None:
    """Verify concurrent async tasks inherit their own trace_id/span_id without bleed."""
    settings = _make_settings()
    tracer = ObservabilityTracer(settings, emit_structured_logs=False)

    async def _run_branch(branch_trace_id: str, delay_s: float) -> str | None:
        with tracer.start_span("agent.run", kind=SpanKind.AGENT_RUN, trace_id=branch_trace_id):
            async def _child() -> str | None:
                await asyncio.sleep(delay_s)
                with tracer.start_span("tool.lookup", kind=SpanKind.TOOL_EXECUTION):
                    return get_current_trace_snapshot().trace_id

            task = asyncio.create_task(_child())
            return await task

    t1, t2 = await asyncio.gather(
        _run_branch("trace-branch-1", 0.02),
        _run_branch("trace-branch-2", 0.01),
    )
    assert t1 == "trace-branch-1"
    assert t2 == "trace-branch-2"
    spans = tracer.memory_sink.get_spans()
    assert {s.trace_id for s in spans} == {"trace-branch-1", "trace-branch-2"}


@pytest.mark.asyncio
async def test_provider_retry_and_fallback_prevent_double_counting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Failed/retried attempts never double-count tokens; only succeeded attempt counts."""
    settings = _make_settings(llm_max_retries=1)
    tracer = ObservabilityTracer(settings, emit_structured_logs=False)
    gateway = LiteLLMGateway(settings, tracer=tracer)
    monkeypatch.setattr("app.llm.gateway.is_litellm_loaded", lambda: True)

    from litellm import exceptions as litellm_exceptions

    call_sequence: list[str] = []

    class _FakeRunnable:
        def __init__(self, model_id: str) -> None:
            self._model_id = model_id

        async def ainvoke(self, _messages: list[Any]) -> AIMessage:
            call_sequence.append(self._model_id)
            if self._model_id == "gemini/gemini-2.5-flash":
                raise litellm_exceptions.RateLimitError(
                    message="429 rate limited",
                    llm_provider="gemini",
                    model=self._model_id,
                )
            return AIMessage(
                content="Fallback answer",
                usage_metadata={"input_tokens": 120, "output_tokens": 30, "total_tokens": 150},
            )

    monkeypatch.setattr(gateway, "_build_chat_model", lambda **kw: _FakeRunnable(kw["model_id"]))
    monkeypatch.setattr("asyncio.sleep", _noop_sleep)

    with tracer.start_span("agent.run", kind=SpanKind.AGENT_RUN, trace_id="trace-fb-1"):
        res = await gateway.ainvoke_chat(
            [HumanMessage(content="Hello")],
            run_id="run-fb-1",
        )

    assert res.fallback_used is True
    assert res.provider == "groq"
    assert res.token_usage == TokenUsage(input_tokens=120, output_tokens=30, total_tokens=150)

    events = tracer.memory_sink.get_llm_events(trace_id="trace-fb-1")
    # 2 primary attempts (attempt 1 + retry attempt 2) + 1 fallback succeeded attempt
    assert len(events) == 3
    primary_events = [e for e in events if not e.is_fallback]
    assert [e.attempt_number for e in primary_events] == [1, 2]
    assert [e.is_retry for e in primary_events] == [False, True]
    assert all(e.status == LLMInvocationStatus.RATE_LIMITED for e in primary_events)
    assert all(e.counts_toward_totals is False for e in primary_events)
    assert all(e.total_tokens is None and e.estimated_cost_usd is None for e in primary_events)

    fb_event = next(e for e in events if e.is_fallback)
    assert fb_event.status == LLMInvocationStatus.SUCCEEDED
    assert fb_event.counts_toward_totals is True
    assert fb_event.input_tokens == 120
    assert fb_event.output_tokens == 30
    assert fb_event.total_tokens == 150
    assert fb_event.usage_source == TelemetryUsageSource.PROVIDER_REPORTED
    assert fb_event.estimated_cost_usd == estimate_llm_cost_usd(
        model="groq/llama-3.3-70b-versatile",
        input_tokens=120,
        output_tokens=30,
    )
    # Exactly one record counts toward totals (150 total, not 300 or 450)
    assert sum(e.total_tokens or 0 for e in events if e.counts_toward_totals) == 150


@pytest.mark.asyncio
async def test_missing_token_usage_is_null_not_zero(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Unavailable provider usage must be None and TelemetryUsageSource.UNAVAILABLE, never 0."""
    settings = _make_settings(llm_max_retries=0)
    tracer = ObservabilityTracer(settings, emit_structured_logs=False)
    gateway = LiteLLMGateway(settings, tracer=tracer)
    monkeypatch.setattr("app.llm.gateway.is_litellm_loaded", lambda: True)

    class _NoUsageRunnable:
        async def ainvoke(self, _messages: list[Any]) -> AIMessage:
            return AIMessage(content="Answer without usage metadata")

    monkeypatch.setattr(gateway, "_build_chat_model", lambda **_kw: _NoUsageRunnable())

    res = await gateway.ainvoke_chat([HumanMessage(content="Ping")], run_id="run-nousage")
    assert res.token_usage == TokenUsage(input_tokens=None, output_tokens=None, total_tokens=None)

    events = tracer.memory_sink.get_llm_events()
    assert len(events) == 1
    ev = events[0]
    assert ev.status == LLMInvocationStatus.SUCCEEDED
    assert ev.input_tokens is None
    assert ev.output_tokens is None
    assert ev.total_tokens is None
    assert ev.estimated_cost_usd is None
    assert ev.usage_source == TelemetryUsageSource.UNAVAILABLE


@pytest.mark.asyncio
async def test_cancelled_and_abandoned_llm_attempts_recorded_accurately(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cancelled tasks record CANCELLED; bounded timeouts record TIMEOUT + ABANDONED."""
    settings = _make_settings(llm_max_retries=0, llm_fallback_enabled=False)
    tracer = ObservabilityTracer(settings, emit_structured_logs=False)
    gateway = LiteLLMGateway(settings, tracer=tracer)
    monkeypatch.setattr("app.llm.gateway.is_litellm_loaded", lambda: True)

    # 1) External cancellation must record CANCELLED (never SUCCEEDED)
    started_evt = asyncio.Event()

    class _SlowCancelRunnable:
        async def ainvoke(self, _messages: list[Any]) -> AIMessage:
            started_evt.set()
            await asyncio.sleep(5.0)
            return AIMessage(content="never")

    monkeypatch.setattr(gateway, "_build_chat_model", lambda **_kw: _SlowCancelRunnable())

    async def _invoke_and_cancel() -> None:
        task = asyncio.create_task(
            gateway.ainvoke_chat([HumanMessage(content="Cancel me")], run_id="run-cancel")
        )
        await started_evt.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    with tracer.start_span("agent.run", kind=SpanKind.AGENT_RUN, trace_id="trace-cancel"):
        await _invoke_and_cancel()

    cancel_events = tracer.memory_sink.get_llm_events(trace_id="trace-cancel")
    assert len(cancel_events) == 1
    assert cancel_events[0].status == LLMInvocationStatus.CANCELLED
    assert cancel_events[0].error_category == "cancelled"
    assert cancel_events[0].counts_toward_totals is False

    # 2) Uninterruptible background hang past bounded wait triggers TIMEOUT + ABANDONED drain
    release_hung = asyncio.Event()

    class _HungUninterruptibleRunnable:
        async def ainvoke(self, _messages: list[Any]) -> AIMessage:
            try:
                await asyncio.sleep(10.0)
            except asyncio.CancelledError:
                # Ignore first cancel briefly to simulate blocked executor work
                await release_hung.wait()
            return AIMessage(content="late")

    monkeypatch.setattr(gateway, "_build_chat_model", lambda **_kw: _HungUninterruptibleRunnable())
    orig_wait = asyncio.wait

    async def _fast_wait(
        fs: Any,
        *,
        timeout: float | None = None,  # noqa: ASYNC109
    ) -> tuple[Any, Any]:
        # Force the bounded-wait check to fire rapidly in unit test without 4s sleep
        fast_timeout = 0.02 if timeout is not None and timeout >= 0.4 else timeout
        return await orig_wait(fs, timeout=fast_timeout)

    monkeypatch.setattr("app.llm.gateway.asyncio.wait", _fast_wait)

    with (
        tracer.start_span("agent.run", kind=SpanKind.AGENT_RUN, trace_id="trace-abandoned"),
        pytest.raises(ExternalServiceError),
    ):
        await gateway.ainvoke_chat(
            [HumanMessage(content="Timeout me")],
            run_id="run-abandoned",
            attempt_timeout_seconds=1.0,
        )

    release_hung.set()
    await asyncio.sleep(0.05)

    abandoned_events = tracer.memory_sink.get_llm_events(trace_id="trace-abandoned")
    statuses = [e.status for e in abandoned_events]
    assert LLMInvocationStatus.TIMEOUT in statuses
    assert LLMInvocationStatus.ABANDONED in statuses
    assert all(e.counts_toward_totals is False for e in abandoned_events)
    abandoned_ev = next(e for e in abandoned_events if e.status == LLMInvocationStatus.ABANDONED)
    assert abandoned_ev.abandoned_executor_thread is True


def test_logging_preserves_numeric_tokens_and_redacts_secrets() -> None:
    """Numeric total_tokens must survive JsonLogFormatter while JWTs/auth tokens remain redacted."""
    formatter = JsonLogFormatter()
    record = logging.LogRecord(
        name="app.services.agent_service",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="Execution completed",
        args=(),
        exc_info=None,
    )
    record.total_tokens = 420
    record.input_tokens = 300
    record.output_tokens = 120
    record.access_token = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.secret"  # noqa: S105
    record.authorization = "Bearer topsecretvalue123456"
    record.api_key = "AIzaSyDummyKeyValue123456789012345"
    record.error_detail = (
        "Upstream failed with Bearer abcdefghij12345 and AIzaSyDummyKeyValue123456789012345"
    )

    parsed = json.loads(formatter.format(record))
    assert parsed["total_tokens"] == 420
    assert parsed["input_tokens"] == 300
    assert parsed["output_tokens"] == 120
    assert parsed["access_token"] == "[REDACTED]"
    assert parsed["authorization"] == "[REDACTED]"
    assert parsed["api_key"] == "[REDACTED]"
    assert "topsecretvalue" not in parsed["error_detail"]
    assert "abcdefghij12345" not in parsed["error_detail"]
    assert "AIzaSyDummy" not in parsed["error_detail"]


def test_telemetry_redaction_strips_prompts_and_secrets_by_default() -> None:
    """Spans/exports scrub prompts, raw arguments, emails, and credentials by default."""
    settings = _make_settings()
    tracer = ObservabilityTracer(settings, emit_structured_logs=False)

    with tracer.start_span(
        "tool.lookup",
        kind=SpanKind.TOOL_EXECUTION,
        trace_id="trace-redact",
        attributes={
            "prompt": "Secret internal prompt with SSN 123-45-6789",
            "raw_arguments": {"order_id": "ORD-1", "customer_email": "alice@example.com"},
            "api_key": "tvly-secret-1234567890123456",
            "total_tokens": 99,
            "safe_mode": "hybrid",
        },
    ):
        pass

    span = tracer.memory_sink.get_spans(trace_id="trace-redact")[0]
    assert span.attributes["prompt"] == "[REDACTED_TEXT len=43]"
    assert span.attributes["raw_arguments"] == "[REDACTED_PAYLOAD items=2]"
    assert span.attributes["api_key"] == "[REDACTED]"
    assert span.attributes["total_tokens"] == 99
    assert span.attributes["safe_mode"] == "hybrid"


@pytest.mark.asyncio
async def test_langfuse_disabled_and_failure_isolation_and_bounded_buffer() -> None:
    """Disabled Langfuse never imports SDK; failing exporter is isolated; buffer is bounded."""
    # 1) Disabled default performs zero import/export
    disabled_settings = _make_settings(langfuse_enabled=False)
    adapter_disabled = LangfuseAdapter(disabled_settings)
    assert adapter_disabled.is_enabled is False
    span = SpanRecord(
        trace_id="t1",
        span_id="s1",
        name="agent.run",
        kind=SpanKind.AGENT_RUN,
        status=SpanStatus.OK,
        started_at="2026-01-01T00:00:00+00:00",
        ended_at="2026-01-01T00:00:01+00:00",
        duration_ms=10,
        attributes={"prompt": "sensitive"},
    )
    with patch("importlib.import_module") as mock_import:
        adapter_disabled.record_span(span)
        flushed = await adapter_disabled.flush()
        mock_import.assert_not_called()
    assert flushed == 0

    # 2) Failing Langfuse client never raises or blocks caller
    class _BrokenLangfuseClient:
        def span(self, **_kwargs: Any) -> None:
            raise RuntimeError("network outage")

        def generation(self, **_kwargs: Any) -> None:
            raise RuntimeError("network outage")

        def flush(self) -> None:
            raise TimeoutError("flush hung")

        def shutdown(self) -> None:
            raise RuntimeError("shutdown boom")

    enabled_settings = _make_settings(
        langfuse_enabled=True,
        langfuse_public_key="pk-lf-test",
        langfuse_secret_key=SecretStr("sk-lf-test"),
        langfuse_max_queue_size=16,
    )
    broken_adapter = LangfuseAdapter(enabled_settings, client=_BrokenLangfuseClient())
    tracer = ObservabilityTracer(
        enabled_settings,
        langfuse_adapter=broken_adapter,
        emit_structured_logs=False,
    )
    with tracer.start_span("agent.run", kind=SpanKind.AGENT_RUN, trace_id="t-broken"):
        pass
    await tracer.flush()
    await tracer.shutdown()
    stats = broken_adapter.get_stats()
    assert stats.failed_exports >= 1
    assert stats.last_error_category is not None

    # 3) Bounded in-memory telemetry buffer evicts old events without unbounded growth
    sink = BoundedMemoryTelemetrySink(max_events=50)
    for i in range(65):
        sink.emit_span(span.model_copy(update={"span_id": f"s-{i}"}))
    assert len(sink.get_spans()) == 50
    assert sink.stats()["dropped_spans"] == 15
    assert sink.stats()["durable"] is False


def test_research_report_status_checkpoint_serialization_compatibility() -> None:
    """ResearchReportOutput(mode='json') serializes StrEnum cleanly for JsonPlusSerializer."""
    report = ResearchReportOutput(
        title="Q4 Reliability Report",
        objective="Evaluate Phase 9 observability",
        executive_summary="Telemetry pipeline validated.",
        conclusion="Stage 1 observability serialization check passed.",
        status=ResearchReportStatus.COMPLETED,
    )
    dumped = report.model_dump(mode="json")
    assert type(dumped["status"]) is str
    assert dumped["status"] == "completed"

    serde = JsonPlusSerializer()
    type_tag, serialized_bytes = serde.dumps_typed(dumped)
    restored = serde.loads_typed((type_tag, serialized_bytes))
    assert restored["status"] == "completed"
    validated = ResearchReportOutput.model_validate(restored)
    assert validated.status == ResearchReportStatus.COMPLETED

    # Verify older checkpoint dictionary with raw StrEnum still validates cleanly
    legacy_payload = report.model_dump()
    restored_legacy = ResearchReportOutput.model_validate(legacy_payload)
    assert restored_legacy.status == ResearchReportStatus.COMPLETED


async def _noop_sleep(_seconds: float) -> None:
    _ = time.monotonic()
    return None


class _DummyStructured(BaseModel):
    answer: str
