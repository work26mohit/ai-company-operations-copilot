"""Security tests for Phase 6 conversation isolation, separation of duties, expiry, & CSRF."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from app.agents.schemas import IntentClassification, IntentType
from app.cli.seed_business_data import seed_business_dataset
from app.core.config import Settings
from app.core.security import hash_password
from app.llm.gateway import (
    ChatCompletionResult,
    LiteLLMGateway,
    StructuredCompletionResult,
    TokenUsage,
)
from app.models.approval import ApprovalActionType, ApprovalRequest, ApprovalStatus
from app.models.user import User, UserRole
from httpx import AsyncClient
from langchain_core.messages import AIMessage
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker


def _override_settings(client: AsyncClient) -> None:
    from app.core.config import get_settings
    from tests.conftest import get_test_settings

    base = get_test_settings()
    override = Settings(
        app_env="test",
        debug=False,
        log_level="WARNING",
        database_url=base.database_url,
        redis_url=base.redis_url,
        jwt_secret_key=base.jwt_secret_key,
        gemini_api_key="dummy-gemini-key",
        groq_api_key="dummy-groq-key",
        llm_primary_model="gemini/gemini-3.5-flash-lite",
        llm_fallback_model="groq/openai/gpt-oss-20b",
        llm_fallback_enabled=True,
        cookie_secure=False,
        backend_cors_origins=["http://localhost:5173"],
    )
    app = client._transport.app  # type: ignore[attr-defined]
    app.dependency_overrides[get_settings] = lambda: override


async def _create_and_login(
    client: AsyncClient,
    db_engine: AsyncEngine,
    *,
    email: str,
    role: UserRole,
) -> tuple[uuid.UUID, str]:
    factory = async_sessionmaker(bind=db_engine, class_=AsyncSession, expire_on_commit=False)
    uid = uuid.uuid4()
    async with factory() as session:
        session.add(
            User(
                id=uid,
                email=email,
                full_name=email.split("@")[0],
                hashed_password=hash_password("StrongPass123!"),
                role=role,
                is_active=True,
            )
        )
        await session.commit()

    login = await client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": "StrongPass123!"},
    )
    assert login.status_code == 200
    return uid, str(login.json()["access_token"])


@pytest.mark.asyncio
async def test_conversation_privacy_blocks_other_employees_and_admins(
    client: AsyncClient,
    db_engine: AsyncEngine,
) -> None:
    _override_settings(client)
    _, emp_a_tok = await _create_and_login(
        client, db_engine, email="conv-a@example.com", role=UserRole.EMPLOYEE
    )
    _, emp_b_tok = await _create_and_login(
        client, db_engine, email="conv-b@example.com", role=UserRole.EMPLOYEE
    )
    _, admin_tok = await _create_and_login(
        client, db_engine, email="conv-admin@example.com", role=UserRole.ADMIN
    )

    c_res = await client.post(
        "/api/v1/conversations",
        headers={"Authorization": f"Bearer {emp_a_tok}"},
        json={"title": "Confidential A"},
    )
    assert c_res.status_code == 201
    conv_id = c_res.json()["id"]
    # Internal checkpoint thread_id is never exposed on public API
    assert "thread_id" not in c_res.json()

    # Employee B cannot view, rename, archive, or append to A's conversation
    assert (
        await client.get(
            f"/api/v1/conversations/{conv_id}",
            headers={"Authorization": f"Bearer {emp_b_tok}"},
        )
    ).status_code == 404
    assert (
        await client.patch(
            f"/api/v1/conversations/{conv_id}",
            headers={"Authorization": f"Bearer {emp_b_tok}"},
            json={"title": "Hacked"},
        )
    ).status_code == 404

    # Even Admin oversight cannot read another user's private conversation content
    assert (
        await client.get(
            f"/api/v1/conversations/{conv_id}",
            headers={"Authorization": f"Bearer {admin_tok}"},
        )
    ).status_code == 404
    assert (
        await client.post(
            "/api/v1/agents/run",
            headers={"Authorization": f"Bearer {admin_tok}"},
            json={"conversation_id": conv_id, "message": "Read A thread"},
        )
    ).status_code == 404

    # Server forbids extra identity fields on /agents/run
    forged = await client.post(
        "/api/v1/agents/run",
        headers={"Authorization": f"Bearer {emp_b_tok}"},
        json={"message": "hi", "thread_id": "conv-a", "user_role": "admin"},
    )
    assert forged.status_code == 422


@pytest.mark.asyncio
async def test_separation_of_duties_rbac_and_expiration_enforcement(
    client: AsyncClient,
    db_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _override_settings(client)
    emp_id, emp_tok = await _create_and_login(
        client, db_engine, email="sod-emp@example.com", role=UserRole.EMPLOYEE
    )
    admin_id, admin_tok = await _create_and_login(
        client, db_engine, email="sod-admin@example.com", role=UserRole.ADMIN
    )

    factory = async_sessionmaker(bind=db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        await seed_business_dataset(db=session, owner_user_id=emp_id)
        await session.commit()

    async def fake_structured(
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
            duration_ms=3,
        )

    async def fake_chat(self: Any, messages: Any, **_kw: Any) -> ChatCompletionResult:
        return ChatCompletionResult(
            message=AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "t1",
                        "name": "create_support_ticket",
                        "args": {
                            "customer_reference": "CUST-1001",
                            "subject": "Admin self approval test",
                            "description": "Testing requester != approver security check.",
                            "priority": "medium",
                        },
                    }
                ],
            ),
            provider="gemini",
            model="gemini/gemini-3.5-flash-lite",
            fallback_used=False,
            token_usage=TokenUsage(12, 8, 20),
            duration_ms=4,
        )

    monkeypatch.setattr(LiteLLMGateway, "ainvoke_structured", fake_structured)
    monkeypatch.setattr(LiteLLMGateway, "ainvoke_chat", fake_chat)

    # 1. Admin proposes a ticket -> Admin CANNOT approve their own request (403)
    admin_req = await client.post(
        "/api/v1/agents/run",
        headers={"Authorization": f"Bearer {admin_tok}"},
        json={"message": "Create a support ticket for CUST-1001"},
    )
    assert admin_req.status_code == 200
    admin_app_id = admin_req.json()["pending_approval"]["id"]

    self_approve = await client.post(
        f"/api/v1/approvals/{admin_app_id}/approve",
        headers={"Authorization": f"Bearer {admin_tok}"},
        json={},
    )
    assert self_approve.status_code == 403

    # Employee cannot approve, reject, or recover any request (403)
    emp_approve = await client.post(
        f"/api/v1/approvals/{admin_app_id}/approve",
        headers={"Authorization": f"Bearer {emp_tok}"},
        json={},
    )
    assert emp_approve.status_code == 403
    assert (
        await client.post(
            f"/api/v1/approvals/{admin_app_id}/recover",
            headers={"Authorization": f"Bearer {emp_tok}"},
        )
    ).status_code == 403
    # Employee cannot cancel Admin's request (403)
    assert (
        await client.post(
            f"/api/v1/approvals/{admin_app_id}/cancel",
            headers={"Authorization": f"Bearer {emp_tok}"},
            json={},
        )
    ).status_code == 403

    # 2. Expired approval cannot be approved and transitions cleanly to EXPIRED
    async with factory() as session:
        exp_req = ApprovalRequest(
            id=uuid.uuid4(),
            owner_user_id=emp_id,
            thread_id=f"expired-{uuid.uuid4()}",
            action_type=ApprovalActionType.CREATE_SUPPORT_TICKET.value,
            action_payload={
                "customer_reference": "CUST-1001",
                "subject": "Expired test",
                "description": "Old request passed expiration.",
                "priority": "low",
            },
            action_summary="Expired support ticket",
            risk_level="medium",
            status=ApprovalStatus.PENDING.value,
            expires_at=datetime.now(UTC) - timedelta(minutes=5),
        )
        session.add(exp_req)
        await session.commit()
        exp_id = str(exp_req.id)

    exp_approve = await client.post(
        f"/api/v1/approvals/{exp_id}/approve",
        headers={"Authorization": f"Bearer {admin_tok}"},
        json={},
    )
    assert exp_approve.status_code == 409

    # 3. Cookie CSRF check on approval mutation when browser CSRF cookie is present
    client.cookies.set("copilot_csrf_token", "valid-csrf-token-123")
    csrf_fail = await client.post(
        f"/api/v1/approvals/{admin_app_id}/cancel",
        headers={"Authorization": f"Bearer {admin_tok}", "X-CSRF-Token": "wrong-token"},
        json={},
    )
    assert csrf_fail.status_code == 401
    client.cookies.clear()

    # Verify seed cross-owner collision fails cleanly without --ref-prefix
    async with factory() as session:
        with pytest.raises(ValueError, match="--ref-prefix"):
            await seed_business_dataset(db=session, owner_user_id=admin_id)
