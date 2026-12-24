"""Authorization-scoped async PostgreSQL repository for Phase 5 business records."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import Select, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.business import Customer, Invoice, Order, Payment, SupportTicket
from app.models.user import UserRole


@dataclass(frozen=True)
class BusinessAccessScope:
    """Trusted server-side authorization boundary injected from authenticated user session."""

    user_id: uuid.UUID
    role: UserRole

    @property
    def is_admin(self) -> bool:
        """Admins receive explicit read-only platform oversight across seeded/owned records."""
        return self.role == UserRole.ADMIN


def _escape_like(value: str) -> str:
    """Escape SQL LIKE wildcards cleanly before passing to parameterized ILIKE."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


class BusinessRepository:
    """Parameterized SQLAlchemy repository enforcing owner/role authorization on every query."""

    def __init__(self, db: AsyncSession) -> None:
        self._db = db

    @staticmethod
    def _apply_scope(
        stmt: Select[Any], model: type[Any], scope: BusinessAccessScope
    ) -> Select[Any]:
        if scope.is_admin:
            return stmt
        return stmt.where(model.owner_user_id == scope.user_id)

    async def get_customer_by_reference(
        self,
        *,
        customer_reference: str,
        scope: BusinessAccessScope,
    ) -> Customer | None:
        """Fetch an authorized customer by exact customer_reference."""
        stmt = select(Customer).where(Customer.customer_reference == customer_reference)
        stmt = self._apply_scope(stmt, Customer, scope)
        return (await self._db.execute(stmt)).scalar_one_or_none()

    async def search_customers(
        self,
        *,
        query: str,
        scope: BusinessAccessScope,
        limit: int = 5,
    ) -> tuple[list[Customer], bool]:
        """Search authorized customers by name, company, or reference with bounded pagination."""
        escaped = _escape_like(query.strip())
        pattern = f"%{escaped}%"
        stmt = select(Customer).where(
            or_(
                Customer.customer_reference.ilike(pattern, escape="\\"),
                Customer.name.ilike(pattern, escape="\\"),
                Customer.company_name.ilike(pattern, escape="\\"),
            )
        )
        stmt = self._apply_scope(stmt, Customer, scope)
        stmt = stmt.order_by(Customer.customer_reference.asc()).limit(limit + 1)
        rows = list((await self._db.execute(stmt)).scalars().all())
        truncated = len(rows) > limit
        return rows[:limit], truncated

    async def get_order_by_reference(
        self,
        *,
        order_reference: str,
        scope: BusinessAccessScope,
    ) -> Order | None:
        """Fetch an authorized order with customer, items, invoices, payments, and refunds."""
        stmt = (
            select(Order)
            .options(
                selectinload(Order.customer),
                selectinload(Order.items),
                selectinload(Order.invoices),
                selectinload(Order.payments).selectinload(Payment.invoice),
                selectinload(Order.refunds),
            )
            .where(Order.order_reference == order_reference)
        )
        stmt = self._apply_scope(stmt, Order, scope)
        return (await self._db.execute(stmt)).scalar_one_or_none()

    async def list_orders_for_customer(
        self,
        *,
        customer_reference: str,
        scope: BusinessAccessScope,
        status: str | None = None,
        limit: int = 10,
    ) -> tuple[Customer | None, list[Order], bool]:
        """List authorized orders belonging to a specific authorized customer."""
        customer = await self.get_customer_by_reference(
            customer_reference=customer_reference,
            scope=scope,
        )
        if customer is None:
            return None, [], False

        stmt = (
            select(Order).options(selectinload(Order.items)).where(Order.customer_id == customer.id)
        )
        stmt = self._apply_scope(stmt, Order, scope)
        if status is not None:
            stmt = stmt.where(Order.status == status)
        stmt = stmt.order_by(Order.order_date.desc()).limit(limit + 1)
        rows = list((await self._db.execute(stmt)).scalars().all())
        truncated = len(rows) > limit
        return customer, rows[:limit], truncated

    async def get_invoice_by_reference(
        self,
        *,
        invoice_reference: str,
        scope: BusinessAccessScope,
    ) -> Invoice | None:
        """Fetch an authorized invoice with its parent order."""
        stmt = (
            select(Invoice)
            .options(selectinload(Invoice.order))
            .where(Invoice.invoice_reference == invoice_reference)
        )
        stmt = self._apply_scope(stmt, Invoice, scope)
        return (await self._db.execute(stmt)).scalar_one_or_none()

    async def get_invoice_by_order_reference(
        self,
        *,
        order_reference: str,
        scope: BusinessAccessScope,
    ) -> Invoice | None:
        """Fetch the authorized invoice linked to an authorized order."""
        stmt = (
            select(Invoice)
            .join(Order, Invoice.order_id == Order.id)
            .options(selectinload(Invoice.order))
            .where(Order.order_reference == order_reference)
            .order_by(Invoice.issue_date.desc())
        )
        stmt = self._apply_scope(stmt, Invoice, scope)
        stmt = self._apply_scope(stmt, Order, scope)
        return (await self._db.execute(stmt)).scalars().first()

    async def get_payments_by_order_reference(
        self,
        *,
        order_reference: str,
        scope: BusinessAccessScope,
    ) -> tuple[Order | None, list[Payment]]:
        """Fetch authorized payments linked to an authorized order."""
        order = await self.get_order_by_reference(
            order_reference=order_reference,
            scope=scope,
        )
        if order is None:
            return None, []
        stmt = (
            select(Payment)
            .options(selectinload(Payment.invoice))
            .where(Payment.order_id == order.id)
            .order_by(Payment.created_at.asc())
        )
        stmt = self._apply_scope(stmt, Payment, scope)
        payments = list((await self._db.execute(stmt)).scalars().all())
        return order, payments

    async def get_payments_by_invoice_reference(
        self,
        *,
        invoice_reference: str,
        scope: BusinessAccessScope,
    ) -> tuple[Invoice | None, list[Payment]]:
        """Fetch authorized payments linked to an authorized invoice."""
        invoice = await self.get_invoice_by_reference(
            invoice_reference=invoice_reference,
            scope=scope,
        )
        if invoice is None:
            return None, []
        stmt = (
            select(Payment)
            .options(selectinload(Payment.invoice), selectinload(Payment.order))
            .where(Payment.invoice_id == invoice.id)
            .order_by(Payment.created_at.asc())
        )
        stmt = self._apply_scope(stmt, Payment, scope)
        payments = list((await self._db.execute(stmt)).scalars().all())
        return invoice, payments

    async def get_support_ticket_by_reference(
        self,
        *,
        ticket_reference: str,
        scope: BusinessAccessScope,
    ) -> SupportTicket | None:
        """Fetch an authorized support ticket with customer and optional order."""
        stmt = (
            select(SupportTicket)
            .options(
                selectinload(SupportTicket.customer),
                selectinload(SupportTicket.order),
            )
            .where(SupportTicket.ticket_reference == ticket_reference)
        )
        stmt = self._apply_scope(stmt, SupportTicket, scope)
        return (await self._db.execute(stmt)).scalar_one_or_none()

    async def list_customers_paginated(
        self,
        *,
        scope: BusinessAccessScope,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[Customer], int]:
        """Paginated list of authorized customers for the read-only explorer."""
        count_stmt = self._apply_scope(select(func.count()).select_from(Customer), Customer, scope)
        total = int((await self._db.execute(count_stmt)).scalar_one())
        stmt = (
            self._apply_scope(select(Customer), Customer, scope)
            .order_by(Customer.customer_reference.asc())
            .limit(limit)
            .offset(offset)
        )
        items = list((await self._db.execute(stmt)).scalars().all())
        return items, total

    async def list_orders_paginated(
        self,
        *,
        scope: BusinessAccessScope,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[Order], int]:
        """Paginated list of authorized orders for the read-only explorer."""
        count_stmt = self._apply_scope(select(func.count()).select_from(Order), Order, scope)
        total = int((await self._db.execute(count_stmt)).scalar_one())
        stmt = (
            self._apply_scope(
                select(Order).options(selectinload(Order.customer), selectinload(Order.items)),
                Order,
                scope,
            )
            .order_by(Order.order_reference.asc())
            .limit(limit)
            .offset(offset)
        )
        items = list((await self._db.execute(stmt)).scalars().all())
        return items, total

    async def list_invoices_paginated(
        self,
        *,
        scope: BusinessAccessScope,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[Invoice], int]:
        """Paginated list of authorized invoices for the read-only explorer."""
        count_stmt = self._apply_scope(select(func.count()).select_from(Invoice), Invoice, scope)
        total = int((await self._db.execute(count_stmt)).scalar_one())
        stmt = (
            self._apply_scope(
                select(Invoice).options(selectinload(Invoice.order)),
                Invoice,
                scope,
            )
            .order_by(Invoice.invoice_reference.asc())
            .limit(limit)
            .offset(offset)
        )
        items = list((await self._db.execute(stmt)).scalars().all())
        return items, total

    async def list_tickets_paginated(
        self,
        *,
        scope: BusinessAccessScope,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[SupportTicket], int]:
        """Paginated list of authorized support tickets for the read-only explorer."""
        count_stmt = self._apply_scope(
            select(func.count()).select_from(SupportTicket), SupportTicket, scope
        )
        total = int((await self._db.execute(count_stmt)).scalar_one())
        stmt = (
            self._apply_scope(
                select(SupportTicket).options(
                    selectinload(SupportTicket.customer),
                    selectinload(SupportTicket.order),
                ),
                SupportTicket,
                scope,
            )
            .order_by(SupportTicket.ticket_reference.asc())
            .limit(limit)
            .offset(offset)
        )
        items = list((await self._db.execute(stmt)).scalars().all())
        return items, total
