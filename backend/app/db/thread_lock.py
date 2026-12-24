"""Per-thread async concurrency protection preventing parallel checkpoint corruption."""

from __future__ import annotations

import asyncio
import logging
import uuid
import weakref
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from app.core.exceptions import ConflictError
from app.db.redis import RedisManager

logger = logging.getLogger(__name__)

_RELEASE_IF_MATCH_LUA = """
if redis.call('get', KEYS[1]) == ARGV[1] then
    return redis.call('del', KEYS[1])
end
return 0
"""

_RENEW_IF_MATCH_LUA = """
if redis.call('get', KEYS[1]) == ARGV[1] then
    return redis.call('expire', KEYS[1], tonumber(ARGV[2]))
end
return 0
"""

_FALLBACK_LOCKS: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[str, asyncio.Lock]] = (
    weakref.WeakKeyDictionary()
)


def _get_local_thread_lock(thread_id: str) -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    locks = _FALLBACK_LOCKS.setdefault(loop, {})
    lock = locks.get(thread_id)
    if lock is None:
        lock = asyncio.Lock()
        locks[thread_id] = lock
    return lock


class ThreadLockHandle:
    """Represents an active thread execution lock with runtime ownership checks and renewal."""

    def __init__(
        self,
        *,
        thread_id: str,
        key: str | None = None,
        token: str | None = None,
        redis_manager: RedisManager | None = None,
        operation_timeout_seconds: float = 2.0,
    ) -> None:
        self.thread_id = thread_id
        self._key = key
        self._token = token
        self._redis_manager = redis_manager
        self._operation_timeout_seconds = max(0.2, float(operation_timeout_seconds))

    async def ensure_held(self) -> None:
        """Verify lock ownership still holds before committing sensitive thread outputs."""
        if self._redis_manager is None or self._key is None or self._token is None:
            return
        try:
            current = await asyncio.wait_for(
                self._redis_manager.client.get(self._key),
                timeout=self._operation_timeout_seconds,
            )
        except Exception as exc:
            raise ConflictError(
                "Unable to confirm thread lock ownership due to coordination timeout; "
                "aborting unsafe write."
            ) from exc
        if current != self._token:
            raise ConflictError(
                "Thread execution lock expired or changed ownership before completion; "
                "aborting unsafe write."
            )

    async def renew(self, ttl_seconds: int) -> bool:
        """Atomically renew lock TTL ONLY if this worker still holds the exact ownership token."""
        if self._redis_manager is None or self._key is None or self._token is None:
            return True
        try:
            renewed = await asyncio.wait_for(
                self._redis_manager.client.eval(
                    _RENEW_IF_MATCH_LUA,
                    1,
                    self._key,
                    self._token,
                    str(max(30, int(ttl_seconds))),
                ),
                timeout=self._operation_timeout_seconds,
            )
            return int(renewed or 0) == 1
        except Exception as exc:
            logger.warning(
                "Redis thread lock renewal failed",
                extra={"thread_id": self.thread_id, "error_type": type(exc).__name__},
            )
            return False


@asynccontextmanager
async def acquire_thread_execution_lock(
    *,
    thread_id: str,
    redis_manager: RedisManager | None,
    ttl_seconds: int = 90,
    operation_timeout_seconds: float = 2.0,
    key_prefix: str = "",
) -> AsyncIterator[ThreadLockHandle]:
    """Acquire an exclusive non-blocking execution lock for a conversation thread."""
    if redis_manager is not None:
        key = f"{key_prefix}lock:thread:{thread_id}"
        token = str(uuid.uuid4())
        op_timeout = max(0.2, float(operation_timeout_seconds))
        acquired = await asyncio.wait_for(
            redis_manager.client.set(key, token, nx=True, ex=max(30, ttl_seconds)),
            timeout=op_timeout,
        )
        if not acquired:
            raise ConflictError(
                "This conversation is currently processing another request. "
                "Please wait for it to finish before sending another turn."
            )
        handle = ThreadLockHandle(
            thread_id=thread_id,
            key=key,
            token=token,
            redis_manager=redis_manager,
            operation_timeout_seconds=op_timeout,
        )
        try:
            yield handle
        finally:
            released = False
            last_exc: Exception | None = None
            for attempt in range(2):
                try:
                    await asyncio.wait_for(
                        redis_manager.client.eval(_RELEASE_IF_MATCH_LUA, 1, key, token),
                        timeout=op_timeout,
                    )
                    released = True
                    break
                except Exception as exc:
                    last_exc = exc
                    if attempt == 0:
                        await asyncio.sleep(0.05)
            if not released and last_exc is not None:
                logger.warning(
                    "Redis thread lock release failed; lock will expire via TTL",
                    extra={"thread_id": thread_id, "error_type": type(last_exc).__name__},
                )
        return

    local_lock = _get_local_thread_lock(thread_id)
    if local_lock.locked():
        raise ConflictError(
            "This conversation is currently processing another request. "
            "Please wait for it to finish before sending another turn."
        )
    async with local_lock:
        yield ThreadLockHandle(thread_id=thread_id)
