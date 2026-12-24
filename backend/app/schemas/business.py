"""Typed Pydantic schemas for read-only business operations and tool outputs."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class CustomerSummaryRead(BaseModel):
    """Safe customer projection minimizing personal data disclosure."""

    model_config = ConfigDict(from_attributes=True)

    customer_reference: str
    name: str
    company_name: str | None = None
    masked_email: str
    status: str
    created_at: datetime


class CustomerSearchOutput(BaseModel):
    """Bounded customer search result."""

    customers: list[CustomerSummaryRead]
    total_returned: int
    truncated: bool


class OrderItemSummaryRead(BaseModel):
    """Order line item projection."""

    sku: str
    product_name: str
    quantity: int
    unit_price: Decimal
    line_total: Decimal


class OrderDetailOutput(BaseModel):
    """Authorized order details with line items."""

    found: bool = True
    order_reference: str
    customer_reference: str | None = None
    status: str | None = None
    order_date: datetime | None = None
    delivery_date: datetime | None = None
    total_amount: Decimal | None = None
    currency: str | None = None
    items: list[OrderItemSummaryRead] = Field(default_factory=list)
    message: str | None = None


class OrderSummaryRead(BaseModel):
    """Compact order projection for customer order listings and explorer."""

    order_reference: str
    customer_reference: str
    status: str
    order_date: datetime
    delivery_date: datetime | None = None
    total_amount: Decimal
    currency: str
    item_count: int


class CustomerOrderListOutput(BaseModel):
    """Bounded list of orders for an authorized customer."""

    found: bool = True
    customer_reference: str
    orders: list[OrderSummaryRead] = Field(default_factory=list)
    total_returned: int = 0
    truncated: bool = False
    message: str | None = None


class InvoiceOutput(BaseModel):
    """Authorized invoice lookup result."""

    found: bool = True
    invoice_reference: str | None = None
    order_reference: str | None = None
    amount: Decimal | None = None
    currency: str | None = None
    status: str | None = None
    issue_date: datetime | None = None
    due_date: datetime | None = None
    message: str | None = None


class PaymentRecordSummary(BaseModel):
    """Safe payment record without sensitive card or credential details."""

    payment_reference: str
    invoice_reference: str | None = None
    amount: Decimal
    currency: str
    status: str
    payment_date: datetime | None = None
    payment_method_category: str


class PaymentStatusOutput(BaseModel):
    """Aggregated authorized payment status supporting multiple payments."""

    found: bool = True
    lookup_reference: str
    order_reference: str | None = None
    overall_status: str = "no_payments"
    total_paid_amount: Decimal = Decimal("0.00")
    currency: str = "USD"
    payments: list[PaymentRecordSummary] = Field(default_factory=list)
    message: str | None = None


class SupportTicketOutput(BaseModel):
    """Authorized support ticket projection marking description as untrusted data."""

    found: bool = True
    ticket_reference: str
    customer_reference: str | None = None
    order_reference: str | None = None
    subject: str | None = None
    status: str | None = None
    priority: str | None = None
    untrusted_description_summary: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None
    message: str | None = None


class RefundEligibilityOutput(BaseModel):
    """Deterministic read-only refund eligibility evaluation result."""

    order_reference: str
    eligible: bool
    reason_codes: list[str]
    explanation: str
    max_eligible_refund_amount: Decimal
    already_refunded_amount: Decimal = Decimal("0.00")
    pending_refund_amount: Decimal = Decimal("0.00")
    currency: str = "USD"
    policy_summary: str
    action_taken: Literal["read_only_check_no_mutation"] = "read_only_check_no_mutation"


class CustomerLookupOutcome(BaseModel):
    """Nullable-safe customer lookup output for tool invocations."""

    found: bool = True
    customer_reference: str
    customer: CustomerSummaryRead | None = None
    message: str | None = None


class CustomerListResponse(BaseModel):
    """Paginated authorized customer listing for read-only explorer API."""

    items: list[CustomerSummaryRead]
    total: int


class OrderListResponse(BaseModel):
    """Paginated authorized order listing for read-only explorer API."""

    items: list[OrderSummaryRead]
    total: int


class InvoiceListResponse(BaseModel):
    """Paginated authorized invoice listing for read-only explorer API."""

    items: list[InvoiceOutput]
    total: int


class SupportTicketListResponse(BaseModel):
    """Paginated authorized support ticket listing for read-only explorer API."""

    items: list[SupportTicketOutput]
    total: int


class BusinessRecordReference(BaseModel):
    """Server-verified business record reference derived directly from tool results."""

    reference_id: str
    record_type: Literal["customer", "order", "invoice", "payment", "ticket", "refund"]
    status: str | None = None
    summary: str | None = None

    @model_validator(mode="after")
    def strip_fields(self) -> BusinessRecordReference:
        self.reference_id = self.reference_id.strip()
        return self
