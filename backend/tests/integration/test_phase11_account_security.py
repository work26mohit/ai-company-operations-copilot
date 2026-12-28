"""Integration tests for Phase 11 account security, forced password change, and admin users."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from app.core.config import Settings
from app.core.security import hash_password
from app.models.agent_run import AgentRun
from app.models.approval import ApprovalActionType, ApprovalRequest, ApprovalRiskLevel
from app.models.conversation import Conversation
from app.models.document import Document, DocumentProcessingStatus
from app.models.refresh_token import RefreshToken
from app.models.security_event import SecurityEvent
from app.models.user import User, UserRole
from app.schemas.auth import ChangePasswordRequest
from app.services.auth_service import AuthService
from app.services.ingestion_service import IngestionPipelineService
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from sqlalchemy.orm import Session, sessionmaker
from tests.conftest import get_test_settings


async def _create_user_in_db(
    db: AsyncSession,
    *,
    email: str,
    full_name: str,
    password: str,
    role: UserRole = UserRole.EMPLOYEE,
    is_active: bool = True,
    must_change_password: bool = False,
) -> User:
    user = User(
        email=email.strip().lower(),
        full_name=full_name,
        hashed_password=hash_password(password),
        role=role,
        is_active=is_active,
        must_change_password=must_change_password,
        token_version=1,
    )
    db.add(user)
    await db.commit()
    await db.refresh(user)
    return user


async def _login(client: AsyncClient, *, email: str, password: str) -> tuple[str, dict[str, str]]:
    client.cookies.clear()
    res = await client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert res.status_code == 200, res.text
    token = res.json()["access_token"]
    csrf = res.cookies.get("copilot_csrf_token") or ""
    # Clear shared client cookie jar for X-CSRF-Token multi-actor safety unless caller uses refresh.
    # For Bearer-authenticated calls, verify_csrf_if_cookie_present skips double-submit when
    # cookie_csrf is absent and X-CSRF-Token is not sent; sending Bearer without stale cookies
    # avoids cross-user CSRF cookie collisions on a shared AsyncClient.
    return token, {"Authorization": f"Bearer {token}", "X-CSRF-Token": csrf}


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.asyncio
async def test_admin_and_employee_change_password_and_session_invalidation(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    admin = await _create_user_in_db(
        db_session,
        email="admin.p11@company.com",
        full_name="Admin User",
        password="AdminPass123",
        role=UserRole.ADMIN,
    )
    emp = await _create_user_in_db(
        db_session,
        email="emp.p11@company.com",
        full_name="Employee User",
        password="EmpPass123",
        role=UserRole.EMPLOYEE,
    )

    # Unauthenticated request rejected.
    unauth = await client.post(
        "/api/v1/auth/change-password",
        json={
            "current_password": "EmpPass123",
            "new_password": "NewEmpPass456",
            "confirm_password": "NewEmpPass456",
        },
    )
    assert unauth.status_code == 401

    for account, old_pw, new_pw in (
        (admin, "AdminPass123", "AdminNewPass456"),
        (emp, "EmpPass123", "EmpNewPass456"),
    ):
        old_token, headers = await _login(client, email=account.email, password=old_pw)

        # Wrong current password rejected.
        wrong_cur = await client.post(
            "/api/v1/auth/change-password",
            headers=headers,
            json={
                "current_password": "WrongPassword1",
                "new_password": new_pw,
                "confirm_password": new_pw,
            },
        )
        assert wrong_cur.status_code == 401

        # Confirmation mismatch rejected.
        mismatch = await client.post(
            "/api/v1/auth/change-password",
            headers=headers,
            json={
                "current_password": old_pw,
                "new_password": new_pw,
                "confirm_password": "DifferentPass999",
            },
        )
        assert mismatch.status_code == 422

        # Weak password rejected.
        weak = await client.post(
            "/api/v1/auth/change-password",
            headers=headers,
            json={
                "current_password": old_pw,
                "new_password": "onlyletters",
                "confirm_password": "onlyletters",
            },
        )
        assert weak.status_code == 422

        # Password reuse rejected.
        reuse = await client.post(
            "/api/v1/auth/change-password",
            headers=headers,
            json={
                "current_password": old_pw,
                "new_password": old_pw,
                "confirm_password": old_pw,
            },
        )
        assert reuse.status_code == 400
        assert reuse.json()["code"] == "password_reuse"

        # Successful change.
        changed = await client.post(
            "/api/v1/auth/change-password",
            headers=headers,
            json={
                "current_password": old_pw,
                "new_password": new_pw,
                "confirm_password": new_pw,
            },
        )
        assert changed.status_code == 200

        # Old access token invalidated immediately (token_version bumped).
        me_old = await client.get(
            "/api/v1/users/me",
            headers={"Authorization": f"Bearer {old_token}"},
        )
        assert me_old.status_code == 401

        # Old refresh cookie cannot refresh.
        ref_res = await client.post(
            "/api/v1/auth/refresh",
            headers={"X-CSRF-Token": headers["X-CSRF-Token"]},
        )
        assert ref_res.status_code == 401

        # Old password fails; new password authenticates cleanly.
        bad_login = await client.post(
            "/api/v1/auth/login",
            json={"email": account.email, "password": old_pw},
        )
        assert bad_login.status_code == 401

        new_token, _ = await _login(client, email=account.email, password=new_pw)
        me_new = await client.get(
            "/api/v1/users/me",
            headers={"Authorization": f"Bearer {new_token}"},
        )
        assert me_new.status_code == 200

        # Verify refresh tokens in DB are revoked except the newest login session.
        tokens = (
            await db_session.execute(
                select(RefreshToken).where(RefreshToken.user_id == account.id)
            )
        ).scalars().all()
        active_tokens = [t for t in tokens if t.revoked_at is None]
        assert len(active_tokens) == 1


@pytest.mark.asyncio
async def test_concurrent_password_change_and_refresh_handled_safely(
    db_engine: AsyncEngine,
    db_session: AsyncSession,
) -> None:
    user = await _create_user_in_db(
        db_session,
        email="race@company.com",
        full_name="Race Check",
        password="StartPass123",
    )
    settings = get_test_settings()
    factory = async_sessionmaker(bind=db_engine, class_=AsyncSession, expire_on_commit=False)

    async with factory() as s_login:
        auth = AuthService(s_login, settings)
        from app.schemas.auth import LoginRequest

        login_res, raw_refresh = await auth.login(
            LoginRequest(email="race@company.com", password="StartPass123")
        )
        initial_access = login_res.access_token

    async def _do_change() -> str:
        async with factory() as s1:
            await AuthService(s1, settings).change_password(
                user_id=user.id,
                payload=ChangePasswordRequest(
                    current_password="StartPass123",
                    new_password="ChangedPass456",
                    confirm_password="ChangedPass456",
                ),
            )
            return "changed"

    async def _do_refresh() -> str:
        async with factory() as s2:
            try:
                await AuthService(s2, settings).refresh_session(raw_refresh)
                return "refreshed_before_change"
            except Exception:
                return "rejected"

    change_outcome, refresh_outcome = await asyncio.gather(_do_change(), _do_refresh())
    assert change_outcome == "changed"
    assert refresh_outcome in {"refreshed_before_change", "rejected"}

    # Regardless of serialization order, user's token_version >= 2 and initial access token fails,
    # and if refresh lost the race all tokens are revoked; if refresh won before change_password,
    # change_password locked the user row after it and revoked ALL refresh tokens including rotated!
    async with factory() as verify_sess:
        refreshed_user = (
            await verify_sess.execute(select(User).where(User.id == user.id))
        ).scalar_one()
        assert refreshed_user.token_version >= 2
        from app.core.security import decode_access_token

        decoded = decode_access_token(initial_access, settings)
        assert decoded.token_version != refreshed_user.token_version

        rows = (
            await verify_sess.execute(
                select(RefreshToken).where(
                    RefreshToken.user_id == user.id,
                    RefreshToken.revoked_at.is_(None),
                )
            )
        ).scalars().all()
        assert rows == []


@pytest.mark.asyncio
async def test_admin_employee_management_create_list_search_pagination_and_rbac(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    admin = await _create_user_in_db(
        db_session,
        email="mgr.admin@company.com",
        full_name="Manager Admin",
        password="AdminPass123",
        role=UserRole.ADMIN,
    )
    emp = await _create_user_in_db(
        db_session,
        email="existing.emp@company.com",
        full_name="Existing Employee",
        password="EmpPass123",
        role=UserRole.EMPLOYEE,
    )
    admin_token, _ = await _login(client, email=admin.email, password="AdminPass123")
    emp_token, _ = await _login(client, email=emp.email, password="EmpPass123")
    client.cookies.clear()
    admin_headers = _bearer(admin_token)
    emp_headers = _bearer(emp_token)

    # Employee cannot create or list users via admin endpoints.
    emp_list = await client.get("/api/v1/admin/users", headers=emp_headers)
    assert emp_list.status_code == 403
    emp_create = await client.post(
        "/api/v1/admin/users",
        headers=emp_headers,
        json={
            "full_name": "Rogue Employee",
            "email": "rogue@company.com",
            "temporary_password": "TempPass123",
            "confirm_temporary_password": "TempPass123",
        },
    )
    assert emp_create.status_code == 403

    # Role escalation payload rejected strictly.
    escalation = await client.post(
        "/api/v1/admin/users",
        headers=admin_headers,
        json={
            "full_name": "Escalated User",
            "email": "esc@company.com",
            "temporary_password": "TempPass123",
            "confirm_temporary_password": "TempPass123",
            "role": "admin",
        },
    )
    assert escalation.status_code == 422

    # Admin creates employee; email normalized, role fixed to employee, must_change_password=True.
    created = await client.post(
        "/api/v1/admin/users",
        headers=admin_headers,
        json={
            "full_name": "  Jordan   Taylor ",
            "email": "Jordan.Taylor@Company.COM",
            "temporary_password": "TempPass123",
            "confirm_temporary_password": "TempPass123",
            "must_change_password": True,
        },
    )
    assert created.status_code == 201, created.text
    c_body = created.json()
    assert c_body["email"] == "jordan.taylor@company.com"
    assert c_body["full_name"] == "Jordan Taylor"
    assert c_body["role"] == "employee"
    assert c_body["is_active"] is True
    assert c_body["must_change_password"] is True
    assert "hashed_password" not in c_body
    assert "token_version" not in c_body
    assert "temporary_password" not in c_body

    # Duplicate email (mixed case) rejected with 409.
    dup = await client.post(
        "/api/v1/admin/users",
        headers=admin_headers,
        json={
            "full_name": "Duplicate Taylor",
            "email": "jordan.taylor@company.com",
            "temporary_password": "TempPass123",
            "confirm_temporary_password": "TempPass123",
        },
    )
    assert dup.status_code == 409

    # Create a second employee for search/pagination checks.
    await client.post(
        "/api/v1/admin/users",
        headers=admin_headers,
        json={
            "full_name": "Sam Rivera",
            "email": "sam.rivera@company.com",
            "temporary_password": "TempPass456",
            "confirm_temporary_password": "TempPass456",
            "must_change_password": False,
        },
    )

    # Pagination & search & sensitive field exclusion.
    page1 = await client.get(
        "/api/v1/admin/users",
        headers=admin_headers,
        params={"limit": 2, "offset": 0, "status": "all"},
    )
    assert page1.status_code == 200
    p1 = page1.json()
    assert p1["total"] == 4
    assert len(p1["items"]) == 2
    for row in p1["items"]:
        assert "hashed_password" not in row
        assert "token_version" not in row
        assert "refresh_tokens" not in row

    search_res = await client.get(
        "/api/v1/admin/users",
        headers=admin_headers,
        params={"search": "Jordan"},
    )
    assert search_res.status_code == 200
    assert search_res.json()["total"] == 1
    assert search_res.json()["items"][0]["email"] == "jordan.taylor@company.com"

    # LIKE wildcard character escaping (should not match everything on "%").
    wildcard_res = await client.get(
        "/api/v1/admin/users",
        headers=admin_headers,
        params={"search": "%"},
    )
    assert wildcard_res.status_code == 200
    assert wildcard_res.json()["total"] == 0

    # Invalid pagination bounds rejected.
    bad_limit = await client.get(
        "/api/v1/admin/users",
        headers=admin_headers,
        params={"limit": 500},
    )
    assert bad_limit.status_code == 422


@pytest.mark.asyncio
async def test_employee_deactivation_reactivation_protects_admins_and_preserves_records(
    client: AsyncClient,
    db_engine: AsyncEngine,
    db_session: AsyncSession,
    tmp_path: Path,
) -> None:
    admin1 = await _create_user_in_db(
        db_session,
        email="admin1@company.com",
        full_name="Admin One",
        password="AdminPass123",
        role=UserRole.ADMIN,
    )
    admin2 = await _create_user_in_db(
        db_session,
        email="admin2@company.com",
        full_name="Admin Two",
        password="AdminPass123",
        role=UserRole.ADMIN,
    )
    emp = await _create_user_in_db(
        db_session,
        email="emp.status@company.com",
        full_name="Status Employee",
        password="EmpPass123",
        role=UserRole.EMPLOYEE,
    )

    # Seed employee document, conversation, and pending approval to verify preservation & blocking.
    doc = Document(
        owner_user_id=emp.id,
        original_filename="policy.txt",
        sanitized_filename="policy.txt",
        file_type="txt",
        mime_type="text/plain",
        file_size=32,
        sha256_checksum="a" * 64,
        storage_key=f"users/{emp.id}/policy.txt",
        processing_status=DocumentProcessingStatus.QUEUED,
    )
    conv = Conversation(
        owner_user_id=emp.id,
        thread_id="thread-status-test",
        title="Saved Chat",
    )
    run = AgentRun(
        owner_user_id=emp.id,
        workflow_name="operations_agent",
        execution_status="awaiting_approval",
        requested_model="gemini/gemini-3.5-flash-lite",
    )
    db_session.add_all([doc, conv, run])
    await db_session.flush()
    approval = ApprovalRequest(
        owner_user_id=emp.id,
        conversation_id=conv.id,
        agent_run_id=run.id,
        thread_id="thread-status-test",
        action_type=ApprovalActionType.REQUEST_REFUND.value,
        action_payload={"order_reference": "ORD-1001", "amount": "10.00", "currency": "USD"},
        action_summary="Refund 10.00 USD",
        risk_level=ApprovalRiskLevel.HIGH.value,
        expires_at=datetime.now(UTC) + timedelta(hours=12),
    )
    db_session.add(approval)
    await db_session.commit()

    admin_token, admin_login_headers = await _login(
        client, email=admin1.email, password="AdminPass123"
    )
    emp_token, emp_headers = await _login(client, email=emp.email, password="EmpPass123")
    emp_refresh_cookie = client.cookies.get("copilot_refresh_token") or ""
    emp_csrf_cookie = client.cookies.get("copilot_csrf_token") or ""
    client.cookies.clear()
    admin_headers = _bearer(admin_token)
    _ = admin_login_headers

    # Employee cannot modify status.
    emp_forbidden = await client.patch(
        f"/api/v1/admin/users/{emp.id}/status",
        headers=_bearer(emp_token),
        json={"is_active": False},
    )
    assert emp_forbidden.status_code == 403

    # Admin cannot deactivate self or other admin accounts.
    self_deact = await client.patch(
        f"/api/v1/admin/users/{admin1.id}/status",
        headers=admin_headers,
        json={"is_active": False},
    )
    assert self_deact.status_code == 403
    other_admin = await client.patch(
        f"/api/v1/admin/users/{admin2.id}/status",
        headers=admin_headers,
        json={"is_active": False},
    )
    assert other_admin.status_code == 403

    # Deactivate employee.
    deact = await client.patch(
        f"/api/v1/admin/users/{emp.id}/status",
        headers=admin_headers,
        json={"is_active": False},
    )
    assert deact.status_code == 200
    assert deact.json()["is_active"] is False

    # Existing employee access token and refresh fail; login fails.
    assert (
        await client.get("/api/v1/users/me", headers={"Authorization": f"Bearer {emp_token}"})
    ).status_code == 401
    client.cookies.set("copilot_refresh_token", emp_refresh_cookie)
    client.cookies.set("copilot_csrf_token", emp_csrf_cookie)
    assert (
        await client.post(
            "/api/v1/auth/refresh",
            headers={"X-CSRF-Token": emp_headers["X-CSRF-Token"]},
        )
    ).status_code == 401
    client.cookies.clear()
    assert (
        await client.post("/api/v1/auth/login", json={"email": emp.email, "password": "EmpPass123"})
    ).status_code == 401

    # Pending approval belonging to deactivated employee cannot be approved.
    approve_blocked = await client.post(
        f"/api/v1/approvals/{approval.id}/approve",
        headers=admin_headers,
        json={"reason": "Should fail for inactive owner"},
    )
    assert approve_blocked.status_code == 409

    # Queued background ingestion for deactivated owner stops safely without deleting document.
    sync_engine = db_engine.sync_engine
    from sqlalchemy import create_engine

    settings = get_test_settings(data_dir=tmp_path / "ing_data")
    sync_eng = create_engine(settings.sync_database_url)
    try:
        sync_sf = sessionmaker(bind=sync_eng, class_=Session, expire_on_commit=False)
        pipeline = IngestionPipelineService(session_factory=sync_sf, settings=settings)
        ing_status = pipeline.process_document(document_id=doc.id)
        assert ing_status == DocumentProcessingStatus.FAILED
    finally:
        sync_eng.dispose()
    _ = sync_engine

    # Records preserved in DB.
    await db_session.refresh(doc)
    await db_session.refresh(conv)
    assert doc.processing_status == DocumentProcessingStatus.FAILED
    assert doc.processing_error == "Owner account is inactive."
    assert conv.title == "Saved Chat"

    # Reactivate employee -> old token STILL rejected (sessions stay revoked), new login succeeds.
    react = await client.patch(
        f"/api/v1/admin/users/{emp.id}/status",
        headers=admin_headers,
        json={"is_active": True},
    )
    assert react.status_code == 200
    assert react.json()["is_active"] is True
    assert (
        await client.get("/api/v1/users/me", headers={"Authorization": f"Bearer {emp_token}"})
    ).status_code == 401
    new_emp_token, _ = await _login(client, email=emp.email, password="EmpPass123")
    assert (
        await client.get(
            "/api/v1/users/me", headers={"Authorization": f"Bearer {new_emp_token}"}
        )
    ).status_code == 200


@pytest.mark.asyncio
async def test_admin_reset_password_and_forced_password_change_enforcement(
    client: AsyncClient,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    admin = await _create_user_in_db(
        db_session,
        email="reset.admin@company.com",
        full_name="Reset Admin",
        password="AdminPass123",
        role=UserRole.ADMIN,
    )
    admin2 = await _create_user_in_db(
        db_session,
        email="reset.admin2@company.com",
        full_name="Other Admin",
        password="AdminPass123",
        role=UserRole.ADMIN,
    )
    emp = await _create_user_in_db(
        db_session,
        email="reset.emp@company.com",
        full_name="Reset Employee",
        password="InitialEmp123",
        role=UserRole.EMPLOYEE,
    )

    admin_token, _ = await _login(client, email=admin.email, password="AdminPass123")
    emp_old_token, emp_old_headers = await _login(
        client, email=emp.email, password="InitialEmp123"
    )
    emp_old_refresh = client.cookies.get("copilot_refresh_token") or ""
    emp_old_csrf = client.cookies.get("copilot_csrf_token") or ""
    client.cookies.clear()
    admin_headers = _bearer(admin_token)

    # Employee cannot reset another user's password.
    emp_reset = await client.post(
        f"/api/v1/admin/users/{emp.id}/reset-password",
        headers=_bearer(emp_old_token),
        json={
            "admin_current_password": "InitialEmp123",
            "new_temporary_password": "TempPass999",
            "confirm_temporary_password": "TempPass999",
        },
    )
    assert emp_reset.status_code == 403

    # Admin cannot reset another admin's password.
    reset_admin_target = await client.post(
        f"/api/v1/admin/users/{admin2.id}/reset-password",
        headers=admin_headers,
        json={
            "admin_current_password": "AdminPass123",
            "new_temporary_password": "TempPass999",
            "confirm_temporary_password": "TempPass999",
        },
    )
    assert reset_admin_target.status_code == 403

    # Wrong admin current password rejected with 401.
    wrong_admin_pw = await client.post(
        f"/api/v1/admin/users/{emp.id}/reset-password",
        headers=admin_headers,
        json={
            "admin_current_password": "WrongAdminPassword1",
            "new_temporary_password": "TempPass999",
            "confirm_temporary_password": "TempPass999",
        },
    )
    assert wrong_admin_pw.status_code == 401

    # Admin resets employee password cleanly.
    reset_ok = await client.post(
        f"/api/v1/admin/users/{emp.id}/reset-password",
        headers=admin_headers,
        json={
            "admin_current_password": "AdminPass123",
            "new_temporary_password": "TempReset999",
            "confirm_temporary_password": "TempReset999",
        },
    )
    assert reset_ok.status_code == 200
    r_body = reset_ok.json()
    assert r_body["user"]["must_change_password"] is True
    assert "TempReset999" not in reset_ok.text
    assert "hashed_password" not in r_body["user"]

    # Old employee access & refresh tokens invalidated; old password rejected.
    assert (
        await client.get("/api/v1/users/me", headers={"Authorization": f"Bearer {emp_old_token}"})
    ).status_code == 401
    client.cookies.set("copilot_refresh_token", emp_old_refresh)
    client.cookies.set("copilot_csrf_token", emp_old_csrf)
    assert (
        await client.post(
            "/api/v1/auth/refresh",
            headers={"X-CSRF-Token": emp_old_headers["X-CSRF-Token"]},
        )
    ).status_code == 401
    client.cookies.clear()
    assert (
        await client.post(
            "/api/v1/auth/login",
            json={"email": emp.email, "password": "InitialEmp123"},
        )
    ).status_code == 401

    # Temporary password authenticates with must_change_password=True.
    temp_token, temp_headers = await _login(client, email=emp.email, password="TempReset999")
    me_restricted = await client.get("/api/v1/users/me", headers=temp_headers)
    assert me_restricted.status_code == 200
    assert me_restricted.json()["must_change_password"] is True

    # Forced password change restricts all business/AI/document/conversation/operations endpoints.
    for method, path, body in (
        ("GET", "/api/v1/documents", None),
        ("GET", "/api/v1/conversations", None),
        ("GET", "/api/v1/approvals", None),
        ("GET", "/api/v1/research", None),
        ("GET", "/api/v1/agents/capabilities", None),
        ("POST", "/api/v1/agents/run", {"message": "hello"}),
        ("POST", "/api/v1/retrieval/search", {"query": "leave policy"}),
    ):
        resp = await client.request(method, path, headers=temp_headers, json=body)
        assert resp.status_code == 403, f"Expected 403 for {method} {path}, got {resp.status_code}"
        assert resp.json()["code"] == "password_change_required"

    # Refreshing token cannot bypass password_change_required restriction.
    ref_res = await client.post(
        "/api/v1/auth/refresh",
        headers={"X-CSRF-Token": temp_headers["X-CSRF-Token"]},
    )
    assert ref_res.status_code == 200
    assert ref_res.json()["user"]["must_change_password"] is True
    refreshed_token = ref_res.json()["access_token"]
    refreshed_csrf = ref_res.cookies.get("copilot_csrf_token") or ""
    assert (
        await client.get(
            "/api/v1/documents",
            headers={"Authorization": f"Bearer {refreshed_token}"},
        )
    ).status_code == 403

    # Restricted user changes password -> clears flag and unlocks workspace after re-login.
    cp_res = await client.post(
        "/api/v1/auth/change-password",
        headers={
            "Authorization": f"Bearer {refreshed_token}",
            "X-CSRF-Token": refreshed_csrf,
        },
        json={
            "current_password": "TempReset999",
            "new_password": "MyFinalPass789",
            "confirm_password": "MyFinalPass789",
        },
    )
    assert cp_res.status_code == 200

    # Prior restricted token is now revoked (401).
    assert (
        await client.get("/api/v1/users/me", headers={"Authorization": f"Bearer {temp_token}"})
    ).status_code == 401

    final_token, final_headers = await _login(client, email=emp.email, password="MyFinalPass789")
    docs_ok = await client.get("/api/v1/documents", headers=final_headers)
    assert docs_ok.status_code == 200
    me_ok = await client.get("/api/v1/users/me", headers={"Authorization": f"Bearer {final_token}"})
    assert me_ok.json()["must_change_password"] is False

    # Audit events recorded with actor_user_id and user_id and zero secrets.
    events = (
        await db_session.execute(
            select(SecurityEvent).order_by(SecurityEvent.created_at.asc())
        )
    ).scalars().all()
    reasons = [e.reason_code for e in events]
    assert "invalid_admin_password" in reasons
    assert "employee_password_reset" in reasons
    assert "password_changed" in reasons
    reset_evt = next(e for e in events if e.reason_code == "employee_password_reset")
    assert reset_evt.actor_user_id == admin.id
    assert reset_evt.user_id == emp.id

    # Verify production registration policy remains disabled when allow_public_registration=False.
    monkeypatch.setattr(Settings, "is_public_registration_allowed", property(lambda _self: False))
    reg_disabled = await client.post(
        "/api/v1/auth/register",
        json={
            "email": "blocked@company.com",
            "full_name": "Blocked User",
            "password": "Password123",
        },
    )
    assert reg_disabled.status_code == 403
    assert reg_disabled.json()["code"] == "registration_disabled"
