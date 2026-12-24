"""Integration tests for Phase 5 Operations Agent, seeding, business API, and telemetry."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock

import pytest
from app.agents.schemas import IntentClassification, IntentType
from app.cli.seed_business_data import seed_business_dataset
from app.core.config import Settings, get_settings
from app.llm.gateway import (
    ChatCompletionResult,
    LiteLLMGateway,
    StructuredCompletionResult,
    TokenUsage,
)
from app.models.agent_run import AgentRun
from app.models.tool_execution import ToolExecution
from app.models.user import User
from httpx import AsyncClient
from langchain_core.messages import AIMessage
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from tests.conftest import get_test_settings


async def _register_and_login(
    client: AsyncClient, *, email: str, full_name: str = "Ops User"
) -> tuple[str, dict[str, Any]]:
    reg = await client.post(
        "/api/v1/auth/register",
        json={"email": email, "full_name": full_name, "password": "Password123"},
    )
    assert reg.status_code == 201
    login = await client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": "Password123"},
    )
    assert login.status_code == 200
    body = login.json()
    return str(body["access_token"]), body["user"]


def _override_ai_settings(client: AsyncClient) -> Settings:
    base = get_test_settings().model_dump()
    base.update(
        {
            "gemini_api_key": SecretStr("dummy-gemini-key"),
            "groq_api_key": SecretStr("dummy-groq-key"),
            "llm_primary_model": "gemini/gemini-3.5-flash-lite",
            "llm_fallback_model": "groq/openai/gpt-oss-20b",
        }
    )
    test_settings = Settings(**base)
    client._transport.app.dependency_overrides[get_settings] = lambda: test_settings  # type: ignore[attr-defined]
    return test_settings


@pytest.mark.asyncio
async def test_seed_idempotency_and_readonly_operations_explorer_endpoints(
    client: AsyncClient,
    db_engine: AsyncEngine,
) -> None:
    _override_ai_settings(client)
    token, user_dict = await _register_and_login(client, email="seedowner@company.com")

    factory = async_sessionmaker(bind=db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        user = (await session.execute(select(User).where(User.id == user_dict["id"]))).scalar_one()
        first = await seed_business_dataset(db=session, owner_user_id=user.id)
        await session.commit()
        assert first["customers_inserted"] == 10
        assert first["orders_inserted"] == 20
        assert first["invoices_inserted"] == 20
        assert first["tickets_inserted"] == 8
        assert first["refunds_inserted"] == 3

        second = await seed_business_dataset(db=session, owner_user_id=user.id)
        await session.commit()
        assert second["customers_inserted"] == 0
        assert second["orders_inserted"] == 0
        assert second["skipped_existing"] > 0

    headers = {"Authorization": f"Bearer {token}"}
    custs = await client.get("/api/v1/operations/customers?limit=5", headers=headers)
    assert custs.status_code == 200
    assert custs.json()["total"] == 10
    assert len(custs.json()["items"]) == 5
    assert custs.json()["items"][0]["customer_reference"] == "CUST-1001"
    assert "@" in custs.json()["items"][0]["masked_email"]
    assert "aria.patel@" not in custs.json()["items"][0]["masked_email"]

    orders = await client.get("/api/v1/operations/orders?limit=20", headers=headers)
    assert orders.status_code == 200
    assert orders.json()["total"] == 20

    invoices = await client.get("/api/v1/operations/invoices?limit=20", headers=headers)
    assert invoices.status_code == 200
    assert invoices.json()["total"] == 20

    tickets = await client.get("/api/v1/operations/tickets?limit=10", headers=headers)
    assert tickets.status_code == 200
    assert tickets.json()["total"] == 8


@pytest.mark.asyncio
async def test_multi_tool_operations_workflow_and_telemetry_persistence(
    client: AsyncClient,
    db_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _override_ai_settings(client)
    token, user_dict = await _register_and_login(client, email="opsagent@company.com")

    factory = async_sessionmaker(bind=db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        user = (await session.execute(select(User).where(User.id == user_dict["id"]))).scalar_one()
        await seed_business_dataset(db=session, owner_user_id=user.id)
        await session.commit()

    monkeypatch.setattr(
        LiteLLMGateway,
        "ainvoke_structured",
        AsyncMock(
            return_value=StructuredCompletionResult(
                parsed=IntentClassification(
                    intent=IntentType.OPERATIONS, confidence=0.97, reason="Business order workflow"
                ),
                provider="gemini",
                model="gemini/gemini-3.5-flash-lite",
                fallback_used=False,
                token_usage=TokenUsage(20, 10, 30),
                duration_ms=10,
            )
        ),
    )

    chat_calls = 0

    async def fake_ops_chat(
        self: LiteLLMGateway, messages: list[object], **_kw: object
    ) -> ChatCompletionResult:
        nonlocal chat_calls
        chat_calls += 1
        if chat_calls == 1:
            return ChatCompletionResult(
                message=AIMessage(
                    content="",
                    tool_calls=[
                        {"id": "op1", "name": "get_order", "args": {"order_reference": "ORD-1001"}},
                        {
                            "id": "op2",
                            "name": "get_invoice",
                            "args": {"order_reference": "ORD-1001"},
                        },
                    ],
                ),
                provider="gemini",
                model="gemini/gemini-3.5-flash-lite",
                fallback_used=False,
                token_usage=TokenUsage(30, 15, 45),
                duration_ms=15,
            )
        if chat_calls == 2:
            return ChatCompletionResult(
                message=AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "id": "op3",
                            "name": "get_payment_status",
                            "args": {"order_reference": "ORD-1001"},
                        },
                        {
                            "id": "op4",
                            "name": "check_refund_eligibility",
                            "args": {"order_reference": "ORD-1001"},
                        },
                        {
                            "id": "op5",
                            "name": "get_customer",
                            "args": {"customer_reference": "CUST-1001"},
                        },
                    ],
                ),
                provider="gemini",
                model="gemini/gemini-3.5-flash-lite",
                fallback_used=False,
                token_usage=TokenUsage(40, 20, 60),
                duration_ms=18,
            )
        return ChatCompletionResult(
            message=AIMessage(
                content=(
                    "Order ORD-1001 for Aria Patel (CUST-1001) has invoice INV-1001 "
                    "($250.00 USD, paid), payment PAY-1001 completed, and is eligible for "
                    "a refund up to $250.00 USD."
                )
            ),
            provider="gemini",
            model="gemini/gemini-3.5-flash-lite",
            fallback_used=False,
            token_usage=TokenUsage(50, 25, 75),
            duration_ms=20,
        )

    monkeypatch.setattr(LiteLLMGateway, "ainvoke_chat", fake_ops_chat)

    res = await client.post(
        "/api/v1/agents/run",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "message": "Retrieve order ORD-1001, invoice, payment status, and refund eligibility."
        },
    )
    assert res.status_code == 200
    body = res.json()
    assert body["detected_intent"] == "operations"
    assert body["execution_status"] == "completed"
    assert body["operations_status"] == "completed"
    assert body["token_usage"]["total_tokens"] == 210
    assert [t["tool_name"] for t in body["tool_executions"]] == [
        "get_order",
        "get_invoice",
        "get_payment_status",
        "check_refund_eligibility",
        "get_customer",
    ]
    assert all(t["status"] == "completed" for t in body["tool_executions"])
    refs = {(r["record_type"], r["reference_id"]) for r in body["business_references"]}
    assert ("order", "ORD-1001") in refs
    assert ("invoice", "INV-1001") in refs
    assert ("payment", "PAY-1001") in refs
    assert ("customer", "CUST-1001") in refs

    async with factory() as session:
        run_row = (await session.execute(select(AgentRun))).scalar_one()
        assert run_row.detected_intent == "operations"
        assert run_row.operations_status == "completed"
        assert run_row.business_reference_count == 4
        tool_rows = (
            (await session.execute(select(ToolExecution).order_by(ToolExecution.created_at.asc())))
            .scalars()
            .all()
        )
        assert len(tool_rows) == 5


@pytest.mark.asyncio
async def test_operations_all_entity_lookups_and_missing_record(
    client: AsyncClient,
    db_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _override_ai_settings(client)
    token, user_dict = await _register_and_login(client, email="lookups@company.com")

    factory = async_sessionmaker(bind=db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        user = (await session.execute(select(User).where(User.id == user_dict["id"]))).scalar_one()
        await seed_business_dataset(db=session, owner_user_id=user.id)
        await session.commit()

    monkeypatch.setattr(
        LiteLLMGateway,
        "ainvoke_structured",
        AsyncMock(
            return_value=StructuredCompletionResult(
                parsed=IntentClassification(
                    intent=IntentType.OPERATIONS, confidence=0.95, reason="Lookup"
                ),
                provider="gemini",
                model="gemini/gemini-3.5-flash-lite",
                fallback_used=False,
                token_usage=TokenUsage(10, 5, 15),
                duration_ms=8,
            )
        ),
    )

    # First run: search_customers, list_customer_orders, get_support_ticket
    step = 0

    async def fake_search_and_ticket(
        self: LiteLLMGateway, messages: list[object], **_kw: object
    ) -> ChatCompletionResult:
        nonlocal step
        step += 1
        if step == 1:
            return ChatCompletionResult(
                message=AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "id": "s1",
                            "name": "search_customers",
                            "args": {"query": "Northstar", "limit": 5},
                        },
                        {
                            "id": "s2",
                            "name": "list_customer_orders",
                            "args": {"customer_reference": "CUST-1001", "limit": 5},
                        },
                        {
                            "id": "s3",
                            "name": "get_support_ticket",
                            "args": {"ticket_reference": "TKT-1001"},
                        },
                    ],
                ),
                provider="gemini",
                model="gemini/gemini-3.5-flash-lite",
                fallback_used=False,
                token_usage=TokenUsage(20, 10, 30),
                duration_ms=10,
            )
        if step == 2:
            return ChatCompletionResult(
                message=AIMessage(
                    content=(
                        "Northstar Supply Co. (CUST-1001) has orders ORD-1001, ORD-1002, ORD-1020 "
                        "and ticket TKT-1001."
                    )
                ),
                provider="gemini",
                model="gemini/gemini-3.5-flash-lite",
                fallback_used=False,
                token_usage=TokenUsage(20, 10, 30),
                duration_ms=10,
            )
        if step == 3:
            return ChatCompletionResult(
                message=AIMessage(
                    content="",
                    tool_calls=[
                        {"id": "m1", "name": "get_order", "args": {"order_reference": "ORD-999999"}}
                    ],
                ),
                provider="gemini",
                model="gemini/gemini-3.5-flash-lite",
                fallback_used=False,
                token_usage=TokenUsage(15, 8, 23),
                duration_ms=8,
            )
        return ChatCompletionResult(
            message=AIMessage(content="Order ORD-999999 was not found in your authorized records."),
            provider="gemini",
            model="gemini/gemini-3.5-flash-lite",
            fallback_used=False,
            token_usage=TokenUsage(15, 8, 23),
            duration_ms=8,
        )

    monkeypatch.setattr(LiteLLMGateway, "ainvoke_chat", fake_search_and_ticket)

    res1 = await client.post(
        "/api/v1/agents/run",
        headers={"Authorization": f"Bearer {token}"},
        json={"message": "Find Northstar orders and ticket TKT-1001"},
    )
    assert res1.status_code == 200
    b1 = res1.json()
    assert b1["operations_status"] == "completed"
    ref_ids = {r["reference_id"] for r in b1["business_references"]}
    assert {"CUST-1001", "ORD-1001", "TKT-1001"}.issubset(ref_ids)

    res2 = await client.post(
        "/api/v1/agents/run",
        headers={"Authorization": f"Bearer {token}"},
        json={"message": "Find order ORD-999999"},
    )
    assert res2.status_code == 200
    b2 = res2.json()
    assert b2["operations_status"] == "not_found"
    assert b2["business_references"] == []
