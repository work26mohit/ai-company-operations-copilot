"""Stage 10.1 security tests for production docs hiding, cookie flags, and registration gate."""

from __future__ import annotations

import pytest
from app.core.config import Settings, get_settings
from app.core.security import hash_password
from app.main import create_app
from app.models.user import User, UserRole
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession


def test_production_app_disables_swagger_redoc_and_openapi_schema() -> None:
    prod_settings = Settings(
        app_env="production",
        debug=False,
        database_url="postgresql+psycopg://copilot_app:StrongProdPass123@postgres:5432/copilot_db_prod",
        redis_url="redis://:StrongRedisPass123@redis:6379/0",
        jwt_secret_key="z" * 48,
        backend_cors_origins=["https://smartcopilot-ai.duckdns.org"],
        cookie_secure=True,
        trust_proxy_headers=True,
        trusted_proxy_ips=["172.28.0.10"],
    )
    app = create_app(prod_settings)
    assert app.docs_url is None
    assert app.redoc_url is None
    assert app.openapi_url is None


@pytest.mark.asyncio
async def test_registration_disabled_policy_blocks_register_and_preserves_login_refresh(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    # Default test mode allows registration.
    cfg_open = await client.get("/api/v1/auth/config")
    assert cfg_open.status_code == 200
    assert cfg_open.json() == {"public_registration_enabled": True}

    fastapi_app = client._transport.app  # type: ignore[attr-defined]
    base_settings = fastapi_app.dependency_overrides[get_settings]()
    closed_settings = base_settings.model_copy(
        update={"allow_public_registration": False, "cookie_secure": True}
    )
    fastapi_app.dependency_overrides[get_settings] = lambda: closed_settings
    try:
        cfg_closed = await client.get("/api/v1/auth/config")
        assert cfg_closed.status_code == 200
        assert cfg_closed.json() == {"public_registration_enabled": False}

        blocked = await client.post(
            "/api/v1/auth/register",
            json={
                "email": "blocked-signup@company.com",
                "full_name": "Blocked User",
                "password": "Password123",
            },
        )
        assert blocked.status_code == 403
        assert blocked.json()["code"] == "registration_disabled"

        existing = (
            await db_session.execute(
                select(User).where(User.email == "blocked-signup@company.com")
            )
        ).scalar_one_or_none()
        assert existing is None

        # Existing administrator-issued account still logs in and receives Secure cookies.
        demo_emp = User(
            email="demo-issued@company.com",
            full_name="Demo Employee",
            hashed_password=hash_password("DemoPass123"),
            role=UserRole.EMPLOYEE,
            is_active=True,
        )
        db_session.add(demo_emp)
        await db_session.commit()

        login_res = await client.post(
            "/api/v1/auth/login",
            json={"email": "demo-issued@company.com", "password": "DemoPass123"},
        )
        assert login_res.status_code == 200
        set_cookie_headers = login_res.headers.get_list("set-cookie")
        assert any(
            "copilot_refresh_token=" in hdr and "HttpOnly" in hdr and "Secure" in hdr
            for hdr in set_cookie_headers
        )
    finally:
        fastapi_app.dependency_overrides[get_settings] = lambda: base_settings
