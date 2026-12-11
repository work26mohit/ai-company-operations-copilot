"""Async Redis lifecycle manager and FastAPI dependency."""

import redis.asyncio as redis
from fastapi import Request


class RedisManager:
    """Manages an async Redis client connection pool."""

    def __init__(self, redis_url: str) -> None:
        self._client: redis.Redis = redis.from_url(
            redis_url,
            encoding="utf-8",
            decode_responses=True,
            socket_connect_timeout=2,
            socket_timeout=2,
        )

    @property
    def client(self) -> redis.Redis:
        """Return underlying Redis client."""
        return self._client

    async def ping(self) -> bool:
        """Return True if Redis responds to PING, False otherwise."""
        try:
            return bool(await self._client.ping())
        except Exception:
            return False

    async def close(self) -> None:
        """Close Redis connection pool gracefully."""
        await self._client.aclose()


def get_redis_manager(request: Request) -> RedisManager:
    """Retrieve the application-scoped RedisManager instance."""
    manager: RedisManager = request.app.state.redis_manager
    return manager
