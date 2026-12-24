"""Phase 5 read-only business operations tools registered into ToolRegistry."""

from __future__ import annotations

import re
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.models.user import UserRole
from app.repositories.business_repository import BusinessAccessScope
from app.schemas.business import (
    CustomerLookupOutcome,
    CustomerOrderListOutput,
    CustomerSearchOutput,
    InvoiceOutput,
    OrderDetailOutput,
    PaymentStatusOutput,
    RefundEligibilityOutput,
    SupportTicketOutput,
)
from app.services.business_service import BusinessOperationsService
from app.tools.registry import ToolDefinition, ToolExecutionContext, ToolRegistry

_CUST_REF_RE = re.compile(r"^(?:[A-Z0-9]{1,8}-)?CUST-\d{3,10}$")
_ORD_REF_RE = re.compile(r"^(?:[A-Z0-9]{1,8}-)?ORD-\d{3,10}$")
_INV_REF_RE = re.compile(r"^(?:[A-Z0-9]{1,8}-)?INV-\d{3,10}$")
_TKT_REF_RE = re.compile(r"^(?:[A-Z0-9]{1,8}-)?TKT-\d{3,10}$")
_SQL_INJECTION_RE = re.compile(
    r"(?:;|--|/\*|\*/|\bunion\b\s+\bselect\b|\bdrop\b\s+\btable\b|\bdelete\b\s+\bfrom\b|\binsert\b\s+\binto\b|\bor\b\s+1\s*=\s*1)",
    re.IGNORECASE,
)


def _validate_ref(value: str, pattern: re.Pattern[str], label: str) -> str:
    cleaned = value.strip().upper()
    if _SQL_INJECTION_RE.search(cleaned) or not pattern.match(cleaned):
        raise ValueError(f"Invalid {label} format")
    return cleaned


class GetCustomerInput(BaseModel):
    """Strict input schema for get_customer."""

    model_config = ConfigDict(extra="forbid")

    customer_reference: str = Field(
        ...,
        min_length=6,
        max_length=20,
        description="Unique customer reference such as CUST-1001.",
    )

    @field_validator("customer_reference")
    @classmethod
    def check_customer_ref(cls, value: str) -> str:
        return _validate_ref(value, _CUST_REF_RE, "customer_reference")


class SearchCustomersInput(BaseModel):
    """Strict bounded customer search schema rejecting empty/broad or SQL-fragment queries."""

    model_config = ConfigDict(extra="forbid")

    query: str = Field(
        ...,
        min_length=2,
        max_length=80,
        description="Customer name, company name, or partial reference (min 2 non-wildcard chars).",
    )
    limit: int = Field(
        default=5,
        ge=1,
        le=10,
        description="Maximum number of matching customers to return (1-10).",
    )

    @field_validator("query")
    @classmethod
    def check_query(cls, value: str) -> str:
        cleaned = " ".join(value.split()).strip()
        if len(cleaned) < 2:
            raise ValueError("Search query must contain at least 2 characters")
        if _SQL_INJECTION_RE.search(cleaned):
            raise ValueError("Unsupported characters or SQL syntax in search query")
        meaningful = re.sub(r"[%_*?\s]+", "", cleaned)
        if len(meaningful) < 2:
            raise ValueError(
                "Search query is too broad; provide at least 2 non-wildcard characters"
            )
        return cleaned


class GetOrderInput(BaseModel):
    """Strict input schema for get_order."""

    model_config = ConfigDict(extra="forbid")

    order_reference: str = Field(
        ...,
        min_length=5,
        max_length=20,
        description="Unique order reference such as ORD-1001.",
    )

    @field_validator("order_reference")
    @classmethod
    def check_order_ref(cls, value: str) -> str:
        return _validate_ref(value, _ORD_REF_RE, "order_reference")


class ListCustomerOrdersInput(BaseModel):
    """Strict bounded input schema for list_customer_orders."""

    model_config = ConfigDict(extra="forbid")

    customer_reference: str = Field(
        ...,
        min_length=6,
        max_length=20,
        description="Customer reference such as CUST-1001.",
    )
    status: (
        Literal[
            "pending",
            "confirmed",
            "shipped",
            "delivered",
            "cancelled",
            "partially_refunded",
            "refunded",
        ]
        | None
    ) = Field(default=None, description="Optional exact order status filter.")
    limit: int = Field(
        default=10,
        ge=1,
        le=20,
        description="Maximum number of orders to return (1-20).",
    )

    @field_validator("customer_reference")
    @classmethod
    def check_customer_ref(cls, value: str) -> str:
        return _validate_ref(value, _CUST_REF_RE, "customer_reference")


