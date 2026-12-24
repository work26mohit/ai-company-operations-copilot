"""Optional lazy-loaded Langfuse exporter with strict privacy, sampling, and error isolation."""

from __future__ import annotations

import asyncio
import importlib
import logging
import threading
import zlib
from collections import deque
from dataclasses import dataclass
from typing import Any

from app.core.config import Settings
from app.observability.redaction import sanitize_telemetry_attributes
from app.observability.schemas import LLMUsageEventRecord, SpanRecord

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class LangfuseExportStats:
    """Safe runtime diagnostics for the optional Langfuse exporter."""

    enabled: bool
    configured: bool
    sdk_available: bool | None
    queued_items: int
    exported_count: int
    dropped_count: int
    failed_exports: int
    last_error_category: str | None


class LangfuseAdapter:
    """Non-blocking, failure-isolated Langfuse telemetry adapter.

    Defaults to strict no-op unless ``LANGFUSE_ENABLED=true`` and credentials exist.
    Never imports ``langfuse`` on boot when disabled and never propagates export errors.
    """

    def __init__(self, settings: Settings, *, client: Any | None = None) -> None:
        self._settings = settings
        self._injected_client = client
        self._client: Any | None = client
        self._sdk_available: bool | None = True if client is not None else None
        self._lock = threading.Lock()
        self._queue: deque[tuple[str, dict[str, Any]]] = deque(
            maxlen=settings.langfuse_max_queue_size
        )
        self._exported_count = 0
        self._dropped_count = 0
        self._failed_exports = 0
        self._last_error_category: str | None = None
        self._shutdown_called = False

    def _secret_key_value(self) -> str:
        secret = self._settings.langfuse_secret_key
        if secret is None:
            return ""
        get_val = getattr(secret, "get_secret_value", None)
        val = get_val() if callable(get_val) else str(secret)
        return str(val).strip()

    @property
    def is_enabled(self) -> bool:
        """Return True only when explicitly enabled and non-empty keys are configured."""
        return bool(
            self._settings.langfuse_enabled
            and (self._settings.langfuse_public_key or "").strip()
            and self._secret_key_value()
            and not self._shutdown_called
        )

    def _is_sampled(self, trace_id: str | None) -> bool:
        rate = float(self._settings.langfuse_sample_rate)
        if rate >= 1.0:
            return True
        if rate <= 0.0:
            return False
        if not trace_id:
            return True
        bucket = (zlib.crc32(trace_id.encode("utf-8")) & 0xFFFFFFFF) / 0xFFFFFFFF
        return bucket <= rate

    def get_stats(self) -> LangfuseExportStats:
        """Return current non-sensitive exporter metrics."""
        with self._lock:
            return LangfuseExportStats(
                enabled=self._settings.langfuse_enabled,
                configured=bool(
                    (self._settings.langfuse_public_key or "").strip()
                    and self._secret_key_value()
                ),
                sdk_available=self._sdk_available,
                queued_items=len(self._queue),
                exported_count=self._exported_count,
                dropped_count=self._dropped_count,
                failed_exports=self._failed_exports,
                last_error_category=self._last_error_category,
            )

    def _enqueue(self, kind: str, payload: dict[str, Any]) -> None:
        with self._lock:
            if len(self._queue) >= self._queue.maxlen:  # type: ignore[operator]
                self._dropped_count += 1
            self._queue.append((kind, payload))

    def record_span(self, span: SpanRecord) -> None:
        """Queue a sanitized span record for Langfuse export if enabled and sampled."""
        if not self.is_enabled or not self._is_sampled(span.trace_id):
            return
        try:
            safe_attrs = sanitize_telemetry_attributes(
                span.attributes,
                include_text_payloads=self._settings.langfuse_include_text_payloads,
                max_payload_chars=self._settings.observability_max_payload_chars,
            )
            payload = span.model_dump(mode="json")
            payload["attributes"] = safe_attrs
            self._enqueue("span", payload)
        except Exception as exc:
            with self._lock:
                self._failed_exports += 1
                self._last_error_category = type(exc).__name__

    def record_llm_usage(self, event: LLMUsageEventRecord) -> None:
        """Queue a sanitized LLM attempt/usage record for Langfuse export if enabled."""
        if not self.is_enabled or not self._is_sampled(event.trace_id):
            return
        try:
            payload = event.model_dump(mode="json")
            self._enqueue("generation", payload)
        except Exception as exc:
            with self._lock:
                self._failed_exports += 1
                self._last_error_category = type(exc).__name__

    def _ensure_client(self) -> Any | None:
        if self._client is not None:
            return self._client
        if self._sdk_available is False:
            return None
        try:
            module = importlib.import_module("langfuse")
            client_cls = getattr(module, "Langfuse", None)
            if client_cls is None:
                self._sdk_available = False
                self._last_error_category = "langfuse_client_missing"
                return None
            self._client = client_cls(
                public_key=self._settings.langfuse_public_key,
                secret_key=self._secret_key_value(),
                host=self._settings.langfuse_host,
                timeout=self._settings.langfuse_timeout_seconds,
            )
            self._sdk_available = True
            return self._client
        except ImportError:
            self._sdk_available = False
            self._last_error_category = "langfuse_sdk_not_installed"
            logger.warning("Langfuse enabled in config, but langfuse SDK is not installed")
            return None
        except Exception as exc:
            self._sdk_available = False
            self._last_error_category = type(exc).__name__
            logger.warning(
                "Failed to initialize optional Langfuse client",
                extra={"error_category": self._last_error_category},
            )
            return None

    def _flush_sync(self) -> int:
        if not self.is_enabled:
            with self._lock:
                self._queue.clear()
            return 0

        with self._lock:
            if not self._queue:
                return 0
            batch = list(self._queue)
            self._queue.clear()

        client = self._ensure_client()
        if client is None:
            with self._lock:
                self._dropped_count += len(batch)
            return 0

        exported = 0
        for item_kind, payload in batch:
            try:
                self._dispatch_to_client(client, item_kind, payload)
                exported += 1
            except Exception as exc:
                with self._lock:
                    self._failed_exports += 1
                    self._last_error_category = type(exc).__name__
                logger.warning(
                    "Langfuse telemetry item export failed",
                    extra={"error_category": type(exc).__name__, "item_kind": item_kind},
                )

        flush_fn = getattr(client, "flush", None)
        if callable(flush_fn):
            try:
                flush_fn()
            except Exception as exc:
                with self._lock:
                    self._failed_exports += 1
                    self._last_error_category = type(exc).__name__
                logger.warning(
                    "Langfuse client flush failed",
                    extra={"error_category": type(exc).__name__},
                )

        with self._lock:
            self._exported_count += exported
        return exported

    def _dispatch_to_client(self, client: Any, item_kind: str, payload: dict[str, Any]) -> None:
        """Dispatch span or generation safely against injected or official Langfuse SDKs."""
        if item_kind == "generation":
            usage: dict[str, int] | None = None
            if payload.get("input_tokens") is not None or payload.get("output_tokens") is not None:
                usage = {}
                if payload.get("input_tokens") is not None:
                    usage["input"] = int(payload["input_tokens"])
                if payload.get("output_tokens") is not None:
                    usage["output"] = int(payload["output_tokens"])
                if payload.get("total_tokens") is not None:
                    usage["total"] = int(payload["total_tokens"])

            gen_fn = getattr(client, "generation", None)
            if callable(gen_fn):
                gen_fn(
                    trace_id=payload.get("trace_id"),
                    parent_observation_id=payload.get("parent_span_id"),
                    name=payload.get("operation_name"),
                    model=payload.get("model"),
                    usage=usage,
                    metadata={
                        "provider": payload.get("provider"),
                        "attempt_number": payload.get("attempt_number"),
                        "is_fallback": payload.get("is_fallback"),
                        "status": payload.get("status"),
                        "latency_ms": payload.get("latency_ms"),
                        "estimated_cost_usd": payload.get("estimated_cost_usd"),
                        "error_category": payload.get("error_category"),
                        "counts_toward_totals": payload.get("counts_toward_totals"),
                    },
                )
                return

            create_event_fn = getattr(client, "create_event", None)
            if callable(create_event_fn):
                create_event_fn(
                    name=payload.get("operation_name") or "llm_generation",
                    metadata=payload,
                )
                return
            return

        span_fn = getattr(client, "span", None)
        if callable(span_fn):
            span_fn(
                trace_id=payload.get("trace_id"),
                id=payload.get("span_id"),
                parent_observation_id=payload.get("parent_span_id"),
                name=payload.get("name"),
                metadata={
                    "kind": payload.get("kind"),
                    "status": payload.get("status"),
                    "duration_ms": payload.get("duration_ms"),
                    "error_category": payload.get("error_category"),
                    "attributes": payload.get("attributes") or {},
                },
            )
            return

        create_event_fn = getattr(client, "create_event", None)
        if callable(create_event_fn):
            create_event_fn(name=payload.get("name") or "span", metadata=payload)

    async def flush(self) -> int:
        """Flush queued Langfuse telemetry with bounded timeout and strict error isolation."""
        if not self.is_enabled:
            with self._lock:
                self._queue.clear()
            return 0
        try:
            return await asyncio.wait_for(
                asyncio.to_thread(self._flush_sync),
                timeout=float(self._settings.langfuse_timeout_seconds),
            )
        except TimeoutError:
            with self._lock:
                self._failed_exports += 1
                self._last_error_category = "langfuse_flush_timeout"
            logger.warning("Langfuse telemetry flush timed out; continuing safely")
            return 0
        except Exception as exc:
            with self._lock:
                self._failed_exports += 1
                self._last_error_category = type(exc).__name__
            logger.warning(
                "Langfuse telemetry flush failed cleanly",
                extra={"error_category": self._last_error_category},
            )
            return 0

    async def shutdown(self) -> None:
        """Flush pending telemetry within timeout and release optional SDK resources."""
        if self._shutdown_called:
            return
        try:
            await self.flush()
            client = self._client
            if client is not None:
                shutdown_fn = getattr(client, "shutdown", None)
                if callable(shutdown_fn):
                    await asyncio.wait_for(
                        asyncio.to_thread(shutdown_fn),
                        timeout=float(self._settings.langfuse_timeout_seconds),
                    )
        except Exception as exc:
            with self._lock:
                self._failed_exports += 1
                self._last_error_category = type(exc).__name__
        finally:
            self._shutdown_called = True
