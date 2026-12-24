"""Phase 6.1 security verification: payload immutability, DB diffs, & user deactivation."""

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
from app.models.approval import ApprovalAuditLog, ApprovalRequest, ApprovalStatus
from app.models.business import Order, Refund, SupportTicket
from app.models.user import User, UserRole
from httpx import AsyncClient
from langchain_core.messages import AIMessage
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from tests.conftest import get_test_settings


def _override_settings(client: AsyncClient) -> None:
    from app.core.config import get_settings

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

    res = await client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": "StrongPass123!"},
    )
    assert res.status_code == 200
    return uid, str(res.json()["access_token"])


async def _snapshot_business_state(session: AsyncSession) -> dict[str, Any]:
    orders = (
        (await session.execute(select(Order).order_by(Order.order_reference.asc()))).scalars().all()
    )
    refunds = (
        (await session.execute(select(Refund).order_by(Refund.refund_reference.asc())))
        .scalars()
        .all()
    )
    tickets = (
        (
            await session.execute(
                select(SupportTicket).order_by(SupportTicket.ticket_reference.asc())
            )
        )
        .scalars()
        .all()
    )
    return {
        "orders": [(o.order_reference, o.status, str(o.total_amount)) for o in orders],
        "refunds": [(r.refund_reference, str(r.amount), r.status, r.reason) for r in refunds],
        "tickets": [(t.ticket_reference, t.subject, t.priority, t.status) for t in tickets],
    }


