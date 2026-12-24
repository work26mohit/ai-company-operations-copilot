"""Phase 5 relational business operations models (strictly owner-scoped for authorization)."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import TYPE_CHECKING

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base

if TYPE_CHECKING:
    from app.models.user import User


class CustomerStatus(StrEnum):
    """Supported customer account statuses."""

    ACTIVE = "active"
    INACTIVE = "inactive"
    SUSPENDED = "suspended"


class OrderStatus(StrEnum):
    """Supported order lifecycle statuses."""

    PENDING = "pending"
    CONFIRMED = "confirmed"
    SHIPPED = "shipped"
    DELIVERED = "delivered"
    CANCELLED = "cancelled"
    PARTIALLY_REFUNDED = "partially_refunded"
    REFUNDED = "refunded"


class InvoiceStatus(StrEnum):
    """Supported invoice lifecycle statuses."""

    DRAFT = "draft"
    ISSUED = "issued"
    PAID = "paid"
    PARTIALLY_PAID = "partially_paid"
    OVERDUE = "overdue"
    VOID = "void"
    REFUNDED = "refunded"


class PaymentStatus(StrEnum):
    """Supported payment transaction statuses."""

    PENDING = "pending"
    COMPLETED = "completed"
    FAILED = "failed"
    PARTIALLY_REFUNDED = "partially_refunded"
    REFUNDED = "refunded"


class PaymentMethodCategory(StrEnum):
    """Safe high-level payment method categories without storing card credentials."""

    CARD = "card"
    BANK_TRANSFER = "bank_transfer"
    WIRE = "wire"
    WALLET = "wallet"


class TicketPriority(StrEnum):
    """Support ticket urgency levels."""

    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    URGENT = "urgent"


class TicketStatus(StrEnum):
    """Support ticket handling statuses."""

    OPEN = "open"
    IN_PROGRESS = "in_progress"
    RESOLVED = "resolved"
    CLOSED = "closed"


class RefundStatus(StrEnum):
    """Historical refund lifecycle statuses."""

    PENDING = "pending"
    COMPLETED = "completed"
    REJECTED = "rejected"


class Customer(Base):
    """Authorized customer account record."""

    __tablename__ = "customers"
    __table_args__ = (
        CheckConstraint(
            "status IN ('active', 'inactive', 'suspended')",
            name="customer_status_valid",
        ),
        UniqueConstraint("id", "owner_user_id", name="uq_customers_id_owner"),
        Index("ix_customers_owner_ref", "owner_user_id", "customer_reference"),
        Index("ix_customers_owner_name", "owner_user_id", "name"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    owner_user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    customer_reference: Mapped[str] = mapped_column(
        String(32), unique=True, index=True, nullable=False
    )
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    company_name: Mapped[str | None] = mapped_column(String(160), nullable=True)
    email: Mapped[str] = mapped_column(String(255), index=True, nullable=False)
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default=CustomerStatus.ACTIVE.value
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    owner: Mapped[User] = relationship()
    orders: Mapped[list[Order]] = relationship(
        back_populates="customer",
        cascade="all, delete-orphan",
        foreign_keys="Order.customer_id",
    )
    support_tickets: Mapped[list[SupportTicket]] = relationship(
        back_populates="customer",
        cascade="all, delete-orphan",
        foreign_keys="SupportTicket.customer_id",
    )


class Order(Base):
    """Customer purchase order record with Decimal monetary totals."""

    __tablename__ = "orders"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'confirmed', 'shipped', 'delivered', 'cancelled', "
            "'partially_refunded', 'refunded')",
            name="order_status_valid",
        ),
        CheckConstraint("total_amount >= 0", name="order_total_non_negative"),
        UniqueConstraint("id", "owner_user_id", name="uq_orders_id_owner"),
        ForeignKeyConstraint(
            ["customer_id", "owner_user_id"],
            ["customers.id", "customers.owner_user_id"],
            ondelete="CASCADE",
            name="fk_orders_customer_owner",
        ),
        Index("ix_orders_owner_ref", "owner_user_id", "order_reference"),
        Index("ix_orders_customer_date", "customer_id", "order_date"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    owner_user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    customer_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("customers.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    order_reference: Mapped[str] = mapped_column(
        String(32), unique=True, index=True, nullable=False
    )
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    order_date: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    delivery_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    total_amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="USD")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    customer: Mapped[Customer] = relationship(
        back_populates="orders",
        foreign_keys=[customer_id],
    )
    items: Mapped[list[OrderItem]] = relationship(
        back_populates="order", cascade="all, delete-orphan"
    )
    invoices: Mapped[list[Invoice]] = relationship(
        back_populates="order",
        cascade="all, delete-orphan",
        foreign_keys="Invoice.order_id",
    )
    payments: Mapped[list[Payment]] = relationship(
        back_populates="order",
        cascade="all, delete-orphan",
        foreign_keys="Payment.order_id",
    )
    refunds: Mapped[list[Refund]] = relationship(
        back_populates="order",
        cascade="all, delete-orphan",
        foreign_keys="Refund.order_id",
    )
    support_tickets: Mapped[list[SupportTicket]] = relationship(
        back_populates="order",
        foreign_keys="SupportTicket.order_id",
    )


class OrderItem(Base):
    """Individual SKU line item belonging to an Order."""

    __tablename__ = "order_items"
    __table_args__ = (
        CheckConstraint("quantity > 0", name="order_item_qty_positive"),
        CheckConstraint("unit_price >= 0", name="order_item_unit_price_non_negative"),
        CheckConstraint("line_total >= 0", name="order_item_line_total_non_negative"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    order_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("orders.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    sku: Mapped[str] = mapped_column(String(64), nullable=False)
    product_name: Mapped[str] = mapped_column(String(200), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    unit_price: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    line_total: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    order: Mapped[Order] = relationship(back_populates="items")


class Invoice(Base):
    """Invoice linked to an Order within the same owner authorization scope."""

    __tablename__ = "invoices"
    __table_args__ = (
        CheckConstraint(
            "status IN ('draft', 'issued', 'paid', 'partially_paid', 'overdue', "
            "'void', 'refunded')",
            name="invoice_status_valid",
        ),
        CheckConstraint("amount >= 0", name="invoice_amount_non_negative"),
        UniqueConstraint("id", "owner_user_id", name="uq_invoices_id_owner"),
        ForeignKeyConstraint(
            ["order_id", "owner_user_id"],
            ["orders.id", "orders.owner_user_id"],
            ondelete="CASCADE",
            name="fk_invoices_order_owner",
        ),
        Index("ix_invoices_owner_ref", "owner_user_id", "invoice_reference"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    owner_user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    order_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("orders.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    invoice_reference: Mapped[str] = mapped_column(
        String(32), unique=True, index=True, nullable=False
    )
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="USD")
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    issue_date: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    due_date: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    order: Mapped[Order] = relationship(
        back_populates="invoices",
        foreign_keys=[order_id],
    )
    payments: Mapped[list[Payment]] = relationship(
        back_populates="invoice",
        foreign_keys="Payment.invoice_id",
    )


class Payment(Base):
    """Safe payment record storing zero PAN/CVV/credentials."""

    __tablename__ = "payments"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'completed', 'failed', 'partially_refunded', 'refunded')",
            name="payment_status_valid",
        ),
        CheckConstraint(
            "payment_method_category IN ('card', 'bank_transfer', 'wire', 'wallet')",
            name="payment_method_category_valid",
        ),
        CheckConstraint("amount >= 0", name="payment_amount_non_negative"),
        ForeignKeyConstraint(
            ["order_id", "owner_user_id"],
            ["orders.id", "orders.owner_user_id"],
            ondelete="CASCADE",
            name="fk_payments_order_owner",
        ),
        ForeignKeyConstraint(
            ["invoice_id", "owner_user_id"],
            ["invoices.id", "invoices.owner_user_id"],
            name="fk_payments_invoice_owner",
        ),
        Index("ix_payments_owner_order", "owner_user_id", "order_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    owner_user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    order_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("orders.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    invoice_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("invoices.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    payment_reference: Mapped[str] = mapped_column(
        String(32), unique=True, index=True, nullable=False
    )
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="USD")
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    payment_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    payment_method_category: Mapped[str] = mapped_column(String(32), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    order: Mapped[Order] = relationship(
        back_populates="payments",
        foreign_keys=[order_id],
    )
    invoice: Mapped[Invoice | None] = relationship(
        back_populates="payments",
        foreign_keys=[invoice_id],
    )


class SupportTicket(Base):
    """Customer support ticket whose description must always be treated as untrusted text."""

    __tablename__ = "support_tickets"
    __table_args__ = (
        CheckConstraint(
            "priority IN ('low', 'medium', 'high', 'urgent')",
            name="ticket_priority_valid",
        ),
        CheckConstraint(
            "status IN ('open', 'in_progress', 'resolved', 'closed')",
            name="ticket_status_valid",
        ),
        ForeignKeyConstraint(
            ["customer_id", "owner_user_id"],
            ["customers.id", "customers.owner_user_id"],
            ondelete="CASCADE",
            name="fk_support_tickets_customer_owner",
        ),
        ForeignKeyConstraint(
            ["order_id", "owner_user_id"],
            ["orders.id", "orders.owner_user_id"],
            name="fk_support_tickets_order_owner",
        ),
        Index("ix_support_tickets_owner_ref", "owner_user_id", "ticket_reference"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    owner_user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    customer_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("customers.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    order_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("orders.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    source_approval_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("approval_requests.id", ondelete="SET NULL"),
        unique=True,
        nullable=True,
    )
    ticket_reference: Mapped[str] = mapped_column(
        String(32), unique=True, index=True, nullable=False
    )
    subject: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    priority: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    customer: Mapped[Customer] = relationship(
        back_populates="support_tickets",
        foreign_keys=[customer_id],
    )
    order: Mapped[Order | None] = relationship(
        back_populates="support_tickets",
        foreign_keys=[order_id],
    )


class Refund(Base):
    """Historical refund record for deterministic balance/eligibility verification."""

    __tablename__ = "refunds"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'completed', 'rejected')",
            name="refund_status_valid",
        ),
        CheckConstraint("amount > 0", name="refund_amount_positive"),
        ForeignKeyConstraint(
            ["order_id", "owner_user_id"],
            ["orders.id", "orders.owner_user_id"],
            ondelete="CASCADE",
            name="fk_refunds_order_owner",
        ),
        Index("ix_refunds_owner_order", "owner_user_id", "order_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    owner_user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    order_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("orders.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    source_approval_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("approval_requests.id", ondelete="SET NULL"),
        unique=True,
        nullable=True,
    )
    refund_reference: Mapped[str] = mapped_column(
        String(32), unique=True, index=True, nullable=False
    )
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="USD")
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    reason: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    order: Mapped[Order] = relationship(
        back_populates="refunds",
        foreign_keys=[order_id],
    )
