"""Unit tests for Phase 6 context windowing, HITL tool gating, validation, and routing."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from app.agents.graph import (
    route_after_approval_decision,
    route_after_operations_agent,
    route_after_proposal_validation,
    route_after_revalidation,
)
from app.agents.memory import format_recent_turn_context, trim_conversation_messages
from app.agents.state import AgentState
from app.models.business import (
    Order,
    OrderStatus,
    Payment,
    PaymentMethodCategory,
    PaymentStatus,
    Refund,
    RefundStatus,
)
from app.models.user import UserRole
from app.services.refund_eligibility_service import RefundEligibilityService
from app.tools.business_tools import CreateSupportTicketInput, RequestRefundInput
from app.tools.registry import ToolExecutionContext, ToolRegistry
from app.tools.safe_tools import build_phase3_tool_registry
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from pydantic import BaseModel, ValidationError


def test_trim_conversation_messages_preserves_tool_call_pairs_on_human_boundary() -> None:
    msgs = [
        HumanMessage(content="Look up ORD-1001"),
        AIMessage(
            content="",
            tool_calls=[{"id": "c1", "name": "get_order", "args": {"order_reference": "ORD-1001"}}],
        ),
        ToolMessage(content='{"order_reference":"ORD-1001"}', tool_call_id="c1", name="get_order"),
        AIMessage(content="ORD-1001 is delivered for $250.00."),
        HumanMessage(content="Now check CUST-1001"),
        AIMessage(content="CUST-1001 is Aria Patel."),
    ]
    # Window of 5 would land on AIMessage(tool_calls) or ToolMessage; trimmer drops forward to
    # the next HumanMessage so an orphaned ToolMessage is never sent to Gemini/Groq.
    trimmed = trim_conversation_messages(msgs, max_messages=4, max_chars=5000)
    assert len(trimmed) == 2
    assert isinstance(trimmed[0], HumanMessage)
    assert trimmed[0].content == "Now check CUST-1001"

    summary = format_recent_turn_context(msgs)
    assert "User: Look up ORD-1001" in summary
    assert "Assistant: CUST-1001 is Aria Patel." in summary


def test_phase6_write_tool_input_validation_rejects_invalid_and_sql_inputs() -> None:
    valid_ref = RequestRefundInput(
        order_reference="ord-1001",
        amount=Decimal("25.50"),
        reason="Damaged hub delivered",
    )
    assert valid_ref.order_reference == "ORD-1001"
    assert valid_ref.amount == Decimal("25.50")

    with pytest.raises(ValidationError):
        RequestRefundInput(order_reference="ORD-1001", amount=Decimal("0.00"), reason="Zero refund")
    with pytest.raises(ValidationError):
        RequestRefundInput(
            order_reference="ORD-1001",
            amount=Decimal("10.00"),
            reason="drop table refunds; --",
        )
    with pytest.raises(ValidationError):
        CreateSupportTicketInput(
            customer_reference="CUST-1001",
            subject="Broken hub",
            description="Valid ticket description longer than 10 chars",
            extra_field="forbidden",  # type: ignore[call-arg]
        )


@pytest.mark.asyncio
async def test_tool_registry_blocks_direct_execution_of_approval_required_tools() -> None:
    class _DummyOpsService:
        pass

    registry: ToolRegistry = build_phase3_tool_registry(
        business_service=_DummyOpsService()  # type: ignore[arg-type]
    )
    ctx = ToolExecutionContext(user_id=uuid.uuid4(), user_role=UserRole.EMPLOYEE)

    # Read-only listings omit approval_required when requested, full capability listing keeps them
    ro_tools = registry.get_langchain_tools(
        UserRole.EMPLOYEE, category="operations", include_approval_required=False
    )
    all_ops_tools = registry.get_langchain_tools(
        UserRole.EMPLOYEE, category="operations", include_approval_required=True
    )
    assert "request_refund" not in {t.name for t in ro_tools}
    assert "request_refund" in {t.name for t in all_ops_tools}
    assert "create_support_ticket" in {t.name for t in all_ops_tools}

    # Attempting to call approval_required directly via ToolRegistry.execute_tool MUST deny
    outcome = await registry.execute_tool(
        tool_name="request_refund",
        raw_arguments={"order_reference": "ORD-1001", "amount": "10.00", "reason": "Test"},
        user_role=UserRole.ADMIN,
        context=ctx,
    )
    assert outcome.status == "denied"
    assert outcome.safe_error_category == "approval_required_direct_blocked"


def test_refund_eligibility_currency_mismatch_and_cancelled_pending_consumption() -> None:
    now = datetime.now(UTC)
    service = RefundEligibilityService(clock=lambda: now)
    order = Order(
        id=uuid.uuid4(),
        owner_user_id=uuid.uuid4(),
        customer_id=uuid.uuid4(),
        order_reference="ORD-9999",
        status=OrderStatus.CANCELLED.value,
        order_date=now - timedelta(days=5),
        delivery_date=None,
        total_amount=Decimal("100.00"),
        currency="USD",
    )
    usd_payment = Payment(
        id=uuid.uuid4(),
        owner_user_id=order.owner_user_id,
        order_id=order.id,
        payment_reference="PAY-9001",
        amount=Decimal("100.00"),
        currency="USD",
        status=PaymentStatus.COMPLETED.value,
        payment_method_category=PaymentMethodCategory.CARD.value,
    )
    eur_payment = Payment(
        id=uuid.uuid4(),
        owner_user_id=order.owner_user_id,
        order_id=order.id,
        payment_reference="PAY-9002",
        amount=Decimal("50.00"),
        currency="EUR",
        status=PaymentStatus.COMPLETED.value,
        payment_method_category=PaymentMethodCategory.CARD.value,
    )
    pending_ref = Refund(
        id=uuid.uuid4(),
        owner_user_id=order.owner_user_id,
        order_id=order.id,
        refund_reference="REF-9001",
        amount=Decimal("100.00"),
        currency="USD",
        status=RefundStatus.PENDING.value,
        reason="Existing pending refund",
    )

    # Mixed EUR payment is ignored for USD order; full pending refund leaves 0.00 refundable
    res = service.evaluate(
        order=order,
        order_reference="ORD-9999",
        payments=[usd_payment, eur_payment],
        refunds=[pending_ref],
        requested_amount=Decimal("10.00"),
    )
    assert res.eligible is False
    assert "ALREADY_FULLY_REFUNDED" in res.reason_codes
    assert res.max_eligible_refund_amount == Decimal("0.00")


def test_hitl_graph_conditional_routing_functions() -> None:
    def _base_state(**overrides: object) -> AgentState:
        st: dict[str, object] = {
            "messages": [],
            "request_id": None,
            "run_id": "run-1",
            "user_id": str(uuid.uuid4()),
            "user_role": "employee",
            "user_input": "Refund ORD-1001",
            "intent": "operations",
            "intent_confidence": 0.9,
            "intent_reason": "ops",
            "current_step": "operations_agent",
            "tool_calls": [],
            "tool_results": [],
            "tool_summaries": [],
            "final_response": None,
            "provider_used": None,
            "model_used": None,
            "fallback_used": False,
            "limit_reached": False,
            "error": None,
            "error_category": None,
            "step_count": 2,
            "tool_call_count": 1,
            "token_usage": {},
            "max_steps": 14,
            "max_tool_calls": 6,
            "max_input_chars": 4000,
        }
        st.update(overrides)
        return st  # type: ignore[return-value]

    assert (
        route_after_operations_agent(
            _base_state(tool_calls=[{"id": "1", "name": "request_refund", "args": {}}])
        )
        == "validate_action_proposal"
    )
    assert (
        route_after_operations_agent(
            _base_state(tool_calls=[{"id": "1", "name": "get_order", "args": {}}])
        )
        == "operations_execute_tools"
    )
    assert (
        route_after_proposal_validation(_base_state(proposal_error="Ineligible"))
        == "format_final_response"
    )
    assert (
        route_after_proposal_validation(_base_state(proposed_action={"action_type": "x"}))
        == "prepare_approval_request"
    )
    assert (
        route_after_approval_decision(_base_state(approval_valid=True))
        == "revalidate_business_action"
    )
    assert (
        route_after_approval_decision(_base_state(approval_valid=False)) == "format_action_result"
    )
    assert route_after_revalidation(_base_state(approval_valid=True)) == "execute_approved_action"
    assert route_after_revalidation(_base_state(approval_valid=False)) == "format_action_result"


def test_base_model_subclass_unused_warning_free() -> None:
    assert issubclass(RequestRefundInput, BaseModel)
