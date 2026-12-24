"""Authorization-enforced read-only business service for Operations Agent tools and UI."""

from __future__ import annotations

import re
from decimal import Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.models.business import Customer, Invoice, Order, Payment, PaymentStatus, SupportTicket
from app.repositories.business_repository import BusinessAccessScope, BusinessRepository
from app.schemas.business import (
    CustomerListResponse,
    CustomerLookupOutcome,
    CustomerOrderListOutput,
    CustomerSearchOutput,
    CustomerSummaryRead,
    InvoiceListResponse,
    InvoiceOutput,
    OrderDetailOutput,
    OrderItemSummaryRead,
    OrderListResponse,
    OrderSummaryRead,
    PaymentRecordSummary,
    PaymentStatusOutput,
    RefundEligibilityOutput,
    SupportTicketListResponse,
    SupportTicketOutput,
)
from app.services.refund_eligibility_service import RefundEligibilityService

_TAG_ESCAPE_RE = re.compile(
    r"</?(?:system|assistant|user|tool|untrusted_tool_output|untrusted_ticket)\b[^>]*>",
    re.IGNORECASE,
)


def mask_email(email: str) -> str:
    """Mask personal email local-part cleanly to minimize customer PII exposure."""
    cleaned = email.strip()
    if "@" not in cleaned:
        return "***"
    local, domain = cleaned.split("@", 1)
    if len(local) <= 1:
        masked_local = "*"
    elif len(local) <= 3:
        masked_local = f"{local[0]}***"
    else:
        masked_local = f"{local[0]}***{local[-1]}"
    return f"{masked_local}@{domain}"


def sanitize_untrusted_text(raw: str, *, max_chars: int = 500) -> str:
    """Strip prompt-delimiter tags and bound length for untrusted customer/ticket free text."""
    collapsed = " ".join(raw.split()).strip()
    sanitized = _TAG_ESCAPE_RE.sub("[filtered-tag]", collapsed)
    if len(sanitized) <= max_chars:
        return sanitized
    return f"{sanitized[: max(1, max_chars - 3)].rstrip()}..."


def _to_customer_summary(customer: Customer) -> CustomerSummaryRead:
    return CustomerSummaryRead(
        customer_reference=customer.customer_reference,
        name=customer.name,
        company_name=customer.company_name,
        masked_email=mask_email(customer.email),
        status=customer.status,
        created_at=customer.created_at,
    )


def _to_order_summary(order: Order) -> OrderSummaryRead:
    return OrderSummaryRead(
        order_reference=order.order_reference,
        customer_reference=order.customer.customer_reference if order.customer else "UNKNOWN",
        status=order.status,
        order_date=order.order_date,
        delivery_date=order.delivery_date,
        total_amount=Decimal(str(order.total_amount)).quantize(Decimal("0.01")),
        currency=order.currency,
        item_count=len(order.items),
    )


def _to_invoice_output(invoice: Invoice) -> InvoiceOutput:
    return InvoiceOutput(
        found=True,
        invoice_reference=invoice.invoice_reference,
        order_reference=invoice.order.order_reference if invoice.order else None,
        amount=Decimal(str(invoice.amount)).quantize(Decimal("0.01")),
        currency=invoice.currency,
        status=invoice.status,
        issue_date=invoice.issue_date,
        due_date=invoice.due_date,
    )


def _to_ticket_output(ticket: SupportTicket) -> SupportTicketOutput:
    return SupportTicketOutput(
        found=True,
        ticket_reference=ticket.ticket_reference,
        customer_reference=ticket.customer.customer_reference if ticket.customer else None,
        order_reference=ticket.order.order_reference if ticket.order else None,
        subject=sanitize_untrusted_text(ticket.subject, max_chars=200),
        status=ticket.status,
        priority=ticket.priority,
        untrusted_description_summary=sanitize_untrusted_text(ticket.description, max_chars=500),
        created_at=ticket.created_at,
        updated_at=ticket.updated_at,
    )


def _aggregate_payment_status(payments: list[Payment]) -> tuple[str, Decimal, str]:
    if not payments:
        return "no_payments", Decimal("0.00"), "USD"
    currency = payments[0].currency
    total_paid = sum(
        (
            Decimal(str(p.amount))
            for p in payments
            if p.status
            in {
                PaymentStatus.COMPLETED.value,
                PaymentStatus.PARTIALLY_REFUNDED.value,
                PaymentStatus.REFUNDED.value,
            }
        ),
        Decimal("0.00"),
    ).quantize(Decimal("0.01"))
    statuses = {p.status for p in payments}
    if len(statuses) == 1:
        return next(iter(statuses)), total_paid, currency
    if PaymentStatus.COMPLETED.value in statuses and PaymentStatus.PENDING.value in statuses:
        return "partially_paid", total_paid, currency
    if PaymentStatus.REFUNDED.value in statuses:
        return "refunded", total_paid, currency
    return "multiple_statuses", total_paid, currency