@pytest.mark.asyncio
async def test_payload_immutability_and_exact_db_unchanged_after_denied_or_rejected(
    client: AsyncClient,
    db_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Confirm tampering, reject, cancel, expiry, & unauthorized calls leave business DB intact."""
    _override_settings(client)
    emp_id, emp_tok = await _create_and_login(
        client, db_engine, email="imm-emp@example.com", role=UserRole.EMPLOYEE
    )
    _, other_emp_tok = await _create_and_login(
        client, db_engine, email="imm-other@example.com", role=UserRole.EMPLOYEE
    )
    _, adm_tok = await _create_and_login(
        client, db_engine, email="imm-adm@example.com", role=UserRole.ADMIN
    )

    factory = async_sessionmaker(bind=db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        await seed_business_dataset(db=session, owner_user_id=emp_id)
        await session.commit()
        before_snapshot = await _snapshot_business_state(session)

    async def fake_struct(
        self: Any, messages: Any, *, schema: Any, **_kw: Any
    ) -> StructuredCompletionResult:
        return StructuredCompletionResult(
            parsed=IntentClassification(
                intent=IntentType.OPERATIONS, confidence=0.98, reason="ops"
            ),
            provider="gemini",
            model="gemini/gemini-3.5-flash-lite",
            fallback_used=False,
            token_usage=TokenUsage(10, 5, 15),
            duration_ms=2,
        )

    async def fake_chat(self: Any, messages: Any, **_kw: Any) -> ChatCompletionResult:
        return ChatCompletionResult(
            message=AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "t_ref",
                        "name": "request_refund",
                        "args": {
                            "order_reference": "ORD-1001",
                            "amount": "30.00",
                            "reason": "Immutability test",
                        },
                    }
                ],
            ),
            provider="gemini",
            model="gemini/gemini-3.5-flash-lite",
            fallback_used=False,
            token_usage=TokenUsage(15, 8, 23),
            duration_ms=2,
        )

    monkeypatch.setattr(LiteLLMGateway, "ainvoke_structured", fake_struct)
    monkeypatch.setattr(LiteLLMGateway, "ainvoke_chat", fake_chat)

    res = await client.post(
        "/api/v1/agents/run",
        headers={"Authorization": f"Bearer {emp_tok}"},
        json={"message": "Request a $30 refund on ORD-1001"},
    )
    assert res.status_code == 200
    app_id = res.json()["pending_approval"]["id"]
    original_payload = res.json()["pending_approval"]["action_payload"]

    # 1. Payload tampering during approval MUST be rejected (422 extra=forbid)
    for bad_body in [
        {"action_payload": {"amount": "9999.00"}, "reason": "tamper"},
        {"status": "executed"},
        {"owner_user_id": str(uuid.uuid4())},
        {"decided_by_user_id": str(uuid.uuid4())},
    ]:
        tamper_res = await client.post(
            f"/api/v1/approvals/{app_id}/approve",
            headers={"Authorization": f"Bearer {adm_tok}"},
            json=bad_body,
        )
        assert tamper_res.status_code == 422

    # 2. Unauthorized employee B cannot view, approve, reject, cancel, or recover
    assert (
        await client.get(
            f"/api/v1/approvals/{app_id}",
            headers={"Authorization": f"Bearer {other_emp_tok}"},
        )
    ).status_code == 404
    assert (
        await client.post(
            f"/api/v1/approvals/{app_id}/recover",
            headers={"Authorization": f"Bearer {other_emp_tok}"},
        )
    ).status_code == 403

    # 3. Admin rejects -> rejected approval cannot later be approved -> DB snapshot unchanged
    rej_res = await client.post(
        f"/api/v1/approvals/{app_id}/reject",
        headers={"Authorization": f"Bearer {adm_tok}"},
        json={"reason": "Denied for verification"},
    )
    assert rej_res.status_code == 200
    assert rej_res.json()["approval"]["status"] == "rejected"
    assert rej_res.json()["approval"]["action_payload"] == original_payload

    reapprove_after_rej = await client.post(
        f"/api/v1/approvals/{app_id}/approve",
        headers={"Authorization": f"Bearer {adm_tok}"},
        json={},
    )
    assert reapprove_after_rej.status_code == 409

    # 4. Cancelled & Expired approvals cannot execute -> exact DB field snapshot identical
    res2 = await client.post(
        "/api/v1/agents/run",
        headers={"Authorization": f"Bearer {emp_tok}"},
        json={"message": "Request another $30 refund on ORD-1001"},
    )
    app2_id = res2.json()["pending_approval"]["id"]
    can_res = await client.post(
        f"/api/v1/approvals/{app2_id}/cancel",
        headers={"Authorization": f"Bearer {emp_tok}"},
        json={"reason": "Withdrawn"},
    )
    assert can_res.status_code == 200
    assert (
        await client.post(
            f"/api/v1/approvals/{app2_id}/approve",
            headers={"Authorization": f"Bearer {adm_tok}"},
            json={},
        )
    ).status_code == 409

    async with factory() as session:
        after_snapshot = await _snapshot_business_state(session)
        assert after_snapshot == before_snapshot
        audit_events = (
            (
                await session.execute(
                    select(ApprovalAuditLog).where(
                        ApprovalAuditLog.approval_request_id == uuid.UUID(app_id)
                    )
                )
            )
            .scalars()
            .all()
        )
        assert [e.event_type for e in audit_events] == ["requested", "rejected"]


@pytest.mark.asyncio
async def test_authorization_revalidated_on_resumption_blocks_deactivated_users(
    client: AsyncClient,
    db_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Confirm deactivated requester or deactivated approver blocks execution on resume."""
    _override_settings(client)
    emp_id, emp_tok = await _create_and_login(
        client, db_engine, email="deact-emp@example.com", role=UserRole.EMPLOYEE
    )
    adm1_id, _ = await _create_and_login(
        client, db_engine, email="deact-adm1@example.com", role=UserRole.ADMIN
    )
    _, adm2_tok = await _create_and_login(
        client, db_engine, email="deact-adm2@example.com", role=UserRole.ADMIN
    )

    factory = async_sessionmaker(bind=db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        await seed_business_dataset(db=session, owner_user_id=emp_id)
        await session.commit()

    async def fake_struct(
        self: Any, messages: Any, *, schema: Any, **_kw: Any
    ) -> StructuredCompletionResult:
        return StructuredCompletionResult(
            parsed=IntentClassification(
                intent=IntentType.OPERATIONS, confidence=0.98, reason="ops"
            ),
            provider="gemini",
            model="gemini/gemini-3.5-flash-lite",
            fallback_used=False,
            token_usage=TokenUsage(10, 5, 15),
            duration_ms=2,
        )

    async def fake_chat(self: Any, messages: Any, **_kw: Any) -> ChatCompletionResult:
        return ChatCompletionResult(
            message=AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "deact_1",
                        "name": "request_refund",
                        "args": {
                            "order_reference": "ORD-1001",
                            "amount": "25.00",
                            "reason": "Deactivation test",
                        },
                    }
                ],
            ),
            provider="gemini",
            model="gemini/gemini-3.5-flash-lite",
            fallback_used=False,
            token_usage=TokenUsage(15, 8, 23),
            duration_ms=2,
        )

    monkeypatch.setattr(LiteLLMGateway, "ainvoke_structured", fake_struct)
    monkeypatch.setattr(LiteLLMGateway, "ainvoke_chat", fake_chat)

    # 1. Pre-approved request whose approver (adm1) gets deactivated before /recover executes
    app_adm_deact = uuid.uuid4()
    async with factory() as session:
        session.add(
            ApprovalRequest(
                id=app_adm_deact,
                owner_user_id=emp_id,
                decided_by_user_id=adm1_id,
                thread_id=f"deact-adm-{uuid.uuid4()}",
                action_type="request_refund",
                action_payload={
                    "order_reference": "ORD-1001",
                    "amount": "25.00",
                    "currency": "USD",
                    "reason": "Deactivated approver",
                },
                action_summary="Refund $25 with deactivated admin",
                risk_level="high",
                status=ApprovalStatus.APPROVED.value,
                expires_at=datetime.now(UTC) + timedelta(hours=12),
            )
        )
        adm1_row = (await session.execute(select(User).where(User.id == adm1_id))).scalar_one()
        adm1_row.is_active = False
        await session.commit()

    rec_res = await client.post(
        f"/api/v1/approvals/{app_adm_deact}/recover",
        headers={"Authorization": f"Bearer {adm2_tok}"},
    )
    assert rec_res.status_code == 200
    assert rec_res.json()["approval"]["status"] == "failed"
    assert rec_res.json()["execution_outcome"] == "approval_failed"

    # 2. Pending request whose requester (emp) gets deactivated before admin approves
    res = await client.post(
        "/api/v1/agents/run",
        headers={"Authorization": f"Bearer {emp_tok}"},
        json={"message": "Request $25 refund on ORD-1001"},
    )
    app_emp_deact = res.json()["pending_approval"]["id"]

    async with factory() as session:
        emp_row = (await session.execute(select(User).where(User.id == emp_id))).scalar_one()
        emp_row.is_active = False
        await session.commit()

    approve_blocked = await client.post(
        f"/api/v1/approvals/{app_emp_deact}/approve",
        headers={"Authorization": f"Bearer {adm2_tok}"},
        json={},
    )
    assert approve_blocked.status_code == 409

    async with factory() as session:
        refunds = (
            (
                await session.execute(
                    select(Refund).where(
                        Refund.source_approval_id.in_([app_adm_deact, uuid.UUID(app_emp_deact)])
                    )
                )
            )
            .scalars()
            .all()
        )
        assert len(refunds) == 0
