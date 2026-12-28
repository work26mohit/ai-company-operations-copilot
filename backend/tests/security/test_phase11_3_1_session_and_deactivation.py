"""Phase 11.3.1 security regression tests: session persistence, 401 codes, and deactivation."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from app.agents.schemas import IntentClassification, IntentType
from app.cli.seed_business_data import seed_business_dataset
from app.core.config import Settings, get_settings
from app.core.security import create_access_token, hash_password
from app.llm.gateway import (
    ChatCompletionResult,
    LiteLLMGateway,
    StructuredCompletionResult,
    TokenUsage,
)
from app.models.agent_run import AgentRun, AgentRunStatus
from app.models.approval import ApprovalRequest, ApprovalStatus
from app.models.business import SupportTicket
from app.models.conversation import ConversationMessage
from app.models.security_event import SecurityEvent
from app.models.user import User, UserRole
from app.services.approval_service import ApprovalService
from app.tools.registry import ToolRegistry
from httpx import AsyncClient
from langchain_core.messages import AIMessage
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from tests.conftest import get_test_settings


def _configure_test_settings(client: AsyncClient) -> Settings:
    base = get_test_settings()
    override = Settings(
        app_env="test",
        debug=False,
        log_level="WARNING",
        database_url=base.database_url,
        redis_url=base.redis_url,
        redis_key_prefix=base.redis_key_prefix,
        jwt_secret_key=base.jwt_secret_key,
        gemini_api_key="dummy-gemini-key",
        groq_api_key="dummy-groq-key",
        llm_primary_model="gemini/gemini-3.5-flash-lite",
        llm_fallback_model="groq/openai/gpt-oss-20b",
        llm_fallback_enabled=True,
        cookie_secure=False,
        backend_cors_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    )
    app = client._transport.app  # type: ignore[attr-defined]
    app.dependency_overrides[get_settings] = lambda: override
    return override


async def _seed_user(
    db_engine: AsyncEngine,
    *,
    email: str,
    role: UserRole,
    password: str = "StrongPass123!",  # noqa: S107
    is_active: bool = True,
    must_change_password: bool = False,
) -> User:
    factory = async_sessionmaker(bind=db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        user = User(
            email=email,
            full_name=email.split("@")[0].replace(".", " ").title(),
            hashed_password=hash_password(password),
            role=role,
            is_active=is_active,
            must_change_password=must_change_password,
            token_version=1,
        )
        session.add(user)
        await session.commit()
        await session.refresh(user)
        return user


@pytest.mark.asyncio
async def test_session_refresh_cookie_attributes_and_rotation_preserve_admin_and_employee(
    client: AsyncClient,
    db_engine: AsyncEngine,
) -> None:
    _configure_test_settings(client)
    await _seed_user(db_engine, email="persist.admin@company.com", role=UserRole.ADMIN)
    emp = await _seed_user(db_engine, email="persist.emp@company.com", role=UserRole.EMPLOYEE)
    restricted = await _seed_user(
        db_engine,
        email="persist.restricted@company.com",
        role=UserRole.EMPLOYEE,
        must_change_password=True,
    )

    # Admin login -> refresh rotation on reload (simulated via consecutive /auth/refresh calls)
    admin_login = await client.post(
        "/api/v1/auth/login",
        headers={"Origin": "http://127.0.0.1:5173"},
        json={"email": "persist.admin@company.com", "password": "StrongPass123!"},
    )
    assert admin_login.status_code == 200
    set_cookies_raw = admin_login.headers.get_list("set-cookie")
    refresh_cookie_header = next(c for c in set_cookies_raw if "copilot_refresh_token=" in c)
    csrf_cookie_header = next(c for c in set_cookies_raw if "copilot_csrf_token=" in c)
    assert "HttpOnly" in refresh_cookie_header
    assert "Path=/api/v1/auth" in refresh_cookie_header
    assert "Path=/" in csrf_cookie_header
    assert "HttpOnly" not in csrf_cookie_header

    csrf_1 = admin_login.cookies.get("copilot_csrf_token")
    old_refresh = admin_login.cookies.get("copilot_refresh_token")
    assert csrf_1 and old_refresh

    refresh_1 = await client.post(
        "/api/v1/auth/refresh",
        headers={"Origin": "http://127.0.0.1:5173", "X-CSRF-Token": csrf_1},
    )
    assert refresh_1.status_code == 200
    r1_body = refresh_1.json()
    assert r1_body["user"]["role"] == "admin"
    assert r1_body["user"]["email"] == "persist.admin@company.com"
    assert r1_body["access_token"]

    csrf_2 = refresh_1.cookies.get("copilot_csrf_token") or csrf_1
    refresh_2 = await client.post(
        "/api/v1/auth/refresh",
        headers={"Origin": "http://127.0.0.1:5173", "X-CSRF-Token": csrf_2},
    )
    assert refresh_2.status_code == 200
    me_res = await client.get(
        "/api/v1/users/me",
        headers={"Authorization": f"Bearer {refresh_2.json()['access_token']}"},
    )
    assert me_res.status_code == 200
    assert me_res.json()["role"] == "admin"

    # Replaying an already rotated refresh token must fail (401) and revoke sessions
    client.cookies.set("copilot_refresh_token", old_refresh)
    client.cookies.set("copilot_csrf_token", csrf_2)
    replay = await client.post(
        "/api/v1/auth/refresh",
        headers={"Origin": "http://127.0.0.1:5173", "X-CSRF-Token": csrf_2},
    )
    assert replay.status_code == 401

    # Employee login -> refresh rotation -> deactivation revokes refresh
    client.cookies.clear()
    emp_login = await client.post(
        "/api/v1/auth/login",
        headers={"Origin": "http://localhost:5173"},
        json={"email": emp.email, "password": "StrongPass123!"},
    )
    assert emp_login.status_code == 200
    emp_csrf = emp_login.cookies.get("copilot_csrf_token") or ""
    emp_refresh = await client.post(
        "/api/v1/auth/refresh",
        headers={"Origin": "http://localhost:5173", "X-CSRF-Token": emp_csrf},
    )
    assert emp_refresh.status_code == 200
    assert emp_refresh.json()["user"]["role"] == "employee"

    factory = async_sessionmaker(bind=db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        db_emp = (
            await session.execute(select(User).where(User.id == emp.id))
        ).scalar_one()
        db_emp.is_active = False
        await session.commit()

    emp_csrf_2 = emp_refresh.cookies.get("copilot_csrf_token") or emp_csrf
    deact_refresh = await client.post(
        "/api/v1/auth/refresh",
        headers={"Origin": "http://localhost:5173", "X-CSRF-Token": emp_csrf_2},
    )
    assert deact_refresh.status_code == 401

    # Restricted must_change_password user preserves session via refresh but stays restricted
    client.cookies.clear()
    res_login = await client.post(
        "/api/v1/auth/login",
        headers={"Origin": "http://127.0.0.1:5173"},
        json={"email": restricted.email, "password": "StrongPass123!"},
    )
    assert res_login.status_code == 200
    res_csrf = res_login.cookies.get("copilot_csrf_token") or ""
    res_refresh = await client.post(
        "/api/v1/auth/refresh",
        headers={"Origin": "http://127.0.0.1:5173", "X-CSRF-Token": res_csrf},
    )
    assert res_refresh.status_code == 200
    assert res_refresh.json()["user"]["must_change_password"] is True
    res_token = res_refresh.json()["access_token"]
    assert (
        await client.get("/api/v1/users/me", headers={"Authorization": f"Bearer {res_token}"})
    ).status_code == 200
    blocked_agent = await client.post(
        "/api/v1/agents/run",
        headers={"Authorization": f"Bearer {res_token}"},
        json={"message": "Hello"},
    )
    assert blocked_agent.status_code == 403
    assert blocked_agent.json()["code"] == "password_change_required"


@pytest.mark.asyncio
async def test_wrong_password_401_codes_are_distinct_from_expired_token_401(
    client: AsyncClient,
    db_engine: AsyncEngine,
) -> None:
    settings = _configure_test_settings(client)
    admin = await _seed_user(db_engine, email="codes.admin@company.com", role=UserRole.ADMIN)
    emp = await _seed_user(db_engine, email="codes.emp@company.com", role=UserRole.EMPLOYEE)

    emp_login = await client.post(
        "/api/v1/auth/login",
        json={"email": emp.email, "password": "StrongPass123!"},
    )
    emp_jwt = emp_login.json()["access_token"]
    emp_csrf = emp_login.cookies.get("copilot_csrf_token") or ""

    wrong_pw = await client.post(
        "/api/v1/auth/change-password",
        headers={"Authorization": f"Bearer {emp_jwt}", "X-CSRF-Token": emp_csrf},
        json={
            "current_password": "IncorrectCurrent1",
            "new_password": "NewStrongPass456",
            "confirm_password": "NewStrongPass456",
        },
    )
    assert wrong_pw.status_code == 401
    assert wrong_pw.json()["code"] == "invalid_current_password"
    # Session must remain intact after wrong current password entry
    assert (
        await client.get("/api/v1/users/me", headers={"Authorization": f"Bearer {emp_jwt}"})
    ).status_code == 200

    client.cookies.clear()
    admin_login = await client.post(
        "/api/v1/auth/login",
        json={"email": admin.email, "password": "StrongPass123!"},
    )
    admin_jwt = admin_login.json()["access_token"]
    admin_csrf = admin_login.cookies.get("copilot_csrf_token") or ""

    wrong_admin_pw = await client.post(
        f"/api/v1/admin/users/{emp.id}/reset-password",
        headers={"Authorization": f"Bearer {admin_jwt}", "X-CSRF-Token": admin_csrf},
        json={
            "admin_current_password": "WrongAdminPass1",
            "new_temporary_password": "TempUserPass789",
            "confirm_temporary_password": "TempUserPass789",
        },
    )
    assert wrong_admin_pw.status_code == 401
    assert wrong_admin_pw.json()["code"] == "invalid_admin_password"
    assert (
        await client.get("/api/v1/users/me", headers={"Authorization": f"Bearer {admin_jwt}"})
    ).status_code == 200

    # Stale token_version JWT yields authentication_failed (not password verification error)
    stale_jwt, _ = create_access_token(
        user_id=emp.id,
        role=emp.role.value,
        settings=settings,
        token_version=99,
    )
    expired_or_revoked = await client.post(
        "/api/v1/auth/change-password",
        headers={"Authorization": f"Bearer {stale_jwt}"},
        json={
            "current_password": "StrongPass123!",
            "new_password": "NewStrongPass456",
            "confirm_password": "NewStrongPass456",
        },
    )
    assert expired_or_revoked.status_code == 401
    assert expired_or_revoked.json()["code"] == "authentication_failed"


@pytest.mark.asyncio
async def test_deactivated_user_blocked_before_in_flight_sensitive_tool_and_approval_proposal(
    client: AsyncClient,
    db_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configure_test_settings(client)
    factory = async_sessionmaker(bind=db_engine, class_=AsyncSession, expire_on_commit=False)

    emp_tool = await _seed_user(
        db_engine, email="inflight.tool@company.com", role=UserRole.EMPLOYEE
    )
    emp_prop = await _seed_user(
        db_engine, email="inflight.prop@company.com", role=UserRole.EMPLOYEE
    )
    emp_post = await _seed_user(
        db_engine, email="inflight.post@company.com", role=UserRole.EMPLOYEE
    )

    async with factory() as session:
        await seed_business_dataset(db=session, owner_user_id=emp_tool.id)
        await session.commit()

    async def _deactivate_in_db(uid: uuid.UUID) -> None:
        async with factory() as session:
            db_u = (await session.execute(select(User).where(User.id == uid))).scalar_one()
            db_u.is_active = False
            db_u.token_version = int(db_u.token_version) + 1
            await session.commit()

    # Case A: Deactivated mid-flight before sensitive operations tool execution
    tok_a = (
        await client.post(
            "/api/v1/auth/login",
            json={"email": emp_tool.email, "password": "StrongPass123!"},
        )
    ).json()["access_token"]

    tool_exec_calls = 0
    orig_execute_tool = ToolRegistry.execute_tool

    async def _spy_execute_tool(self: ToolRegistry, **kwargs: Any) -> Any:
        nonlocal tool_exec_calls
        tool_exec_calls += 1
        return await orig_execute_tool(self, **kwargs)

    monkeypatch.setattr(ToolRegistry, "execute_tool", _spy_execute_tool)

    async def _fake_ops_structured(
        self: Any, messages: Any, *, schema: Any, **_kw: Any
    ) -> StructuredCompletionResult:
        return StructuredCompletionResult(
            parsed=IntentClassification(
                intent=IntentType.OPERATIONS, confidence=0.95, reason="ops"
            ),
            provider="gemini",
            model="gemini/gemini-3.5-flash-lite",
            fallback_used=False,
            token_usage=TokenUsage(10, 5, 15),
            duration_ms=2,
        )

    async def _fake_chat_deact_tool(self: Any, messages: Any, **_kw: Any) -> ChatCompletionResult:
        await _deactivate_in_db(emp_tool.id)
        return ChatCompletionResult(
            message=AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "call_lookup_1",
                        "name": "lookup_order",
                        "args": {"order_reference": "ORD-1001"},
                    }
                ],
            ),
            provider="gemini",
            model="gemini/gemini-3.5-flash-lite",
            fallback_used=False,
            token_usage=TokenUsage(12, 8, 20),
            duration_ms=3,
        )

    monkeypatch.setattr(LiteLLMGateway, "ainvoke_structured", _fake_ops_structured)
    monkeypatch.setattr(LiteLLMGateway, "ainvoke_chat", _fake_chat_deact_tool)

    res_a = await client.post(
        "/api/v1/agents/run",
        headers={"Authorization": f"Bearer {tok_a}"},
        json={"message": "Check order ORD-1001"},
    )
    assert res_a.status_code == 403
    assert res_a.json()["code"] == "user_account_inactive"
    assert tool_exec_calls == 0

    async with factory() as session:
        runs_a = (
            await session.execute(select(AgentRun).where(AgentRun.owner_user_id == emp_tool.id))
        ).scalars().all()
        assert len(runs_a) == 1
        assert runs_a[0].execution_status == AgentRunStatus.FAILED.value
        assert runs_a[0].safe_error_category == "user_account_inactive"
        sec_a = (
            await session.execute(
                select(SecurityEvent).where(
                    SecurityEvent.user_id == emp_tool.id,
                    SecurityEvent.policy_id == "sec.agent.deactivated_user",
                )
            )
        ).scalars().all()
        assert len(sec_a) >= 1

    # Case B: Deactivated mid-flight before approval proposal/creation
    tok_b = (
        await client.post(
            "/api/v1/auth/login",
            json={"email": emp_prop.email, "password": "StrongPass123!"},
        )
    ).json()["access_token"]

    async def _fake_chat_deact_proposal(
        self: Any, messages: Any, **_kw: Any
    ) -> ChatCompletionResult:
        await _deactivate_in_db(emp_prop.id)
        return ChatCompletionResult(
            message=AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "call_prop_1",
                        "name": "create_support_ticket",
                        "args": {
                            "customer_reference": "CUST-1001",
                            "subject": "Should be blocked",
                            "description": "User deactivated mid-flight.",
                            "priority": "low",
                        },
                    }
                ],
            ),
            provider="gemini",
            model="gemini/gemini-3.5-flash-lite",
            fallback_used=False,
            token_usage=TokenUsage(10, 6, 16),
            duration_ms=2,
        )

    monkeypatch.setattr(LiteLLMGateway, "ainvoke_chat", _fake_chat_deact_proposal)
    res_b = await client.post(
        "/api/v1/agents/run",
        headers={"Authorization": f"Bearer {tok_b}"},
        json={"message": "Create support ticket for CUST-1001"},
    )
    assert res_b.status_code == 403
    assert res_b.json()["code"] == "user_account_inactive"

    async with factory() as session:
        app_cnt = (
            await session.execute(
                select(func.count()).select_from(ApprovalRequest).where(
                    ApprovalRequest.owner_user_id == emp_prop.id
                )
            )
        ).scalar_one()
        assert app_cnt == 0

    # Case C: Deactivated during final tool-less LLM HTTP response call blocks commit
    tok_c = (
        await client.post(
            "/api/v1/auth/login",
            json={"email": emp_post.email, "password": "StrongPass123!"},
        )
    ).json()["access_token"]

    async def _fake_general_structured(
        self: Any, messages: Any, *, schema: Any, **_kw: Any
    ) -> StructuredCompletionResult:
        return StructuredCompletionResult(
            parsed=IntentClassification(
                intent=IntentType.GENERAL, confidence=0.95, reason="general"
            ),
            provider="gemini",
            model="gemini/gemini-3.5-flash-lite",
            fallback_used=False,
            token_usage=TokenUsage(8, 4, 12),
            duration_ms=2,
        )

    async def _fake_chat_deact_final(self: Any, messages: Any, **_kw: Any) -> ChatCompletionResult:
        await _deactivate_in_db(emp_post.id)
        return ChatCompletionResult(
            message=AIMessage(content="Draft answer that must not commit"),
            provider="gemini",
            model="gemini/gemini-3.5-flash-lite",
            fallback_used=False,
            token_usage=TokenUsage(8, 6, 14),
            duration_ms=2,
        )

    monkeypatch.setattr(LiteLLMGateway, "ainvoke_structured", _fake_general_structured)
    monkeypatch.setattr(LiteLLMGateway, "ainvoke_chat", _fake_chat_deact_final)

    res_c = await client.post(
        "/api/v1/agents/run",
        headers={"Authorization": f"Bearer {tok_c}"},
        json={"message": "Hello assistant"},
    )
    assert res_c.status_code == 403
    assert res_c.json()["code"] == "user_account_inactive"
    async with factory() as session:
        msg_cnt = (
            await session.execute(select(func.count()).select_from(ConversationMessage))
        ).scalar_one()
        assert msg_cnt == 0


@pytest.mark.asyncio
async def test_deactivated_requester_or_admin_cannot_execute_or_resume_pending_approval(
    client: AsyncClient,
    db_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = _configure_test_settings(client)
    factory = async_sessionmaker(bind=db_engine, class_=AsyncSession, expire_on_commit=False)

    emp = await _seed_user(db_engine, email="app.emp@company.com", role=UserRole.EMPLOYEE)
    admin = await _seed_user(db_engine, email="app.admin@company.com", role=UserRole.ADMIN)

    async with factory() as session:
        await seed_business_dataset(db=session, owner_user_id=emp.id)
        await session.commit()

    emp_tok = (
        await client.post(
            "/api/v1/auth/login",
            json={"email": emp.email, "password": "StrongPass123!"},
        )
    ).json()["access_token"]
    admin_tok = (
        await client.post(
            "/api/v1/auth/login",
            json={"email": admin.email, "password": "StrongPass123!"},
        )
    ).json()["access_token"]

    async def _fake_ops_structured(
        self: Any, messages: Any, *, schema: Any, **_kw: Any
    ) -> StructuredCompletionResult:
        return StructuredCompletionResult(
            parsed=IntentClassification(
                intent=IntentType.OPERATIONS, confidence=0.95, reason="ops"
            ),
            provider="gemini",
            model="gemini/gemini-3.5-flash-lite",
            fallback_used=False,
            token_usage=TokenUsage(10, 5, 15),
            duration_ms=2,
        )

    async def _fake_chat_ticket(self: Any, messages: Any, **_kw: Any) -> ChatCompletionResult:
        return ChatCompletionResult(
            message=AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "call_tkt_1",
                        "name": "create_support_ticket",
                        "args": {
                            "customer_reference": "CUST-1001",
                            "subject": "Pending approval before deactivation",
                            "description": "Created before employee was deactivated.",
                            "priority": "medium",
                        },
                    }
                ],
            ),
            provider="gemini",
            model="gemini/gemini-3.5-flash-lite",
            fallback_used=False,
            token_usage=TokenUsage(12, 8, 20),
            duration_ms=3,
        )

    monkeypatch.setattr(LiteLLMGateway, "ainvoke_structured", _fake_ops_structured)
    monkeypatch.setattr(LiteLLMGateway, "ainvoke_chat", _fake_chat_ticket)

    run_res = await client.post(
        "/api/v1/agents/run",
        headers={"Authorization": f"Bearer {emp_tok}"},
        json={"message": "Create a support ticket for CUST-1001"},
    )
    assert run_res.status_code == 200
    approval_id = run_res.json()["pending_approval"]["id"]

    # Admin deactivates employee while approval request is pending
    deact_res = await client.patch(
        f"/api/v1/admin/users/{emp.id}/status",
        headers={"Authorization": f"Bearer {admin_tok}"},
        json={"is_active": False},
    )
    assert deact_res.status_code == 200

    # Approving must fail and must NOT create any SupportTicket
    approve_res = await client.post(
        f"/api/v1/approvals/{approval_id}/approve",
        headers={"Authorization": f"Bearer {admin_tok}"},
        json={},
    )
    assert approve_res.status_code == 409

    # Even if an approval row was manually marked 'approved', execution revalidation blocks it
    async with factory() as session:
        req = (
            await session.execute(
                select(ApprovalRequest).where(ApprovalRequest.id == uuid.UUID(approval_id))
            )
        ).scalar_one()
        req.status = ApprovalStatus.APPROVED.value
        req.decided_by_user_id = admin.id
        await session.commit()

        svc = ApprovalService(db=session, settings=settings)
        ok, err = await svc.revalidate_existing_approval(approval_id=uuid.UUID(approval_id))
        assert ok is False
        assert err and "inactive" in err.lower()

        ticket_cnt = (
            await session.execute(
                select(func.count())
                .select_from(SupportTicket)
                .where(SupportTicket.source_approval_id == uuid.UUID(approval_id))
            )
        ).scalar_one()
        assert ticket_cnt == 0
