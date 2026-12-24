"""Stage 1 observability tracer, bounded non-durable buffer, and telemetry sink contract."""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any, Protocol, runtime_checkable

from app.core.config import Settings
from app.core.logging import correlation_id_ctx
from app.observability.context import TraceSnapshot, bind_span_context, get_current_trace_snapshot
from app.observability.langfuse_adapter import LangfuseAdapter
from app.observability.redaction import sanitize_telemetry_attributes
from app.observability.schemas import LLMUsageEventRecord, SpanKind, SpanRecord, SpanStatus

logger = logging.getLogger("app.observability")


@runtime_checkable
class TelemetrySink(Protocol):
    """Persistence-agnostic sink interface enabling Stage 3 database telemetry persistence."""

    def emit_span(self, span: SpanRecord) -> None:
        """Record a completed span without raising to the caller."""

    def emit_llm_usage(self, event: LLMUsageEventRecord) -> None:
        """Record an LLM usage event without raising to the caller."""


class BoundedMemoryTelemetrySink:
    """Non-durable bounded in-memory telemetry ring buffer for diagnostics and tests."""

    durable: bool = False

    def __init__(self, *, max_events: int = 500) -> None:
        self._lock = threading.Lock()
        self._spans: deque[SpanRecord] = deque(maxlen=max_events)
        self._llm_events: deque[LLMUsageEventRecord] = deque(maxlen=max_events)
        self._dropped_spans = 0
        self._dropped_llm_events = 0

    def emit_span(self, span: SpanRecord) -> None:
        """Append span to bounded ring buffer, evicting oldest entries when full."""
        with self._lock:
            if len(self._spans) >= self._spans.maxlen:  # type: ignore[operator]
                self._dropped_spans += 1
            self._spans.append(span)

    def emit_llm_usage(self, event: LLMUsageEventRecord) -> None:
        """Append LLM attempt record to bounded ring buffer."""
        with self._lock:
            if len(self._llm_events) >= self._llm_events.maxlen:  # type: ignore[operator]
                self._dropped_llm_events += 1
            self._llm_events.append(event)

    def get_spans(self, *, trace_id: str | None = None) -> list[SpanRecord]:
        """Return captured spans, optionally filtered by trace_id."""
        with self._lock:
            items = list(self._spans)
        if trace_id is None:
            return items
        return [s for s in items if s.trace_id == trace_id]

    def get_llm_events(self, *, trace_id: str | None = None) -> list[LLMUsageEventRecord]:
        """Return captured LLM usage events, optionally filtered by trace_id."""
        with self._lock:
            items = list(self._llm_events)
        if trace_id is None:
            return items
        return [e for e in items if e.trace_id == trace_id]

    def stats(self) -> dict[str, Any]:
        """Return bounded buffer utilization stats (explicitly marked non-durable)."""
        with self._lock:
            return {
                "durable": self.durable,
                "spans_buffered": len(self._spans),
                "llm_events_buffered": len(self._llm_events),
                "dropped_spans": self._dropped_spans,
                "dropped_llm_events": self._dropped_llm_events,
            }


class StructuredLogTelemetrySink:
    """Emits sanitized Stage 1 span and LLM usage records via structured JSON logging."""

    def emit_span(self, span: SpanRecord) -> None:
        """Write a structured span log line without raising."""
        try:
            logger.info(
                "telemetry.span",
                extra={
                    "telemetry_type": "span",
                    "trace_id": span.trace_id,
                    "span_id": span.span_id,
                    "parent_span_id": span.parent_span_id,
                    "agent_run_id": span.agent_run_id,
                    "thread_id": span.thread_id,
                    "tool_execution_id": span.tool_execution_id,
                    "approval_id": span.approval_id,
                    "span_name": span.name,
                    "span_kind": span.kind.value,
                    "span_status": span.status.value,
                    "duration_ms": span.duration_ms,
                    "error_category": span.error_category,
                    "attributes": span.attributes,
                },
            )
        except Exception:
            return

    def emit_llm_usage(self, event: LLMUsageEventRecord) -> None:
        """Write a structured LLM usage log line without raising."""
        try:
            logger.info(
                "telemetry.llm_usage",
                extra={
                    "telemetry_type": "llm_usage",
                    "event_id": event.event_id,
                    "invocation_id": event.invocation_id,
                    "trace_id": event.trace_id,
                    "span_id": event.span_id,
                    "parent_span_id": event.parent_span_id,
                    "agent_run_id": event.agent_run_id,
                    "call_kind": event.call_kind,
                    "operation_name": event.operation_name,
                    "primary_provider": event.primary_provider,
                    "provider": event.provider,
                    "model": event.model,
                    "attempt_number": event.attempt_number,
                    "repair_attempt": event.repair_attempt,
                    "is_retry": event.is_retry,
                    "is_fallback": event.is_fallback,
                    "llm_status": event.status.value,
                    "latency_ms": event.latency_ms,
                    "input_tokens": event.input_tokens,
                    "output_tokens": event.output_tokens,
                    "total_tokens": event.total_tokens,
                    "usage_source": event.usage_source.value,
                    "estimated_cost_usd": event.estimated_cost_usd,
                    "error_category": event.error_category,
                    "abandoned_executor_thread": event.abandoned_executor_thread,
                    "counts_toward_totals": event.counts_toward_totals,
                },
            )
        except Exception:
            return