class BusinessOperationsService:
    """Read-only business operations service scoped strictly by BusinessAccessScope."""

    def __init__(
        self,
        *,
        db: AsyncSession,
        settings: Settings | None = None,
        repo: BusinessRepository | None = None,
        refund_service: RefundEligibilityService | None = None,
    ) -> None:
        self._repo = repo or BusinessRepository(db)
        window_days = settings.business_refund_window_days if settings else 30
        self._refund_service = refund_service or RefundEligibilityService(
            refund_window_days=window_days
        )

    async def get_customer(
        self,
        *,
        customer_reference: str,
        scope: BusinessAccessScope,
    ) -> CustomerLookupOutcome:
        customer = await self._repo.get_customer_by_reference(
            customer_reference=customer_reference,
            scope=scope,
        )
        if customer is None:
            return CustomerLookupOutcome(
                found=False,
                customer_reference=customer_reference,
                customer=None,
                message=(
                    f"Customer {customer_reference} was not found or is outside your access scope."
                ),
            )
        return CustomerLookupOutcome(
            found=True,
            customer_reference=customer.customer_reference,
            customer=_to_customer_summary(customer),
        )

    async def search_customers(
        self,
        *,
        query: str,
        limit: int,
        scope: BusinessAccessScope,
    ) -> CustomerSearchOutput:
        customers, truncated = await self._repo.search_customers(
            query=query,
            scope=scope,
            limit=limit,
        )
        projected = [_to_customer_summary(c) for c in customers]
        return CustomerSearchOutput(
            customers=projected,
            total_returned=len(projected),
            truncated=truncated,
        )

    async def get_order(
        self,
        *,
        order_reference: str,
        scope: BusinessAccessScope,
    ) -> OrderDetailOutput:
        order = await self._repo.get_order_by_reference(
            order_reference=order_reference,
            scope=scope,
        )
        if order is None:
            return OrderDetailOutput(
                found=False,
                order_reference=order_reference,
                message=(f"Order {order_reference} was not found or is outside your access scope."),
            )
        items = [
            OrderItemSummaryRead(
                sku=item.sku,
                product_name=item.product_name,
                quantity=item.quantity,
                unit_price=Decimal(str(item.unit_price)).quantize(Decimal("0.01")),
                line_total=Decimal(str(item.line_total)).quantize(Decimal("0.01")),
            )
            for item in order.items
        ]
        return OrderDetailOutput(
            found=True,
            order_reference=order.order_reference,
            customer_reference=order.customer.customer_reference if order.customer else None,
            status=order.status,
            order_date=order.order_date,
            delivery_date=order.delivery_date,
            total_amount=Decimal(str(order.total_amount)).quantize(Decimal("0.01")),
            currency=order.currency,
            items=items,
        )

    async def list_customer_orders(
        self,
        *,
        customer_reference: str,
        status: str | None,
        limit: int,
        scope: BusinessAccessScope,
    ) -> CustomerOrderListOutput:
        customer, orders, truncated = await self._repo.list_orders_for_customer(
            customer_reference=customer_reference,
            scope=scope,
            status=status,
            limit=limit,
        )
        if customer is None:
            return CustomerOrderListOutput(
                found=False,
                customer_reference=customer_reference,
                orders=[],
                total_returned=0,
                truncated=False,
                message=(
                    f"Customer {customer_reference} was not found or is outside your access scope."
                ),
            )
        projected = [
            OrderSummaryRead(
                order_reference=o.order_reference,
                customer_reference=customer.customer_reference,
                status=o.status,
                order_date=o.order_date,
                delivery_date=o.delivery_date,
                total_amount=Decimal(str(o.total_amount)).quantize(Decimal("0.01")),
                currency=o.currency,
                item_count=len(o.items),
            )
            for o in orders
        ]
        return CustomerOrderListOutput(
            found=True,
            customer_reference=customer.customer_reference,
            orders=projected,
            total_returned=len(projected),
            truncated=truncated,
        )

    async def get_invoice(
        self,
        *,
        invoice_reference: str | None,
        order_reference: str | None,
        scope: BusinessAccessScope,
    ) -> InvoiceOutput:
        if invoice_reference:
            invoice = await self._repo.get_invoice_by_reference(
                invoice_reference=invoice_reference,
                scope=scope,
            )
            target_label = f"Invoice {invoice_reference}"
        elif order_reference:
            invoice = await self._repo.get_invoice_by_order_reference(
                order_reference=order_reference,
                scope=scope,
            )
            target_label = f"Invoice for order {order_reference}"
        else:
            return InvoiceOutput(
                found=False,
                message="Provide either invoice_reference or order_reference.",
            )

        if invoice is None:
            return InvoiceOutput(
                found=False,
                invoice_reference=invoice_reference,
                order_reference=order_reference,
                message=f"{target_label} was not found or is outside your access scope.",
            )
        return _to_invoice_output(invoice)

    async def get_payment_status(
        self,
        *,
        order_reference: str | None,
        invoice_reference: str | None,
        scope: BusinessAccessScope,
    ) -> PaymentStatusOutput:
        if order_reference:
            order, payments = await self._repo.get_payments_by_order_reference(
                order_reference=order_reference,
                scope=scope,
            )
            if order is None:
                return PaymentStatusOutput(
                    found=False,
                    lookup_reference=order_reference,
                    message=(
                        f"Order {order_reference} was not found or is outside your access scope."
                    ),
                )
            resolved_order_ref: str | None = order.order_reference
            lookup_ref = order_reference
        elif invoice_reference:
            invoice, payments = await self._repo.get_payments_by_invoice_reference(
                invoice_reference=invoice_reference,
                scope=scope,
            )
            if invoice is None:
                return PaymentStatusOutput(
                    found=False,
                    lookup_reference=invoice_reference,
                    message=(
                        f"Invoice {invoice_reference} was not found or is outside your "
                        "access scope."
                    ),
                )
            resolved_order_ref = invoice.order.order_reference if invoice.order else None
            lookup_ref = invoice_reference
        else:
            return PaymentStatusOutput(
                found=False,
                lookup_reference="",
                message="Provide either order_reference or invoice_reference.",
            )

        overall, total_paid, currency = _aggregate_payment_status(payments)
        items = [
            PaymentRecordSummary(
                payment_reference=p.payment_reference,
                invoice_reference=p.invoice.invoice_reference if p.invoice else None,
                amount=Decimal(str(p.amount)).quantize(Decimal("0.01")),
                currency=p.currency,
                status=p.status,
                payment_date=p.payment_date,
                payment_method_category=p.payment_method_category,
            )
            for p in payments
        ]
        return PaymentStatusOutput(
            found=True,
            lookup_reference=lookup_ref,
            order_reference=resolved_order_ref,
            overall_status=overall,
            total_paid_amount=total_paid,
            currency=currency,
            payments=items,
        )

    async def get_support_ticket(
        self,
        *,
        ticket_reference: str,
        scope: BusinessAccessScope,
    ) -> SupportTicketOutput:
        ticket = await self._repo.get_support_ticket_by_reference(
            ticket_reference=ticket_reference,
            scope=scope,
        )
        if ticket is None:
            return SupportTicketOutput(
                found=False,
                ticket_reference=ticket_reference,
                message=(
                    f"Support ticket {ticket_reference} was not found or is outside your "
                    "access scope."
                ),
            )
        return _to_ticket_output(ticket)

    async def check_refund_eligibility(
        self,
        *,
        order_reference: str,
        requested_amount: Decimal | None,
        currency: str | None,
        scope: BusinessAccessScope,
    ) -> RefundEligibilityOutput:
        order = await self._repo.get_order_by_reference(
            order_reference=order_reference,
            scope=scope,
        )
        return self._refund_service.evaluate(
            order=order,
            order_reference=order_reference,
            requested_amount=requested_amount,
            currency=currency,
        )

    async def list_customers(
        self, *, scope: BusinessAccessScope, limit: int = 20, offset: int = 0
    ) -> CustomerListResponse:
        rows, total = await self._repo.list_customers_paginated(
            scope=scope, limit=limit, offset=offset
        )
        return CustomerListResponse(items=[_to_customer_summary(c) for c in rows], total=total)

    async def list_orders(
        self, *, scope: BusinessAccessScope, limit: int = 20, offset: int = 0
    ) -> OrderListResponse:
        rows, total = await self._repo.list_orders_paginated(
            scope=scope, limit=limit, offset=offset
        )
        return OrderListResponse(items=[_to_order_summary(o) for o in rows], total=total)

    async def list_invoices(
        self, *, scope: BusinessAccessScope, limit: int = 20, offset: int = 0
    ) -> InvoiceListResponse:
        rows, total = await self._repo.list_invoices_paginated(
            scope=scope, limit=limit, offset=offset
        )
        return InvoiceListResponse(items=[_to_invoice_output(i) for i in rows], total=total)

    async def list_tickets(
        self, *, scope: BusinessAccessScope, limit: int = 20, offset: int = 0
    ) -> SupportTicketListResponse:
        rows, total = await self._repo.list_tickets_paginated(
            scope=scope, limit=limit, offset=offset
        )
        return SupportTicketListResponse(items=[_to_ticket_output(t) for t in rows], total=total)
