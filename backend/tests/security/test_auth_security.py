"""Security tests for CSRF protections and unhealthy dependency handling."""

from unittest.mock import AsyncMock

import pytest
from httpx import AsyncClient


@pytest.mark.asyncio
async def test_csrf_protection_blocks_missing_mismatched_and_disallowed_origin(
    client: AsyncClient,
) -> None:
    await client.post(
        "/api/v1/auth/register",
        json={"email": "csrf@company.com", "full_name": "CSRF User", "password": "Password123"},
    )
    login_res = await client.post(
        "/api/v1/auth/login",
        json={"email": "csrf@company.com", "password": "Password123"},
    )
    csrf_cookie = login_res.cookies.get("copilot_csrf_token")
    assert csrf_cookie

    missing_header = await client.post("/api/v1/auth/refresh")
    assert missing_header.status_code == 401

    wrong_header = await client.post(
        "/api/v1/auth/refresh",
        headers={"X-CSRF-Token": "tampered-value"},
    )
    assert wrong_header.status_code == 401

    bad_origin = await client.post(
        "/api/v1/auth/logout",
        headers={
            "X-CSRF-Token": csrf_cookie,
            "Origin": "https://evil.example.com",
        },
    )
    assert bad_origin.status_code == 401


@pytest.mark.asyncio
async def test_health_returns_503_when_redis_unavailable(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.db.redis import RedisManager

    monkeypatch.setattr(RedisManager, "ping", AsyncMock(return_value=False))
    response = await client.get("/api/v1/health")
    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "unhealthy"
    assert body["dependencies"]["redis"] == "unavailable"