class _SpanScope:
    """Mutable handle passed into span context blocks for recording outcome metadata."""

    def __init__(self, snapshot: TraceSnapshot) -> None:
        self.snapshot = snapshot
        self.status: SpanStatus = SpanStatus.OK
        self.error_category: str | None = None
        self.tool_execution_id: str | None = None
        self.approval_id: str | None = None
        self.evaluation_run_id: str | None = None
        self.attributes: dict[str, Any] = {}

    def set_attribute(self, key: str, value: Any) -> None:
        self.attributes[key] = value

    def mark_error(
        self,
        *,
        status: SpanStatus = SpanStatus.ERROR,
        error_category: str | None = None,
    ) -> None:
        self.status = status
        if error_category is not None:
            self.error_category = error_category


class ObservabilityTracer:
    """Central Stage 1 tracer coordinating ContextVar spans, bounded sinks, and Langfuse."""

    def __init__(
        self,
        settings: Settings,
        *,
        memory_sink: BoundedMemoryTelemetrySink | None = None,
        sinks: list[TelemetrySink] | None = None,
        langfuse_adapter: LangfuseAdapter | None = None,
        emit_structured_logs: bool = True,
    ) -> None:
        self._settings = settings
        self.memory_sink = memory_sink or BoundedMemoryTelemetrySink(
            max_events=settings.observability_max_buffer_events
        )
        self._sinks: list[TelemetrySink] = list(sinks or [])
        if self.memory_sink not in self._sinks:
            self._sinks.append(self.memory_sink)
        if emit_structured_logs:
            self._sinks.append(StructuredLogTelemetrySink())
        self.langfuse = langfuse_adapter or LangfuseAdapter(settings)

    def add_sink(self, sink: TelemetrySink) -> None:
        """Register an additional telemetry sink (used by Stage 3 DB persistence)."""
        self._sinks.append(sink)

    @contextmanager
    def start_span(
        self,
        name: str,
        *,
        kind: SpanKind,
        trace_id: str | None = None,
        agent_run_id: str | None = None,
        user_id: str | None = None,
        conversation_id: str | None = None,
        thread_id: str | None = None,
        tool_execution_id: str | None = None,
        approval_id: str | None = None,
        evaluation_run_id: str | None = None,
        attributes: dict[str, Any] | None = None,
    ) -> Iterator[_SpanScope]:
        """Measure and emit a correlated span without breaking execution on telemetry failures."""
        started_wall = datetime.now(UTC).isoformat()
        started_mono = time.monotonic()

        with bind_span_context(
            trace_id=trace_id,
            agent_run_id=agent_run_id,
            user_id=user_id,
            conversation_id=conversation_id,
            thread_id=thread_id,
        ) as snapshot:
            scope = _SpanScope(snapshot)
            scope.tool_execution_id = tool_execution_id
            scope.approval_id = approval_id
            scope.evaluation_run_id = evaluation_run_id
            if attributes:
                scope.attributes.update(attributes)

            try:
                yield scope
            except TimeoutError as exc:
                scope.mark_error(
                    status=SpanStatus.TIMEOUT,
                    error_category=getattr(exc, "error_category", "timeout"),
                )
                raise
            except BaseException as exc:
                if isinstance(exc, asyncio.CancelledError):
                    scope.mark_error(status=SpanStatus.CANCELLED, error_category="cancelled")
                elif scope.status == SpanStatus.OK:
                    err_cat = getattr(exc, "error_category", None) or getattr(
                        exc, "error_code", None
                    )
                    scope.mark_error(
                        status=SpanStatus.ERROR,
                        error_category=str(err_cat) if err_cat else type(exc).__name__,
                    )
                raise
            finally:
                if self._settings.observability_enabled:
                    duration_ms = max(0, int((time.monotonic() - started_mono) * 1000))
                    ended_wall = datetime.now(UTC).isoformat()
                    safe_attrs = sanitize_telemetry_attributes(
                        scope.attributes,
                        include_text_payloads=False,
                        max_payload_chars=self._settings.observability_max_payload_chars,
                    )
                    record = SpanRecord(
                        trace_id=snapshot.trace_id or snapshot.span_id or "unknown",
                        span_id=snapshot.span_id or "unknown",
                        parent_span_id=snapshot.parent_span_id,
                        request_id=correlation_id_ctx.get(),
                        agent_run_id=snapshot.agent_run_id,
                        user_id=snapshot.user_id,
                        conversation_id=snapshot.conversation_id,
                        thread_id=snapshot.thread_id,
                        tool_execution_id=scope.tool_execution_id,
                        approval_id=scope.approval_id,
                        evaluation_run_id=scope.evaluation_run_id,
                        name=name,
                        kind=kind,
                        status=scope.status,
                        started_at=started_wall,
                        ended_at=ended_wall,
                        duration_ms=duration_ms,
                        error_category=scope.error_category,
                        attributes=safe_attrs,
                    )
                    self._dispatch_span(record)

    def _dispatch_span(self, span: SpanRecord) -> None:
        for sink in self._sinks:
            try:
                sink.emit_span(span)
            except Exception:  # noqa: S112 - telemetry sinks must never interrupt user traffic
                continue
        try:
            self.langfuse.record_span(span)
        except Exception:
            return

    def record_llm_usage(self, event: LLMUsageEventRecord) -> None:
        """Emit an LLM usage record to all local sinks and optional Langfuse exporter."""
        if not self._settings.observability_enabled:
            return
        snap = get_current_trace_snapshot()
        enriched = event.model_copy(
            update={
                "trace_id": event.trace_id or snap.trace_id,
                "span_id": event.span_id or snap.span_id,
                "parent_span_id": event.parent_span_id or snap.parent_span_id,
                "request_id": event.request_id or correlation_id_ctx.get(),
                "agent_run_id": event.agent_run_id or snap.agent_run_id,
                "user_id": event.user_id or snap.user_id,
                "conversation_id": event.conversation_id or snap.conversation_id,
                "thread_id": event.thread_id or snap.thread_id,
            }
        )
        for sink in self._sinks:
            try:
                sink.emit_llm_usage(enriched)
            except Exception:  # noqa: S112 - telemetry sinks must never interrupt user traffic
                continue
        try:
            self.langfuse.record_llm_usage(enriched)
        except Exception:
            return

    async def flush(self) -> None:
        """Flush registered durable sinks and optional exporters without raising."""
        for sink in self._sinks:
            flush_fn = getattr(sink, "flush", None)
            if callable(flush_fn):
                try:
                    await flush_fn()
                except Exception:  # noqa: S112 - telemetry sinks must never break caller
                    continue
        await self.langfuse.flush()

    async def shutdown(self) -> None:
        """Flush and shut down registered sinks and optional exporters cleanly."""
        for sink in self._sinks:
            shutdown_fn = getattr(sink, "shutdown", None)
            if callable(shutdown_fn):
                try:
                    await shutdown_fn()
                except Exception:  # noqa: S112 - shutdown continues across remaining sinks
                    continue
        await self.langfuse.shutdown()


