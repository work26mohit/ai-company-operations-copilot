"""Phase 9 Stage 3A durable PostgreSQL telemetry sink with bounded non-blocking buffering."""

from __future__ import annotations

import asyncio
import logging
import threading
import time
import uuid
from collections import deque
from contextlib import suppress
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.logging import sanitize_log_text
from app.models.evaluation import LLMUsageEvent
from app.observability.schemas import LLMUsageEventRecord, SpanRecord

logger = logging.getLogger("app.observability.postgres")


def _parse_optional_uuid(raw: str | None) -> uuid.UUID | None:
    if not raw:
        return None
    try:
        return uuid.UUID(str(raw).strip())
    except (ValueError, TypeError):
        return None


def _parse_optional_datetime(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw)
    except (ValueError, TypeError):
        return None


class PostgresTelemetrySink:
    """Bounded, idempotent PostgreSQL sink for per-attempt LLM usage telemetry.

    Never blocks caller execution on database I/O and degrades safely when
    PostgreSQL is unavailable or slow.
    """

    durable: bool = True

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        settings: Settings,
        auto_schedule_flush: bool = True,
    ) -> None:
        self._session_factory = session_factory
        self._settings = settings
        self._auto_schedule_flush = auto_schedule_flush
        self._lock = threading.Lock()
        self._queue: deque[dict[str, Any]] = deque(maxlen=settings.telemetry_max_queue_size)
        self._flush_locks: dict[asyncio.AbstractEventLoop, asyncio.Lock] = {}
        self._periodic_task: asyncio.Task[None] | None = None
        self._pending_flush_task: asyncio.Task[int] | None = None
        self._closed = False
        self._schema_checked = False
        self._schema_ready = False

        self._enqueued_count = 0
        self._dropped_queue_full = 0
        self._persisted_count = 0
        self._duplicate_skipped_count = 0
        self._failed_batches = 0
        self._fk_sanitized_count = 0
        self._consecutive_failures = 0
        self._circuit_open_until = 0.0

    def _get_flush_lock(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        lock = self._flush_locks.get(loop)
        if lock is None:
            lock = asyncio.Lock()
            self._flush_locks[loop] = lock
        return lock

    def _to_row(self, event: LLMUsageEventRecord) -> dict[str, Any]:
        """Convert an in-memory LLMUsageEventRecord to a privacy-safe SQL row dict."""
        estimated_cost = (
            Decimal(str(round(event.estimated_cost_usd, 8)))
            if event.estimated_cost_usd is not None
            else None
        )
        safe_error = (
            sanitize_log_text(event.error_category)[:64]
            if event.error_category is not None
            else None
        )
        return {
            "id": uuid.uuid4(),
            "idempotency_key": (event.event_id or str(uuid.uuid4()))[:96],
            "invocation_id": (event.invocation_id or "unknown")[:64],
            "agent_run_id": _parse_optional_uuid(event.agent_run_id),
            "evaluation_run_id": None,
            "user_id": _parse_optional_uuid(event.user_id),
            "request_id": event.request_id[:64] if event.request_id else None,
            "trace_id": event.trace_id[:64] if event.trace_id else None,
            "span_id": event.span_id[:64] if event.span_id else None,
            "parent_span_id": event.parent_span_id[:64] if event.parent_span_id else None,
            "call_kind": event.call_kind[:24],
            "operation_name": sanitize_log_text(event.operation_name)[:128],
            "primary_provider": event.primary_provider[:32],
            "provider": event.provider[:32],
            "model": event.model[:128],
            "attempt_number": int(event.attempt_number),
            "repair_attempt": int(event.repair_attempt),
            "is_retry": bool(event.is_retry),
            "is_fallback": bool(event.is_fallback),
            "status": event.status.value[:24],
            "error_category": safe_error,
            "abandoned_executor_thread": bool(event.abandoned_executor_thread),
            "counts_toward_totals": bool(event.counts_toward_totals),
            "input_tokens": event.input_tokens,
            "output_tokens": event.output_tokens,
            "total_tokens": event.total_tokens,
            "usage_source": event.usage_source.value[:24],
            "estimated_cost_usd": estimated_cost,
            "cost_status": "known" if estimated_cost is not None else "unknown",
            "latency_ms": max(0, int(event.latency_ms)),
            "started_at": _parse_optional_datetime(event.started_at),
            "ended_at": _parse_optional_datetime(event.ended_at),
        }

    def emit_span(self, span: SpanRecord) -> None:
        """No-op for span table (PostgreSQL persists LLMUsageEvent rows)."""
        _ = span

    def emit_llm_usage(self, event: LLMUsageEventRecord) -> None:
        """Enqueue a privacy-safe LLM usage event without blocking the caller."""
        if self._closed or not self._settings.telemetry_persistence_enabled:
            return
        if self._schema_checked and not self._schema_ready:
            return
        try:
            row = self._to_row(event)
            with self._lock:
                if (
                    self._queue.maxlen is not None
                    and len(self._queue) >= self._queue.maxlen
                ):
                    self._dropped_queue_full += 1
                self._queue.append(row)
                self._enqueued_count += 1

            if self._auto_schedule_flush:
                self._schedule_background_flush()
        except Exception:
            logger.debug("Failed to enqueue LLM telemetry row cleanly", exc_info=True)

    def _schedule_background_flush(self) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        if self._pending_flush_task is not None and not self._pending_flush_task.done():
            return
        if time.monotonic() < self._circuit_open_until:
            return
        try:
            self._pending_flush_task = loop.create_task(self.flush(drain_all=False))
        except RuntimeError:
            return

    def start(self) -> None:
        """Start optional periodic background flush task inside the app lifespan loop."""
        if self._closed or not self._settings.telemetry_persistence_enabled:
            return
        if self._periodic_task is not None and not self._periodic_task.done():
            return

        async def _loop_worker() -> None:
            interval = float(self._settings.telemetry_flush_interval_seconds)
            while not self._closed:
                await asyncio.sleep(interval)
                try:
                    await self.flush(drain_all=True)
                except Exception:
                    logger.debug("Periodic telemetry flush suppressed", exc_info=True)

        try:
            self._periodic_task = asyncio.create_task(_loop_worker())
        except RuntimeError:
            return

    def _pop_batch(self, max_items: int) -> list[dict[str, Any]]:
        batch: list[dict[str, Any]] = []
        with self._lock:
            while self._queue and len(batch) < max_items:
                batch.append(self._queue.popleft())
        return batch

    def _requeue_front_bounded(self, batch: list[dict[str, Any]]) -> None:
        with self._lock:
            for item in reversed(batch):
                if (
                    self._queue.maxlen is not None
                    and len(self._queue) >= self._queue.maxlen
                ):
                    self._dropped_queue_full += 1
                    continue
                self._queue.appendleft(item)

    async def _persist_batch(self, batch: list[dict[str, Any]]) -> int:
        if not batch:
            return 0
        deduped_rows: list[dict[str, Any]] = []
        seen_keys: set[str] = set()
        for item in batch:
            key = str(item["idempotency_key"])
            if key in seen_keys:
                self._duplicate_skipped_count += 1
                continue
            seen_keys.add(key)
            deduped_rows.append(item)
        if not deduped_rows:
            return 0

        async with self._session_factory() as session:
            try:
                stmt = (
                    pg_insert(LLMUsageEvent)
                    .values(deduped_rows)
                    .on_conflict_do_nothing(index_elements=["idempotency_key"])
                    .returning(LLMUsageEvent.id)
                )
                inserted_ids = list((await session.execute(stmt)).scalars().all())
                await session.commit()
                inserted = len(inserted_ids)
                self._persisted_count += inserted
                self._duplicate_skipped_count += max(0, len(deduped_rows) - inserted)
                return inserted
            except IntegrityError:
                await session.rollback()
                # Fall back to savepoint per row so one unresolved FK does not drop valid rows.
                inserted_total = 0
                for row in deduped_rows:
                    saved = await self._persist_single_with_savepoint(session, row)
                    if saved:
                        inserted_total += 1
                await session.commit()
                return inserted_total

    async def _persist_single_with_savepoint(
        self, session: AsyncSession, row: dict[str, Any]
    ) -> bool:
        try:
            async with session.begin_nested():
                stmt = (
                    pg_insert(LLMUsageEvent)
                    .values([row])
                    .on_conflict_do_nothing(index_elements=["idempotency_key"])
                    .returning(LLMUsageEvent.id)
                )
                inserted_ids = list((await session.execute(stmt)).scalars().all())
                if inserted_ids:
                    self._persisted_count += len(inserted_ids)
                    return True
                self._duplicate_skipped_count += 1
                return False
        except IntegrityError:
            # Preserve cost/token metrics using non-FK correlation IDs if parent row is absent.
            sanitized = dict(row)
            sanitized["agent_run_id"] = None
            sanitized["user_id"] = None
            sanitized["evaluation_run_id"] = None
            try:
                async with session.begin_nested():
                    stmt = (
                        pg_insert(LLMUsageEvent)
                        .values([sanitized])
                        .on_conflict_do_nothing(index_elements=["idempotency_key"])
                        .returning(LLMUsageEvent.id)
                    )
                    inserted_ids = list((await session.execute(stmt)).scalars().all())
                    self._fk_sanitized_count += 1
                    if inserted_ids:
                        self._persisted_count += len(inserted_ids)
                        return True
                    self._duplicate_skipped_count += 1
                    return False
            except SQLAlchemyError:
                return False

    async def verify_schema_ready(self) -> bool:
        """Verify llm_usage_events table exists once before attempting persistent writes."""
        if self._schema_checked:
            return self._schema_ready
        try:
            async with self._session_factory() as session:
                res = await session.execute(
                    text("SELECT to_regclass('public.llm_usage_events')")
                )
                exists = res.scalar_one_or_none() is not None
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            logger.warning(
                "Durable telemetry schema check deferred cleanly",
                extra={"error_type": type(exc).__name__},
            )
            return False

        self._schema_checked = True
        self._schema_ready = exists
        if not exists:
            with self._lock:
                self._queue.clear()
            self._closed = True
            if self._periodic_task is not None and not self._periodic_task.done():
                self._periodic_task.cancel()
            logger.warning(
                "Durable LLM telemetry persistence disabled: table llm_usage_events "
                "is absent (apply migration 0009 first). Local structured tracing stays active."
            )
        return exists

    async def flush(self, *, drain_all: bool = True, ignore_circuit: bool = False) -> int:
        """Persist queued telemetry events idempotently without raising."""
        if not self._settings.telemetry_persistence_enabled:
            return 0
        if not self._schema_checked:
            if not await self.verify_schema_ready():
                return 0
        elif not self._schema_ready:
            return 0
        if not ignore_circuit and time.monotonic() < self._circuit_open_until:
            return 0

        lock = self._get_flush_lock()
        total_inserted = 0
        async with lock:
            batch_size = int(self._settings.telemetry_flush_batch_size)
            while True:
                batch = self._pop_batch(batch_size)
                if not batch:
                    break
                try:
                    inserted = await self._persist_batch(batch)
                    total_inserted += inserted
                    self._consecutive_failures = 0
                    self._circuit_open_until = 0.0
                except (SQLAlchemyError, OSError, TimeoutError) as exc:
                    self._failed_batches += 1
                    self._consecutive_failures += 1
                    backoff_s = min(30.0, 0.5 * (2 ** min(self._consecutive_failures - 1, 6)))
                    self._circuit_open_until = time.monotonic() + backoff_s
                    self._requeue_front_bounded(batch)
                    logger.warning(
                        "Durable telemetry flush degraded cleanly",
                        extra={
                            "error_type": type(exc).__name__,
                            "consecutive_failures": self._consecutive_failures,
                            "backoff_seconds": backoff_s,
                        },
                    )
                    break
                except Exception as exc:
                    self._failed_batches += 1
                    logger.warning(
                        "Unexpected durable telemetry flush error suppressed",
                        extra={"error_type": type(exc).__name__},
                    )
                    break
                if not drain_all:
                    break
        return total_inserted

    async def shutdown(self) -> None:
        """Stop periodic workers and flush remaining buffered telemetry cleanly."""
        self._closed = True
        if self._periodic_task is not None and not self._periodic_task.done():
            self._periodic_task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await self._periodic_task
        if self._pending_flush_task is not None and not self._pending_flush_task.done():
            with suppress(asyncio.CancelledError, Exception):
                await self._pending_flush_task
        await self.flush(drain_all=True, ignore_circuit=True)

    def stats(self) -> dict[str, Any]:
        """Return bounded persistence queue metrics for diagnostics."""
        with self._lock:
            queued = len(self._queue)
        return {
            "durable": self.durable,
            "enabled": self._settings.telemetry_persistence_enabled,
            "schema_checked": self._schema_checked,
            "schema_ready": self._schema_ready,
            "queued_events": queued,
            "max_queue_size": self._settings.telemetry_max_queue_size,
            "enqueued_count": self._enqueued_count,
            "dropped_queue_full": self._dropped_queue_full,
            "persisted_count": self._persisted_count,
            "duplicate_skipped_count": self._duplicate_skipped_count,
            "failed_batches": self._failed_batches,
            "fk_sanitized_count": self._fk_sanitized_count,
            "consecutive_failures": self._consecutive_failures,
        }
