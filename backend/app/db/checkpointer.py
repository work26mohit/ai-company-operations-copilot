"""Managed LangGraph PostgreSQL checkpointer lifecycle (backend/API process only)."""

from __future__ import annotations

import logging
from typing import Any

from fastapi import Request
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from app.core.config import Settings

logger = logging.getLogger(__name__)


class CheckpointManager:
    """Owns the AsyncConnectionPool and AsyncPostgresSaver for durable LangGraph execution."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._pool: AsyncConnectionPool[Any] | None = None
        self._saver: AsyncPostgresSaver | None = None

    @property
    def saver(self) -> AsyncPostgresSaver | None:
        """Return initialized AsyncPostgresSaver, or None if not started."""
        return self._saver

    async def startup(self) -> AsyncPostgresSaver:
        """Open connection pool and run idempotent checkpoint table setup once on boot."""
        if self._saver is not None:
            return self._saver

        pool: AsyncConnectionPool[Any] = AsyncConnectionPool(
            conninfo=self._settings.checkpoint_database_url,
            min_size=self._settings.checkpoint_pool_min_size,
            max_size=self._settings.checkpoint_pool_max_size,
            timeout=self._settings.checkpoint_acquire_timeout_seconds,
            reconnect_timeout=10.0,
            max_idle=300.0,
            check=AsyncConnectionPool.check_connection,
            open=False,
            kwargs={
                "autocommit": True,
                "prepare_threshold": 0,
                "row_factory": dict_row,
            },
        )
        await pool.open(wait=True, timeout=self._settings.checkpoint_acquire_timeout_seconds + 5.0)
        saver = AsyncPostgresSaver(conn=pool)
        await saver.setup()
        self._pool = pool
        self._saver = saver
        logger.info(
            "LangGraph PostgreSQL checkpointer initialized",
            extra={
                "pool_min": self._settings.checkpoint_pool_min_size,
                "pool_max": self._settings.checkpoint_pool_max_size,
                "acquire_timeout_s": self._settings.checkpoint_acquire_timeout_seconds,
            },
        )
        return saver

    def get_pool_stats(self) -> dict[str, Any]:
        """Return safe connection pool diagnostics without leaking credentials."""
        if self._pool is None:
            return {"initialized": False}
        try:
            stats = self._pool.get_stats()
            return {"initialized": True, **{str(k): int(v) for k, v in stats.items()}}
        except Exception:
            return {"initialized": True}

    async def shutdown(self) -> None:
        """Gracefully close checkpoint connection pool on application shutdown."""
        if self._pool is not None:
            await self._pool.close()
            self._pool = None
        self._saver = None


def get_checkpoint_saver(request: Request) -> AsyncPostgresSaver | None:
    """Resolve app-scoped checkpointer if active."""
    manager: CheckpointManager | None = getattr(request.app.state, "checkpoint_manager", None)
    return manager.saver if manager is not None else None
