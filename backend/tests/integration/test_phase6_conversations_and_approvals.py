"""Integration tests for Phase 6 conversations, checkpoints, HITL approvals, and recovery."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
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
from app.models.business import Refund, RefundStatus, SupportTicket
from app.models.user import User, UserRole
from httpx import AsyncClient
from langchain_core.messages import AIMessage
from sqlalchemy import func, select, text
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


async def _create_user_and_login(
    client: AsyncClient,
    db_engine: AsyncEngine,
    *,
    email: str,
    role: UserRole,
) -> tuple[uuid.UUID, str]:
    factory = async_sessionmaker(bind=db_engine, class_=AsyncSession, expire_on_commit=False)
    user_id = uuid.uuid4()
    async with factory() as session:
        session.add(
            User(
                id=user_id,
                email=email,
                full_name=email.split("@")[0].title(),
                hashed_password=hash_password("StrongPass123!"),
                role=role,
                is_active=True,
            )
        )
        await session.commit()

    login_res = await client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": "StrongPass123!"},
    )
    assert login_res.status_code == 200
    return user_id, str(login_res.json()["access_token"])


@pytest.mark.asyncio
async def test_persistent_conversation_memory_and_postgres_checkpoints(
    client: AsyncClient,
    db_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _override_settings(client)
    _, emp_token = await _create_user_and_login(
        client, db_engine, email="mem-emp@example.com", role=UserRole.EMPLOYEE
    )

    async def fake_structured(
        self: Any, messages: Any, *, schema: Any, **_kw: Any
    ) -> StructuredCompletionResult:
        return StructuredCompletionResult(
            parsed=IntentClassification(
                intent=IntentType.GENERAL,
                confidence=0.95,
                reason="General multi-turn chat.",
            ),
            provider="gemini",
            model="gemini/gemini-3.5-flash-lite",
            fallback_used=False,
            token_usage=TokenUsage(12, 8, 20),
            duration_ms=5,
        )

    observed_message_counts: list[int] = []

    async def fake_chat(self: Any, messages: Any, **_kw: Any) -> ChatCompletionResult:
        observed_message_counts.append(len(messages))
        last_user = str(messages[-1].content)
        if "Alpha-42" in last_user:
            reply = "Noted! I will remember project code Alpha-42."
        else:
            joined = " ".join(str(m.content) for m in messages)
            reply = (
                "The project code you mentioned earlier is Alpha-42."
                if "Alpha-42" in joined
                else "I do not see an earlier project code."
            )
        return ChatCompletionResult(
            message=AIMessage(content=reply),
            provider="gemini",
            model="gemini/gemini-3.5-flash-lite",
            fallback_used=False,
            token_usage=TokenUsage(20, 12, 32),
            duration_ms=6,
        )

    monkeypatch.setattr(LiteLLMGateway, "ainvoke_structured", fake_structured)
    monkeypatch.setattr(LiteLLMGateway, "ainvoke_chat", fake_chat)

    create_res = await client.post(
        "/api/v1/conversations",
        headers={"Authorization": f"Bearer {emp_token}"},
        json={},
    )
    assert create_res.status_code == 201
    conv_id = create_res.json()["id"]

    t1 = await client.post(
        "/api/v1/agents/run",
        headers={"Authorization": f"Bearer {emp_token}"},
        json={"conversation_id": conv_id, "message": "Remember project code Alpha-42."},
    )
    assert t1.status_code == 200
    assert t1.json()["conversation_id"] == conv_id

    t2 = await client.post(
        "/api/v1/agents/run",
        headers={"Authorization": f"Bearer {emp_token}"},
        json={"conversation_id": conv_id, "message": "What project code did I mention?"},
    )
    assert t2.status_code == 200
    assert "Alpha-42" in t2.json()["final_response"]
    assert observed_message_counts[1] > observed_message_counts[0]

    detail_res = await client.get(
        f"/api/v1/conversations/{conv_id}",
        headers={"Authorization": f"Bearer {emp_token}"},
    )
    assert detail_res.status_code == 200
    detail = detail_res.json()
    assert len(detail["messages"]) == 4
    assert [m["sequence_number"] for m in detail["messages"]] == [1, 2, 3, 4]
    assert detail["conversation"]["title"] != "New Conversation"

    # Verify PostgreSQL LangGraph checkpoint tables recorded this thread
    factory = async_sessionmaker(bind=db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        cp_count = int(
            (await session.execute(text("SELECT COUNT(*) FROM checkpoints"))).scalar_one()
        )
        assert cp_count >= 1

    # Rename & archive conversation
    rename_res = await client.patch(
        f"/api/v1/conversations/{conv_id}",
        headers={"Authorization": f"Bearer {emp_token}"},
        json={"title": "Project Alpha Planning"},
    )
    assert rename_res.status_code == 200
    assert rename_res.json()["title"] == "Project Alpha Planning"

    archive_res = await client.post(
        f"/api/v1/conversations/{conv_id}/archive",
        headers={"Authorization": f"Bearer {emp_token}"},
    )
    assert archive_res.status_code == 200
    assert archive_res.json()["status"] == "archived"

    blocked_turn = await client.post(
        "/api/v1/agents/run",
        headers={"Authorization": f"Bearer {emp_token}"},
        json={"conversation_id": conv_id, "message": "Should fail on archived thread"},
    )
    assert blocked_turn.status_code == 400


@pytest.mark.asyncio
async def test_hitl_refund_interrupt_admin_approve_resume_and_audit(
    client: AsyncClient,
    db_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _override_settings(client)
    emp_id, emp_token = await _create_user_and_login(
        client, db_engine, email="refund-emp@example.com", role=UserRole.EMPLOYEE
    )
    _, admin_token = await _create_user_and_login(
        client, db_engine, email="refund-admin@example.com", role=UserRole.ADMIN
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
                intent=IntentType.OPERATIONS,
                confidence=0.98,
                reason="Operations refund request.",
            ),
            provider="gemini",
            model="gemini/gemini-3.5-flash-lite",
            fallback_used=False,
            token_usage=TokenUsage(10, 6, 16),
            duration_ms=4,
        )

    async def fake_chat(self: Any, messages: Any, **_kw: Any) -> ChatCompletionResult:
        has_tool_msg = any(type(m).__name__ == "ToolMessage" for m in messages)
        if not has_tool_msg:
            return ChatCompletionResult(
                message=AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "id": "call_elig_1",
                            "name": "check_refund_eligibility",
                            "args": {"order_reference": "ORD-1001", "requested_amount": "40.00"},
                        }
                    ],
                ),
                provider="gemini",
                model="gemini/gemini-3.5-flash-lite",
                fallback_used=False,
                token_usage=TokenUsage(20, 10, 30),
                duration_ms=5,
            )
        return ChatCompletionResult(
            message=AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "call_prop_1",
                        "name": "request_refund",
                        "args": {
                            "order_reference": "ORD-1001",
                            "amount": "40.00",
                            "reason": "Damaged dock hub unit",
                        },
                    }
                ],
            ),
            provider="gemini",
            model="gemini/gemini-3.5-flash-lite",
            fallback_used=False,
            token_usage=TokenUsage(22, 12, 34),
            duration_ms=5,
        )

    monkeypatch.setattr(LiteLLMGateway, "ainvoke_structured", fake_structured)
    monkeypatch.setattr(LiteLLMGateway, "ainvoke_chat", fake_chat)

    conv_id = (
        await client.post(
            "/api/v1/conversations",
            headers={"Authorization": f"Bearer {emp_token}"},
            json={"title": "ORD-1001 Refund"},
        )
    ).json()["id"]

    run_res = await client.post(
        "/api/v1/agents/run",
        headers={"Authorization": f"Bearer {emp_token}"},
        json={
            "conversation_id": conv_id,
            "message": (
                "Check ORD-1001 eligibility and request a $40.00 refund for damaged dock hub."
            ),
        },
    )
    assert run_res.status_code == 200
    run_body = run_res.json()
    assert run_body["execution_status"] == "awaiting_approval"
    assert run_body["requires_approval"] is True
    assert run_body["operations_status"] == "pending_approval"
    approval_id = run_body["pending_approval"]["id"]

    # Zero new refunds written before approval
    async with factory() as session:
        pending_cnt = int(
            (
                await session.execute(
                    select(func.count())
                    .select_from(Refund)
                    .where(Refund.source_approval_id == uuid.UUID(approval_id))
                )
            ).scalar_one()
        )
        assert pending_cnt == 0

    # Admin approves -> resumes LangGraph interrupt -> creates ONE synthetic pending Refund
    approve_res = await client.post(
        f"/api/v1/approvals/{approval_id}/approve",
        headers={"Authorization": f"Bearer {admin_token}"},
        json={"reason": "Verified photos and policy compliance"},
    )
    assert approve_res.status_code == 200
    approve_body = approve_res.json()
    assert approve_body["approval"]["status"] == "executed"
    assert approve_body["execution_outcome"] == "approved_executed"
    assert approve_body["approval"]["execution_result_summary"]["record_type"] == "refund"
    assert approve_body["approval"]["execution_result_summary"]["status"] == "pending"

    # Second approve returns 409 Conflict (already executed, no duplicate refund)
    dup_approve = await client.post(
        f"/api/v1/approvals/{approval_id}/approve",
        headers={"Authorization": f"Bearer {admin_token}"},
        json={},
    )
    assert dup_approve.status_code == 409

    # Audit trail & DB idempotency verification
    detail_res = await client.get(
        f"/api/v1/approvals/{approval_id}",
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert detail_res.status_code == 200
    events = [e["event_type"] for e in detail_res.json()["audit_logs"]]
    assert events == ["requested", "approved", "execution_started", "executed"]

    async with factory() as session:
        refunds = (
            (
                await session.execute(
                    select(Refund).where(Refund.source_approval_id == uuid.UUID(approval_id))
                )
            )
            .scalars()
            .all()
        )
        assert len(refunds) == 1
        assert refunds[0].status == RefundStatus.PENDING.value
        assert refunds[0].amount == Decimal("40.00")

    # Employee sees execution confirmation inside their conversation history
    conv_detail = (
        await client.get(
            f"/api/v1/conversations/{conv_id}",
            headers={"Authorization": f"Bearer {emp_token}"},
        )
    ).json()
    assert conv_detail["pending_approval"] is None
    assert "Approved action executed" in conv_detail["messages"][-1]["content"]


@pytest.mark.asyncio
async def test_hitl_ticket_rejection_cancellation_revalidation_and_crash_recovery(
    client: AsyncClient,
    db_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _override_settings(client)
    emp_id, emp_token = await _create_user_and_login(
        client, db_engine, email="tkt-emp@example.com", role=UserRole.EMPLOYEE
    )
    _, admin_token = await _create_user_and_login(
        client, db_engine, email="tkt-admin@example.com", role=UserRole.ADMIN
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
                intent=IntentType.OPERATIONS,
                confidence=0.97,
                reason="Ticket or refund request.",
            ),
            provider="gemini",
            model="gemini/gemini-3.5-flash-lite",
            fallback_used=False,
            token_usage=TokenUsage(10, 5, 15),
            duration_ms=3,
        )

    async def fake_ticket_chat(self: Any, messages: Any, **_kw: Any) -> ChatCompletionResult:
        return ChatCompletionResult(
            message=AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "call_tkt_1",
                        "name": "create_support_ticket",
                        "args": {
                            "customer_reference": "CUST-1001",
                            "order_reference": "ORD-1001",
                            "subject": "Follow-up on damaged delivery",
                            "description": "Customer requested follow-up inspection details.",
                            "priority": "high",
                        },
                    }
                ],
            ),
            provider="gemini",
            model="gemini/gemini-3.5-flash-lite",
            fallback_used=False,
            token_usage=TokenUsage(18, 12, 30),
            duration_ms=4,
        )

    monkeypatch.setattr(LiteLLMGateway, "ainvoke_structured", fake_structured)
    monkeypatch.setattr(LiteLLMGateway, "ainvoke_chat", fake_ticket_chat)

    # 1. Propose ticket -> Admin rejects -> zero SupportTicket created
    res1 = await client.post(
        "/api/v1/agents/run",
        headers={"Authorization": f"Bearer {emp_token}"},
        json={"message": "Create a high priority ticket for CUST-1001 about ORD-1001."},
    )
    assert res1.status_code == 200
    app_id_1 = res1.json()["pending_approval"]["id"]

    rej_res = await client.post(
        f"/api/v1/approvals/{app_id_1}/reject",
        headers={"Authorization": f"Bearer {admin_token}"},
        json={"reason": "Duplicate of existing TKT-1001"},
    )
    assert rej_res.status_code == 200
    assert rej_res.json()["approval"]["status"] == "rejected"
    assert rej_res.json()["execution_outcome"] == "rejected"

    async with factory() as session:
        tkt_cnt = int(
            (
                await session.execute(
                    select(func.count())
                    .select_from(SupportTicket)
                    .where(SupportTicket.source_approval_id == uuid.UUID(app_id_1))
                )
            ).scalar_one()
        )
        assert tkt_cnt == 0

    # 2. Employee proposes in conversation -> cancels own pending approval -> thread unlocked
    conv_id = (
        await client.post(
            "/api/v1/conversations",
            headers={"Authorization": f"Bearer {emp_token}"},
            json={"title": "Cancel Test"},
        )
    ).json()["id"]

    res2 = await client.post(
        "/api/v1/agents/run",
        headers={"Authorization": f"Bearer {emp_token}"},
        json={"conversation_id": conv_id, "message": "Open a ticket for CUST-1001."},
    )
    assert res2.status_code == 200
    app_id_2 = res2.json()["pending_approval"]["id"]

    # Sending another message while pending returns 409 Conflict
    busy_res = await client.post(
        "/api/v1/agents/run",
        headers={"Authorization": f"Bearer {emp_token}"},
        json={"conversation_id": conv_id, "message": "Follow up before cancelling"},
    )
    assert busy_res.status_code == 409

    cancel_res = await client.post(
        f"/api/v1/approvals/{app_id_2}/cancel",
        headers={"Authorization": f"Bearer {emp_token}"},
        json={"reason": "Customer withdrew request"},
    )
    assert cancel_res.status_code == 200
    assert cancel_res.json()["approval"]["status"] == "cancelled"

    # 3. Simulated crash recovery: propose ticket -> force DB approved (crash before execution) ->
    # call /recover twice -> creates EXACTLY ONE SupportTicket!
    res3 = await client.post(
        "/api/v1/agents/run",
        headers={"Authorization": f"Bearer {emp_token}"},
        json={"conversation_id": conv_id, "message": "Open ticket for CUST-1001 again."},
    )
    assert res3.status_code == 200
    app_id_3 = res3.json()["pending_approval"]["id"]

    async with factory() as session:
        req_row = (
            await session.execute(
                select(ApprovalRequest).where(ApprovalRequest.id == uuid.UUID(app_id_3))
            )
        ).scalar_one()
        req_row.status = ApprovalStatus.APPROVED.value
        await session.commit()

    rec1 = await client.post(
        f"/api/v1/approvals/{app_id_3}/recover",
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert rec1.status_code == 200
    assert rec1.json()["approval"]["status"] == "executed"

    rec2 = await client.post(
        f"/api/v1/approvals/{app_id_3}/recover",
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert rec2.status_code == 200
    assert rec2.json()["approval"]["status"] == "executed"

    async with factory() as session:
        tkt_rows = (
            (
                await session.execute(
                    select(SupportTicket).where(
                        SupportTicket.source_approval_id == uuid.UUID(app_id_3)
                    )
                )
            )
            .scalars()
            .all()
        )
        assert len(tkt_rows) == 1

    # 4. Pre-execution revalidation failure: insert approved refund exceeding balance -> fails
    async with factory() as session:
        bad_req = ApprovalRequest(
            id=uuid.uuid4(),
            owner_user_id=emp_id,
            conversation_id=uuid.UUID(conv_id),
            thread_id=f"manual-{uuid.uuid4()}",
            action_type=ApprovalActionType.REQUEST_REFUND.value,
            action_payload={
                "order_reference": "ORD-1007",  # ORD-1007 is ALREADY fully refunded
                "amount": "50.00",
                "currency": "USD",
                "reason": "Stale approved request test",
            },
            action_summary="Stale refund test on already refunded ORD-1007",
            risk_level="high",
            status=ApprovalStatus.APPROVED.value,
            expires_at=datetime.now(UTC) + timedelta(hours=12),
        )
        session.add(bad_req)
        await session.commit()
        bad_id = str(bad_req.id)

    rec_fail = await client.post(
        f"/api/v1/approvals/{bad_id}/recover",
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert rec_fail.status_code == 200
    assert rec_fail.json()["approval"]["status"] == "failed"
    assert rec_fail.json()["execution_outcome"] == "approval_failed"