class GetInvoiceInput(BaseModel):
    """Lookup invoice by exact invoice_reference OR order_reference (mutually exclusive)."""

    model_config = ConfigDict(extra="forbid")

    invoice_reference: str | None = Field(
        default=None,
        description="Exact invoice reference such as INV-1001.",
    )
    order_reference: str | None = Field(
        default=None,
        description="Exact order reference such as ORD-1001.",
    )

    @field_validator("invoice_reference")
    @classmethod
    def check_invoice_ref(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _validate_ref(value, _INV_REF_RE, "invoice_reference")

    @field_validator("order_reference")
    @classmethod
    def check_order_ref(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _validate_ref(value, _ORD_REF_RE, "order_reference")

    @model_validator(mode="after")
    def validate_lookup_mode(self) -> GetInvoiceInput:
        has_inv = self.invoice_reference is not None
        has_ord = self.order_reference is not None
        if has_inv == has_ord:
            raise ValueError("Provide exactly one of invoice_reference or order_reference")
        return self


class GetPaymentStatusInput(BaseModel):
    """Lookup payment status by exact order_reference OR invoice_reference."""

    model_config = ConfigDict(extra="forbid")

    order_reference: str | None = Field(
        default=None,
        description="Exact order reference such as ORD-1001.",
    )
    invoice_reference: str | None = Field(
        default=None,
        description="Exact invoice reference such as INV-1001.",
    )

    @field_validator("order_reference")
    @classmethod
    def check_order_ref(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _validate_ref(value, _ORD_REF_RE, "order_reference")

    @field_validator("invoice_reference")
    @classmethod
    def check_invoice_ref(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _validate_ref(value, _INV_REF_RE, "invoice_reference")

    @model_validator(mode="after")
    def validate_lookup_mode(self) -> GetPaymentStatusInput:
        has_ord = self.order_reference is not None
        has_inv = self.invoice_reference is not None
        if has_ord == has_inv:
            raise ValueError("Provide exactly one of order_reference or invoice_reference")
        return self


class GetSupportTicketInput(BaseModel):
    """Strict input schema for get_support_ticket."""

    model_config = ConfigDict(extra="forbid")

    ticket_reference: str = Field(
        ...,
        min_length=5,
        max_length=20,
        description="Unique support ticket reference such as TKT-1001.",
    )

    @field_validator("ticket_reference")
    @classmethod
    def check_ticket_ref(cls, value: str) -> str:
        return _validate_ref(value, _TKT_REF_RE, "ticket_reference")


class CheckRefundEligibilityInput(BaseModel):
    """Read-only refund eligibility input (does NOT create or execute refunds)."""

    model_config = ConfigDict(extra="forbid")

    order_reference: str = Field(
        ...,
        min_length=5,
        max_length=20,
        description="Unique order reference such as ORD-1001.",
    )
    requested_amount: Decimal | None = Field(
        default=None,
        max_digits=12,
        decimal_places=2,
        description="Optional refund amount to validate against remaining balance.",
    )
    currency: str | None = Field(
        default=None,
        min_length=3,
        max_length=3,
        description="Optional ISO 4217 currency code such as USD.",
    )

    @field_validator("order_reference")
    @classmethod
    def check_order_ref(cls, value: str) -> str:
        return _validate_ref(value, _ORD_REF_RE, "order_reference")

    @field_validator("currency")
    @classmethod
    def check_currency(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip().upper()
        if not re.match(r"^[A-Z]{3}$", cleaned):
            raise ValueError("Invalid currency code")
        return cleaned


class RequestRefundInput(BaseModel):
    """Strict input schema for proposing an approval-gated synthetic refund."""

    model_config = ConfigDict(extra="forbid")

    order_reference: str = Field(
        ...,
        min_length=5,
        max_length=24,
        description="Order reference to refund (e.g. ORD-1001).",
    )
    amount: Decimal = Field(
        ...,
        gt=Decimal("0.00"),
        max_digits=12,
        decimal_places=2,
        description="Positive synthetic refund amount in the order's currency.",
    )
    reason: str = Field(
        ...,
        min_length=5,
        max_length=240,
        description="Clear business justification for the refund request.",
    )

    @field_validator("order_reference")
    @classmethod
    def check_order_ref(cls, value: str) -> str:
        return _validate_ref(value, _ORD_REF_RE, "order_reference")

    @field_validator("reason")
    @classmethod
    def check_reason(cls, value: str) -> str:
        cleaned = " ".join(value.split()).strip()
        if len(cleaned) < 5:
            raise ValueError("Refund reason must contain at least 5 characters")
        if _SQL_INJECTION_RE.search(cleaned):
            raise ValueError("Unsupported SQL syntax in refund reason")
        return cleaned


class CreateSupportTicketInput(BaseModel):
    """Strict input schema for proposing an approval-gated customer support ticket."""

    model_config = ConfigDict(extra="forbid")

    customer_reference: str = Field(
        ...,
        min_length=6,
        max_length=24,
        description="Target customer reference (e.g. CUST-1001).",
    )
    order_reference: str | None = Field(
        default=None,
        min_length=5,
        max_length=24,
        description="Optional linked order reference belonging to the same customer.",
    )
    subject: str = Field(
        ...,
        min_length=4,
        max_length=160,
        description="Concise support ticket subject line.",
    )
    description: str = Field(
        ...,
        min_length=10,
        max_length=1000,
        description="Detailed support ticket description.",
    )
    priority: Literal["low", "medium", "high", "urgent"] = Field(
        default="medium",
        description="Support ticket urgency level.",
    )

    @field_validator("customer_reference")
    @classmethod
    def check_customer_ref(cls, value: str) -> str:
        return _validate_ref(value, _CUST_REF_RE, "customer_reference")

    @field_validator("order_reference")
    @classmethod
    def check_order_ref(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _validate_ref(value, _ORD_REF_RE, "order_reference")

    @field_validator("subject", "description")
    @classmethod
    def check_text_fields(cls, value: str) -> str:
        cleaned = " ".join(value.split()).strip()
        if _SQL_INJECTION_RE.search(cleaned):
            raise ValueError("Unsupported SQL syntax in text field")
        return cleaned


class ApprovalProposalPlaceholderOutput(BaseModel):
    """Placeholder schema (approval-gated actions always route through HITL interrupts)."""

    status: str


def register_business_tools(
    registry: ToolRegistry,
    business_service: BusinessOperationsService,
) -> None:
    """Register all 8 read-only Phase 5 business tools with strict scopes and schemas."""
    all_roles = frozenset({UserRole.EMPLOYEE, UserRole.ADMIN})

    def _scope(ctx: ToolExecutionContext) -> BusinessAccessScope:
        return BusinessAccessScope(user_id=ctx.user_id, role=ctx.user_role)

    async def _run_get_customer(
        args: BaseModel, ctx: ToolExecutionContext
    ) -> CustomerLookupOutcome:
        parsed = GetCustomerInput.model_validate(args)
        return await business_service.get_customer(
            customer_reference=parsed.customer_reference,
            scope=_scope(ctx),
        )

    async def _run_search_customers(
        args: BaseModel, ctx: ToolExecutionContext
    ) -> CustomerSearchOutput:
        parsed = SearchCustomersInput.model_validate(args)
        return await business_service.search_customers(
            query=parsed.query,
            limit=parsed.limit,
            scope=_scope(ctx),
        )

    async def _run_get_order(args: BaseModel, ctx: ToolExecutionContext) -> OrderDetailOutput:
        parsed = GetOrderInput.model_validate(args)
        return await business_service.get_order(
            order_reference=parsed.order_reference,
            scope=_scope(ctx),
        )

    async def _run_list_customer_orders(
        args: BaseModel, ctx: ToolExecutionContext
    ) -> CustomerOrderListOutput:
        parsed = ListCustomerOrdersInput.model_validate(args)
        return await business_service.list_customer_orders(
            customer_reference=parsed.customer_reference,
            status=parsed.status,
            limit=parsed.limit,
            scope=_scope(ctx),
        )

    async def _run_get_invoice(args: BaseModel, ctx: ToolExecutionContext) -> InvoiceOutput:
        parsed = GetInvoiceInput.model_validate(args)
        return await business_service.get_invoice(
            invoice_reference=parsed.invoice_reference,
            order_reference=parsed.order_reference,
            scope=_scope(ctx),
        )

    async def _run_get_payment_status(
        args: BaseModel, ctx: ToolExecutionContext
    ) -> PaymentStatusOutput:
        parsed = GetPaymentStatusInput.model_validate(args)
        return await business_service.get_payment_status(
            order_reference=parsed.order_reference,
            invoice_reference=parsed.invoice_reference,
            scope=_scope(ctx),
        )

    async def _run_get_support_ticket(
        args: BaseModel, ctx: ToolExecutionContext
    ) -> SupportTicketOutput:
        parsed = GetSupportTicketInput.model_validate(args)
        return await business_service.get_support_ticket(
            ticket_reference=parsed.ticket_reference,
            scope=_scope(ctx),
        )

    async def _run_check_refund_eligibility(
        args: BaseModel, ctx: ToolExecutionContext
    ) -> RefundEligibilityOutput:
        parsed = CheckRefundEligibilityInput.model_validate(args)
        return await business_service.check_refund_eligibility(
            order_reference=parsed.order_reference,
            requested_amount=parsed.requested_amount,
            currency=parsed.currency,
            scope=_scope(ctx),
        )

    def _blocked_write_handler(_args: BaseModel, _ctx: ToolExecutionContext) -> BaseModel:
        raise RuntimeError(
            "Approval-required business actions can only execute through the LangGraph HITL flow."
        )

    definitions = [
        ToolDefinition(
            name="get_customer",
            description=(
                "Look up an authorized customer by exact customer_reference (e.g. CUST-1001)."
            ),
            input_schema=GetCustomerInput,
            output_schema=CustomerLookupOutcome,
            required_permission="operations:read",
            allowed_roles=all_roles,
            handler=_run_get_customer,
            timeout_seconds=5.0,
            read_only=True,
            tool_category="operations",
            requires_context=True,
        ),
        ToolDefinition(
            name="search_customers",
            description="Search authorized customers by name, company, or partial reference.",
            input_schema=SearchCustomersInput,
            output_schema=CustomerSearchOutput,
            required_permission="operations:read",
            allowed_roles=all_roles,
            handler=_run_search_customers,
            timeout_seconds=5.0,
            read_only=True,
            tool_category="operations",
            requires_context=True,
        ),
        ToolDefinition(
            name="get_order",
            description=(
                "Look up authorized order details and line items by order_reference "
                "(e.g. ORD-1001)."
            ),
            input_schema=GetOrderInput,
            output_schema=OrderDetailOutput,
            required_permission="operations:read",
            allowed_roles=all_roles,
            handler=_run_get_order,
            timeout_seconds=5.0,
            read_only=True,
            tool_category="operations",
            requires_context=True,
        ),
        ToolDefinition(
            name="list_customer_orders",
            description="List authorized orders belonging to a specific customer_reference.",
            input_schema=ListCustomerOrdersInput,
            output_schema=CustomerOrderListOutput,
            required_permission="operations:read",
            allowed_roles=all_roles,
            handler=_run_list_customer_orders,
            timeout_seconds=5.0,
            read_only=True,
            tool_category="operations",
            requires_context=True,
        ),
        ToolDefinition(
            name="get_invoice",
            description=(
                "Look up an authorized invoice by exact invoice_reference OR order_reference."
            ),
            input_schema=GetInvoiceInput,
            output_schema=InvoiceOutput,
            required_permission="operations:read",
            allowed_roles=all_roles,
            handler=_run_get_invoice,
            timeout_seconds=5.0,
            read_only=True,
            tool_category="operations",
            requires_context=True,
        ),
        ToolDefinition(
            name="get_payment_status",
            description=(
                "Check payment status and payment breakdown by order_reference OR "
                "invoice_reference."
            ),
            input_schema=GetPaymentStatusInput,
            output_schema=PaymentStatusOutput,
            required_permission="operations:read",
            allowed_roles=all_roles,
            handler=_run_get_payment_status,
            timeout_seconds=5.0,
            read_only=True,
            tool_category="operations",
            requires_context=True,
        ),
        ToolDefinition(
            name="get_support_ticket",
            description=(
                "Look up an authorized support ticket summary by ticket_reference (e.g. TKT-1001)."
            ),
            input_schema=GetSupportTicketInput,
            output_schema=SupportTicketOutput,
            required_permission="operations:read",
            allowed_roles=all_roles,
            handler=_run_get_support_ticket,
            timeout_seconds=5.0,
            read_only=True,
            tool_category="operations",
            requires_context=True,
        ),
        ToolDefinition(
            name="check_refund_eligibility",
            description=(
                "Evaluate read-only refund eligibility and maximum refundable balance for an "
                "order_reference. Does NOT create or execute any refund."
            ),
            input_schema=CheckRefundEligibilityInput,
            output_schema=RefundEligibilityOutput,
            required_permission="operations:read",
            allowed_roles=all_roles,
            handler=_run_check_refund_eligibility,
            timeout_seconds=5.0,
            read_only=True,
            tool_category="operations",
            requires_context=True,
        ),
        ToolDefinition(
            name="request_refund",
            description=(
                "Propose a synthetic demonstration refund for an eligible order. "
                "Requires human administrator approval before creating a pending Refund record."
            ),
            input_schema=RequestRefundInput,
            output_schema=ApprovalProposalPlaceholderOutput,
            required_permission="operations:propose_refund",
            allowed_roles=all_roles,
            handler=_blocked_write_handler,
            timeout_seconds=5.0,
            read_only=False,
            action_classification="approval_required",
            tool_category="operations",
            requires_context=True,
        ),
        ToolDefinition(
            name="create_support_ticket",
            description=(
                "Propose creating a new customer support ticket. "
                "Requires human administrator approval before saving the SupportTicket record."
            ),
            input_schema=CreateSupportTicketInput,
            output_schema=ApprovalProposalPlaceholderOutput,
            required_permission="operations:propose_ticket",
            allowed_roles=all_roles,
            handler=_blocked_write_handler,
            timeout_seconds=5.0,
            read_only=False,
            action_classification="approval_required",
            tool_category="operations",
            requires_context=True,
        ),
    ]

    for definition in definitions:
        registry.register(definition)