_ACTIVE_TRACER_CTX: ContextVar[ObservabilityTracer | None] = ContextVar(
    "obs_active_tracer", default=None
)
_DEFAULT_TRACER_LOCK = threading.Lock()
_DEFAULT_TRACER: ObservabilityTracer | None = None


def set_default_tracer(tracer: ObservabilityTracer | None) -> None:
    """Register the process-wide app-scoped tracer for background/helper instrumentation."""
    global _DEFAULT_TRACER
    with _DEFAULT_TRACER_LOCK:
        _DEFAULT_TRACER = tracer


def get_current_tracer(settings: Settings | None = None) -> ObservabilityTracer | None:
    """Resolve the request/context-bound tracer, or the app-wide tracer if configured."""
    ctx_tracer = _ACTIVE_TRACER_CTX.get()
    if ctx_tracer is not None:
        return ctx_tracer
    if _DEFAULT_TRACER is not None:
        return _DEFAULT_TRACER
    if settings is not None and settings.observability_enabled:
        return ObservabilityTracer(settings)
    return None


@contextmanager
def bind_active_tracer(tracer: ObservabilityTracer | None) -> Iterator[None]:
    """Bind a tracer into ContextVars for the duration of a request or test."""
    if tracer is None:
        yield
        return
    token = _ACTIVE_TRACER_CTX.set(tracer)
    try:
        yield
    finally:
        _ACTIVE_TRACER_CTX.reset(token)
