"""Integration tests for authentication flows, refresh rotation, RBAC, and users API."""

import pytest
from app.core.security import hash_password
from app.models.refresh_token import RefreshToken
from app.models.user import User, UserRole
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession


@pytest.mark.asyncio
async def test_register_employee_success_and_prevents_admin_escalation(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    response = await client.post(
        "/api/v1/auth/register",
        json={
            "email": "Employee1@Company.com",
            "full_name": "Alex Morgan",
            "password": "Password123",
        },
    )
    assert response.status_code == 201
    data = response.json()
    assert data["email"] == "employee1@company.com"
    assert data["role"] == "employee"
    assert "hashed_password" not in data

    db_user = (
        await db_session.execute(select(User).where(User.email == "employee1@company.com"))
    ).scalar_one()
    assert db_user.hashed_password != "Password123"
    assert db_user.role == UserRole.EMPLOYEE

    # Self-assigning admin role must be rejected.
    escalation = await client.post(
        "/api/v1/auth/register",
        json={
            "email": "attacker@company.com",
            "full_name": "Attacker",
            "password": "Password123",
            "role": "admin",
        },
    )
    assert escalation.status_code == 422


@pytest.mark.asyncio
async def test_register_duplicate_and_invalid_email_rejected(client: AsyncClient) -> None:
    invalid = await client.post(
        "/api/v1/auth/register",
        json={"email": "not-an-email", "full_name": "Test User", "password": "Password123"},
    )
    assert invalid.status_code == 422

    first = await client.post(
        "/api/v1/auth/register",
        json={"email": "dup@company.com", "full_name": "First", "password": "Password123"},
    )
    assert first.status_code == 201

    duplicate = await client.post(
        "/api/v1/auth/register",
        json={"email": "dup@company.com", "full_name": "Second", "password": "Password123"},
    )
    assert duplicate.status_code == 409


@pytest.mark.asyncio
async def test_login_wrong_password_and_inactive_user_rejected(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    await client.post(
        "/api/v1/auth/register",
        json={"email": "user@company.com", "full_name": "Regular User", "password": "Password123"},
    )

    bad_pw = await client.post(
        "/api/v1/auth/login",
        json={"email": "user@company.com", "password": "WrongPassword1"},
    )
    assert bad_pw.status_code == 401

    # Deactivate user in DB and confirm login fails.
    user = (
        await db_session.execute(select(User).where(User.email == "user@company.com"))
    ).scalar_one()
    user.is_active = False
    await db_session.commit()

    inactive = await client.post(
        "/api/v1/auth/login",
        json={"email": "user@company.com", "password": "Password123"},
    )
    assert inactive.status_code == 401


@pytest.mark.asyncio
async def test_login_me_refresh_rotation_reuse_detection_and_logout(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    await client.post(
        "/api/v1/auth/register",
        json={"email": "rot@company.com", "full_name": "Rot User", "password": "Password123"},
    )

    login_res = await client.post(
        "/api/v1/auth/login",
        json={"email": "rot@company.com", "password": "Password123"},
    )
    assert login_res.status_code == 200
    login_body = login_res.json()
    access_token = login_body["access_token"]
    assert login_body["user"]["role"] == "employee"

    old_refresh_cookie = login_res.cookies.get("copilot_refresh_token")
    csrf_cookie = login_res.cookies.get("copilot_csrf_token")
    assert old_refresh_cookie
    assert csrf_cookie

    # Stored refresh token must be hashed, never plaintext.
    tokens_in_db = (await db_session.execute(select(RefreshToken))).scalars().all()
    assert len(tokens_in_db) == 1
    assert tokens_in_db[0].token_hash != old_refresh_cookie

    # Authenticated /users/me succeeds; missing auth fails.
    unauth = await client.get("/api/v1/users/me")
    assert unauth.status_code == 401

    me_res = await client.get(
        "/api/v1/users/me",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert me_res.status_code == 200
    assert me_res.json()["email"] == "rot@company.com"

    # Refresh token rotation succeeds with CSRF header.
    refresh_res = await client.post(
        "/api/v1/auth/refresh",
        headers={"X-CSRF-Token": csrf_cookie},
    )
    assert refresh_res.status_code == 200
    new_refresh_cookie = refresh_res.cookies.get("copilot_refresh_token")
    new_csrf_cookie = refresh_res.cookies.get("copilot_csrf_token")
    assert new_refresh_cookie and new_refresh_cookie != old_refresh_cookie
    assert new_csrf_cookie

    # Reusing the OLD refresh token must fail AND revoke the newly rotated active session too!
    client.cookies.clear()
    client.cookies.set("copilot_refresh_token", old_refresh_cookie, path="/api/v1/auth")
    client.cookies.set("copilot_csrf_token", new_csrf_cookie, path="/")
    reuse_res = await client.post(
        "/api/v1/auth/refresh",
        headers={"X-CSRF-Token": new_csrf_cookie},
    )
    assert reuse_res.status_code == 401

    # Confirm the newer rotated token was also revoked by reuse detection.
    client.cookies.clear()
    client.cookies.set("copilot_refresh_token", new_refresh_cookie, path="/api/v1/auth")
    client.cookies.set("copilot_csrf_token", new_csrf_cookie, path="/")
    after_reuse = await client.post(
        "/api/v1/auth/refresh",
        headers={"X-CSRF-Token": new_csrf_cookie},
    )
    assert after_reuse.status_code == 401

    # Fresh login followed by logout revokes session cleanly.
    client.cookies.clear()
    relogin = await client.post(
        "/api/v1/auth/login",
        json={"email": "rot@company.com", "password": "Password123"},
    )
    assert relogin.status_code == 200
    logout_csrf = relogin.cookies.get("copilot_csrf_token")
    assert logout_csrf

    logout_res = await client.post(
        "/api/v1/auth/logout",
        headers={"X-CSRF-Token": logout_csrf},
    )
    assert logout_res.status_code == 200

    # Refresh after logout must fail with 401.
    after_logout = await client.post(
        "/api/v1/auth/refresh",
        headers={"X-CSRF-Token": logout_csrf},
    )
    assert after_logout.status_code == 401


@pytest.mark.asyncio
async def test_rbac_admin_vs_employee_authorization(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    # Employee account
    await client.post(
        "/api/v1/auth/register",
        json={"email": "emp@company.com", "full_name": "Employee", "password": "Password123"},
    )
    emp_login = await client.post(
        "/api/v1/auth/login",
        json={"email": "emp@company.com", "password": "Password123"},
    )
    emp_token = emp_login.json()["access_token"]

    forbidden = await client.get(
        "/api/v1/users",
        headers={"Authorization": f"Bearer {emp_token}"},
    )
    assert forbidden.status_code == 403

    # Seed admin directly (simulating CLI bootstrap)
    admin = User(
        email="admin@company.com",
        full_name="Admin User",
        hashed_password=hash_password("AdminPass123"),
        role=UserRole.ADMIN,
        is_active=True,
    )
    db_session.add(admin)
    await db_session.commit()

    admin_login = await client.post(
        "/api/v1/auth/login",
        json={"email": "admin@company.com", "password": "AdminPass123"},
    )
    admin_token = admin_login.json()["access_token"]

    allowed = await client.get(
        "/api/v1/users",
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert allowed.status_code == 200
    assert allowed.json()["total"] == 2
