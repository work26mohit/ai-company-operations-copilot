"""Security tests for Phase 11: log redaction, rate limiting, audit events, and token security."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest
from app.core.config import Settings, get_settings
from app.core.security import create_access_token, hash_password
from app.core.test_isolation import cleanup_test_redis_namespace, verify_connected_test_database
from app.db.redis import RedisManager
from app.main import create_app
from app.models.user import User, UserRole
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from tests.conftest import (
    _TRUNCATE_APP_TABLES_SQL,
    _TRUNCATE_CHECKPOINTS_SQL,
    get_test_settings,
)


async def _make_rate_limited_app(
    db_engine: AsyncEngine,
    tmp_path: Path,
    *,
    change_pw_limit: int = 2,
    admin_user_limit: int = 2,
) -> tuple[FastAPI, Settings]:
    base = get_test_settings(data_dir=tmp_path / "rl_data")
    settings = base.model_copy(
        update={
            "rate_limit_enabled": True,
            "rate_limit_fail_closed": True,
            "rate_limit_change_password_per_window": change_pw_limit,
            "rate_limit_admin_user_per_window": admin_user_limit,
        }
    )
    factory = async_sessionmaker(bind=db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        await session.execute(_TRUNCATE_APP_TABLES_SQL)
        await session.execute(_TRUNCATE_CHECKPOINTS_SQL)
        await session.commit()

    app = create_app(settings)
    app.dependency_overrides[get_settings] = lambda: settings
    return app, settings


@pytest.mark.asyncio
async def test_phase11_sensitive_operations_never_log_passwords_hashes_or_tokens(
    client: AsyncClient,
    db_session: AsyncSession,
    caplog: pytest.LogCaptureFixture,
) -> None:
    admin = User(
        email="sec.admin@company.com",
        full_name="Security Admin",
        hashed_password=hash_password("AdminSecret123"),
        role=UserRole.ADMIN,
        is_active=True,
        token_version=1,
    )
    db_session.add(admin)
    await db_session.commit()
    await db_session.refresh(admin)

    caplog.set_level(logging.INFO)

    login_res = await client.post(
        "/api/v1/auth/login",
        json={"email": admin.email, "password": "AdminSecret123"},
    )
    assert login_res.status_code == 200
    admin_jwt = login_res.json()["access_token"]
    csrf = login_res.cookies.get("copilot_csrf_token") or ""
    headers = {"Authorization": f"Bearer {admin_jwt}", "X-CSRF-Token": csrf}

    created = await client.post(
        "/api/v1/admin/users",
        headers=headers,
        json={
            "full_name": "Audit Target",
            "email": "target.audit@company.com",
            "temporary_password": "TempSecretPassword77",
            "confirm_temporary_password": "TempSecretPassword77",
        },
    )
    assert created.status_code == 201
    target_id = created.json()["id"]

    reset = await client.post(
        f"/api/v1/admin/users/{target_id}/reset-password",
        headers=headers,
        json={
            "admin_current_password": "AdminSecret123",
            "new_temporary_password": "ResetSecretPassword88",
            "confirm_temporary_password": "ResetSecretPassword88",
        },
    )
    assert reset.status_code == 200

    changed = await client.post(
        "/api/v1/auth/change-password",
        headers=headers,
        json={
            "current_password": "AdminSecret123",
            "new_password": "UpdatedAdminSecret99",
            "confirm_password": "UpdatedAdminSecret99",
        },
    )
    assert changed.status_code == 200

    combined_logs = "\n".join(
        f"{rec.getMessage()} {rec.__dict__}" for rec in caplog.records
    )
    for secret_str in (
        "AdminSecret123",
        "TempSecretPassword77",
        "ResetSecretPassword88",
        "UpdatedAdminSecret99",
        "$argon2id$",
        admin_jwt,
    ):
        assert secret_str not in combined_logs


@pytest.mark.asyncio
async def test_phase11_rate_limiting_enforced_on_change_password_and_admin_users(
    db_engine: AsyncEngine,
    tmp_path: Path,
) -> None:
    app, settings = await _make_rate_limited_app(
        db_engine,
        tmp_path,
        change_pw_limit=2,
        admin_user_limit=2,
    )
    redis_cleanup = RedisManager(settings.redis_url, timeout_seconds=5.0)
    await cleanup_test_redis_namespace(
        redis_cleanup.client,
        redis_url=settings.redis_url,
        namespace=settings.redis_key_prefix,
    )
    try:
        async with app.router.lifespan_context(app):
            await verify_connected_test_database(app.state.db_engine)
            factory = async_sessionmaker(
                bind=db_engine, class_=AsyncSession, expire_on_commit=False
            )
            async with factory() as seed_db:
                admin = User(
                    email="rl.admin@company.com",
                    full_name="Rate Limit Admin",
                    hashed_password=hash_password("AdminPass123"),
                    role=UserRole.ADMIN,
                    is_active=True,
                    token_version=1,
                )
                seed_db.add(admin)
                await seed_db.commit()
                await seed_db.refresh(admin)

            transport = ASGITransport(app=app)
            async with AsyncClient(
                transport=transport,
                base_url="http://localhost:5173",
            ) as rl_client:
                token, _ = create_access_token(
                    user_id=admin.id,
                    role=admin.role.value,
                    settings=settings,
                    token_version=admin.token_version,
                )
                headers = {"Authorization": f"Bearer {token}"}

                # Exceed admin user mutation rate limit on 3rd attempt.
                for idx in range(2):
                    r = await rl_client.post(
                        "/api/v1/admin/users",
                        headers=headers,
                        json={
                            "full_name": f"RL User {idx}",
                            "email": f"rl{idx}@company.com",
                            "temporary_password": "TempPass123",
                            "confirm_temporary_password": "TempPass123",
                        },
                    )
                    assert r.status_code == 201
                blocked_admin = await rl_client.post(
                    "/api/v1/admin/users",
                    headers=headers,
                    json={
                        "full_name": "RL User 3",
                        "email": "rl3@company.com",
                        "temporary_password": "TempPass123",
                        "confirm_temporary_password": "TempPass123",
                    },
                )
                assert blocked_admin.status_code == 429
                assert "retry-after" in blocked_admin.headers

                # Exceed change-password rate limit on 3rd attempt.
                for _ in range(2):
                    bad = await rl_client.post(
                        "/api/v1/auth/change-password",
                        headers=headers,
                        json={
                            "current_password": "WrongPassword1",
                            "new_password": "NewPassWord123",
                            "confirm_password": "NewPassWord123",
                        },
                    )
                    assert bad.status_code == 401
                blocked_cp = await rl_client.post(
                    "/api/v1/auth/change-password",
                    headers=headers,
                    json={
                        "current_password": "WrongPassword1",
                        "new_password": "NewPassWord123",
                        "confirm_password": "NewPassWord123",
                    },
                )
                assert blocked_cp.status_code == 429
    finally:
        await cleanup_test_redis_namespace(
            redis_cleanup.client,
            redis_url=settings.redis_url,
            namespace=settings.redis_key_prefix,
        )
        await redis_cleanup.close()


@pytest.mark.asyncio
async def test_phase11_audit_events_visible_to_admin_only_and_migration_columns_present(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    admin = User(
        email="audit.admin@company.com",
        full_name="Audit Admin",
        hashed_password=hash_password("AdminPass123"),
        role=UserRole.ADMIN,
        is_active=True,
        token_version=1,
    )
    emp = User(
        email="audit.emp@company.com",
        full_name="Audit Emp",
        hashed_password=hash_password("EmpPass123"),
        role=UserRole.EMPLOYEE,
        is_active=True,
        token_version=1,
    )
    db_session.add_all([admin, emp])
    await db_session.commit()

    # Check migrated columns exist on isolated copilot_test schema.
    cols = (
        await db_session.execute(
            text(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_schema='public' AND table_name='users'"
            )
        )
    ).scalars().all()
    assert "must_change_password" in cols
    assert "token_version" in cols

    login_admin = await client.post(
        "/api/v1/auth/login",
        json={"email": "audit.admin@company.com", "password": "AdminPass123"},
    )
    assert login_admin.status_code == 200
    a_headers = {"Authorization": f"Bearer {login_admin.json()['access_token']}"}
    login_emp = await client.post(
        "/api/v1/auth/login",
        json={"email": "audit.emp@company.com", "password": "EmpPass123"},
    )
    assert login_emp.status_code == 200
    e_headers = {"Authorization": f"Bearer {login_emp.json()['access_token']}"}
    client.cookies.clear()

    # Active employees remain blocked (403) from admin security events.
    assert (await client.get("/api/v1/security/events", headers=e_headers)).status_code == 403

    deact_res = await client.patch(
        f"/api/v1/admin/users/{emp.id}/status",
        headers=a_headers,
        json={"is_active": False},
    )
    assert deact_res.status_code == 200

    sec_events = await client.get(
        "/api/v1/security/events",
        headers=a_headers,
        params={"category": "admin_user_management"},
    )
    assert sec_events.status_code == 200
    items = sec_events.json()["items"]
    assert len(items) == 1
    assert items[0]["actor_user_id"] == str(admin.id)
    assert items[0]["user_id"] == str(emp.id)
    assert items[0]["reason_code"] == "employee_deactivated"

    # Once deactivated, employee's existing token is revoked (401).
    assert (await client.get("/api/v1/security/events", headers=e_headers)).status_code == 401
