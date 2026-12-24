"""Per-user thread + optional Redis distributed lock helper for atomic index writes."""

from __future__ import annotations

import logging
import threading
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from functools import lru_cache
from typing import Any

import redis

logger = logging.getLogger(__name__)

_LOCAL_LOCKS_GUARD = threading.Lock()
_LOCAL_LOCKS: dict[str, threading.Lock] = {}


@lru_cache(maxsize=8)
def _get_redis_pool(redis_url: str) -> redis.ConnectionPool:
    return redis.ConnectionPool.from_url(
        redis_url,
        socket_connect_timeout=2,
        socket_timeout=5,
        max_connections=8,
    )


def _get_local_lock(key: str) -> threading.Lock:
    with _LOCAL_LOCKS_GUARD:
        lock = _LOCAL_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _LOCAL_LOCKS[key] = lock
        return lock


@contextmanager
def user_write_lock(
    *,
    namespace: str,
    owner_user_id: uuid.UUID,
    redis_url: str | None = None,
    key_prefix: str = "",
) -> Iterator[None]:
    """Serialize index writes per (namespace, owner_user_id) across threads and workers."""
    lock_key = f"{key_prefix}lock:{namespace}:{owner_user_id}"
    local_lock = _get_local_lock(lock_key)
    redis_lock: Any = None

    with local_lock:
        if redis_url:
            try:
                redis_client = redis.Redis(connection_pool=_get_redis_pool(redis_url))
                redis_lock = redis_client.lock(lock_key, timeout=60, blocking_timeout=30)
                redis_lock.acquire(blocking=True)
            except Exception as exc:
                logger.debug(
                    "Falling back to local index write lock",
                    extra={"lock_key": lock_key, "error_type": type(exc).__name__},
                )
                redis_lock = None
        try:
            yield
        finally:
            if redis_lock is not None:
                try:
                    redis_lock.release()
                except Exception as exc:
                    logger.debug(
                        "Failed releasing Redis lock cleanly",
                        extra={"lock_key": lock_key, "error_type": type(exc).__name__},
                    )
