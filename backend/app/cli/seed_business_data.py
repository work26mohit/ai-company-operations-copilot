"""Explicit, repeatable, idempotent CLI to seed synthetic Phase 5 business records."""

from __future__ import annotations

import argparse
import asyncio
import sys
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.db.session import build_async_engine, build_session_factory
from app.models.business import (
    Customer,
    CustomerStatus,
    Invoice,
    InvoiceStatus,
    Order,
    OrderItem,
    OrderStatus,
    Payment,
    PaymentMethodCategory,
    PaymentStatus,
    Refund,
    RefundStatus,
    SupportTicket,
    TicketPriority,
    TicketStatus,
)
from app.repositories.user_repository import UserRepository


async def seed_business_dataset(
    *,
    db: AsyncSession,
    owner_user_id: uuid.UUID,
    now: datetime | None = None,
    ref_prefix: str | None = None,
) -> dict[str, int]:
    """Insert synthetic customers, orders, items, invoices, payments, tickets, and refunds."""
    ref_now = now or datetime.now(UTC)
    prefix = ref_prefix.strip().upper() if ref_prefix else ""

    def _ref(base_ref: str) -> str:
        return f"{prefix}{base_ref}" if prefix else base_ref

    def _assert_same_owner(existing_owner: uuid.UUID, ref_value: str) -> None:
        if existing_owner != owner_user_id:
            raise ValueError(
                f"Business reference '{ref_value}' is already owned by a different user; "
                "provide --ref-prefix (e.g. 'U2-') to seed isolated records for another owner."
            )

    stats = {
        "customers_inserted": 0,
        "orders_inserted": 0,
        "invoices_inserted": 0,
        "payments_inserted": 0,
        "tickets_inserted": 0,
        "refunds_inserted": 0,
        "skipped_existing": 0,
    }

    customer_specs = [
        (
            "CUST-1001",
            "Aria Patel",
            "Northstar Supply Co.",
            "aria.patel@northstar-demo.example",
            CustomerStatus.ACTIVE.value,
        ),
        (
            "CUST-1002",
            "Marcus Chen",
            "Harborline Retail",
            "marcus.chen@harborline-demo.example",
            CustomerStatus.ACTIVE.value,
        ),
        (
            "CUST-1003",
            "Elena Rostova",
            "Beacon Cloud Ops",
            "elena.rostova@beacon-demo.example",
            CustomerStatus.ACTIVE.value,
        ),
        (
            "CUST-1004",
            "David Kim",
            "Summit Freight Group",
            "david.kim@summit-demo.example",
            CustomerStatus.ACTIVE.value,
        ),
        (
            "CUST-1005",
            "Nadia Alvarez",
            "Solstice BioLabs",
            "nadia.alvarez@solstice-demo.example",
            CustomerStatus.ACTIVE.value,
        ),
        (
            "CUST-1006",
            "Liam O'Connor",
            "Emerald Civic Works",
            "liam.oconnor@emerald-demo.example",
            CustomerStatus.ACTIVE.value,
        ),
        (
            "CUST-1007",
            "Priya Nair",
            "Vanguard Hardware",
            "priya.nair@vanguard-demo.example",
            CustomerStatus.ACTIVE.value,
        ),
        (
            "CUST-1008",
            "Jonas Weber",
            "Alpine Grid Systems",
            "jonas.weber@alpine-demo.example",
            CustomerStatus.INACTIVE.value,
        ),
        (
            "CUST-1009",
            "Sofia Rossi",
            "Veridian Health",
            "sofia.rossi@veridian-demo.example",
            CustomerStatus.ACTIVE.value,
        ),
        (
            "CUST-1010",
            "Tariq Mansoor",
            "Crescent Logistics",
            "tariq.mansoor@crescent-demo.example",
            CustomerStatus.SUSPENDED.value,
        ),
    ]

    customers_by_ref: dict[str, Customer] = {}
    for raw_ref, name, company, email, status_val in customer_specs:
        ref = _ref(raw_ref)
        existing_c = (
            await db.execute(select(Customer).where(Customer.customer_reference == ref))
        ).scalar_one_or_none()
        if existing_c is not None:
            _assert_same_owner(existing_c.owner_user_id, ref)
            customers_by_ref[raw_ref] = existing_c
            stats["skipped_existing"] += 1
            continue
        cust = Customer(
            owner_user_id=owner_user_id,
            customer_reference=ref,
            name=name,
            company_name=company,
            email=email,
            status=status_val,
        )
        db.add(cust)
        await db.flush()
        customers_by_ref[raw_ref] = cust
        stats["customers_inserted"] += 1

    # Order definitions tuple format:
    # (ord_ref, cust_ref, ord_status, ord_days, deliv_days, inv_status, pays, items, refund)
    order_specs: list[
        tuple[
            str,
            str,
            str,
            int,
            int | None,
            str,
            list[tuple[str, str, str, int | None, str]],
            list[tuple[str, str, int, str]],
            tuple[str, str, str, str] | None,
        ]
    ] = [
        (
            "ORD-1001",
            "CUST-1001",
            OrderStatus.DELIVERED.value,
            14,
            10,
            InvoiceStatus.PAID.value,
            [
                (
                    "PAY-1001",
                    "250.00",
                    PaymentStatus.COMPLETED.value,
                    13,
                    PaymentMethodCategory.CARD.value,
                )
            ],
            [
                ("SKU-MON-27", "27-Inch IPS Monitor", 1, "190.00"),
                ("SKU-HUB-USBC", "USB-C Dock Hub", 2, "30.00"),
            ],
            None,
        ),
        (
            "ORD-1002",
            "CUST-1001",
            OrderStatus.CONFIRMED.value,
            3,
            None,
            InvoiceStatus.ISSUED.value,
            [
                (
                    "PAY-1002",
                    "180.00",
                    PaymentStatus.PENDING.value,
                    None,
                    PaymentMethodCategory.BANK_TRANSFER.value,
                )
            ],
            [("SKU-KEY-MECH", "Mechanical Keyboard", 2, "90.00")],
            None,
        ),
        (
            "ORD-1003",
            "CUST-1002",
            OrderStatus.CANCELLED.value,
            6,
            None,
            InvoiceStatus.VOID.value,
            [],
            [("SKU-CAM-HD", "Conference Webcam", 1, "95.00")],
            None,
        ),
        (
            "ORD-1004",
            "CUST-1002",
            OrderStatus.SHIPPED.value,
            4,
            None,
            InvoiceStatus.PAID.value,
            [
                (
                    "PAY-1004",
                    "320.00",
                    PaymentStatus.COMPLETED.value,
                    4,
                    PaymentMethodCategory.CARD.value,
                )
            ],
            [("SKU-CHR-ERGO", "Ergonomic Task Chair", 1, "320.00")],
            None,
        ),
        (
            "ORD-1005",
            "CUST-1003",
            OrderStatus.CONFIRMED.value,
            5,
            None,
            InvoiceStatus.OVERDUE.value,
            [
                (
                    "PAY-1005",
                    "140.00",
                    PaymentStatus.FAILED.value,
                    None,
                    PaymentMethodCategory.CARD.value,
                )
            ],
            [("SKU-SSD-2TB", "NVMe Enterprise SSD", 1, "140.00")],
            None,
        ),
        (
            "ORD-1006",
            "CUST-1003",
            OrderStatus.PARTIALLY_REFUNDED.value,
            16,
            12,
            InvoiceStatus.PAID.value,
            [
                (
                    "PAY-1006",
                    "200.00",
                    PaymentStatus.PARTIALLY_REFUNDED.value,
                    16,
                    PaymentMethodCategory.WIRE.value,
                )
            ],
            [("SKU-AP-PRO", "Wi-Fi 6E Access Point", 2, "100.00")],
            ("REF-1001", "50.00", RefundStatus.COMPLETED.value, "Damaged packaging credit"),
        ),
        (
            "ORD-1007",
            "CUST-1004",
            OrderStatus.REFUNDED.value,
            19,
            15,
            InvoiceStatus.REFUNDED.value,
            [
                (
                    "PAY-1007",
                    "120.00",
                    PaymentStatus.REFUNDED.value,
                    19,
                    PaymentMethodCategory.CARD.value,
                )
            ],
            [("SKU-MIC-DESK", "Studio Desktop Mic", 1, "120.00")],
            ("REF-1002", "120.00", RefundStatus.COMPLETED.value, "Full item return"),
        ),
        (
            "ORD-1008",
            "CUST-1004",
            OrderStatus.DELIVERED.value,
            50,
            45,
            InvoiceStatus.PAID.value,
            [
                (
                    "PAY-1008",
                    "410.00",
                    PaymentStatus.COMPLETED.value,
                    50,
                    PaymentMethodCategory.WIRE.value,
                )
            ],
            [("SKU-UPS-1500", "1500VA Rack UPS", 1, "410.00")],
            None,
        ),
        (
            "ORD-1009",
            "CUST-1005",
            OrderStatus.DELIVERED.value,
            9,
            5,
            InvoiceStatus.PAID.value,
            [
                (
                    "PAY-1009",
                    "80.00",
                    PaymentStatus.COMPLETED.value,
                    9,
                    PaymentMethodCategory.CARD.value,
                ),
                (
                    "PAY-1010",
                    "70.00",
                    PaymentStatus.COMPLETED.value,
                    8,
                    PaymentMethodCategory.WALLET.value,
                ),
            ],
            [("SKU-HEAD-ANC", "Noise-Canceling Headset", 1, "150.00")],
            None,
        ),
        (
            "ORD-1010",
            "CUST-1005",
            OrderStatus.DELIVERED.value,
            11,
            8,
            InvoiceStatus.PAID.value,
            [
                (
                    "PAY-1011",
                    "300.00",
                    PaymentStatus.COMPLETED.value,
                    11,
                    PaymentMethodCategory.BANK_TRANSFER.value,
                )
            ],
            [("SKU-TAB-PRO", "Field Tablet Sleeve Kit", 3, "100.00")],
            ("REF-1003", "100.00", RefundStatus.PENDING.value, "Partial quantity return review"),
        ),
        (
            "ORD-1011",
            "CUST-1006",
            OrderStatus.DELIVERED.value,
            7,
            4,
            InvoiceStatus.PAID.value,
            [
                (
                    "PAY-1012",
                    "225.00",
                    PaymentStatus.COMPLETED.value,
                    7,
                    PaymentMethodCategory.CARD.value,
                )
            ],
            [("SKU-SW-8P", "Managed 8-Port Switch", 1, "225.00")],
            None,
        ),
        (
            "ORD-1012",
            "CUST-1006",
            OrderStatus.DELIVERED.value,
            18,
            14,
            InvoiceStatus.PAID.value,
            [
                (
                    "PAY-1013",
                    "90.00",
                    PaymentStatus.COMPLETED.value,
                    18,
                    PaymentMethodCategory.WALLET.value,
                )
            ],
            [("SKU-CBL-KIT", "CAT6A Patch Bundle", 3, "30.00")],
            None,
        ),
        (
            "ORD-1013",
            "CUST-1007",
            OrderStatus.SHIPPED.value,
            2,
            None,
            InvoiceStatus.PAID.value,
            [
                (
                    "PAY-1014",
                    "540.00",
                    PaymentStatus.COMPLETED.value,
                    2,
                    PaymentMethodCategory.WIRE.value,
                )
            ],
            [("SKU-NAS-4B", "4-Bay NAS Enclosure", 1, "540.00")],
            None,
        ),
        (
            "ORD-1014",
            "CUST-1007",
            OrderStatus.CONFIRMED.value,
            1,
            None,
            InvoiceStatus.ISSUED.value,
            [
                (
                    "PAY-1015",
                    "160.00",
                    PaymentStatus.PENDING.value,
                    None,
                    PaymentMethodCategory.BANK_TRANSFER.value,
                )
            ],
            [("SKU-KVM-2P", "Dual-Monitor KVM", 2, "80.00")],
            None,
        ),
        (
            "ORD-1015",
            "CUST-1008",
            OrderStatus.DELIVERED.value,
            65,
            60,
            InvoiceStatus.PAID.value,
            [
                (
                    "PAY-1016",
                    "275.00",
                    PaymentStatus.COMPLETED.value,
                    65,
                    PaymentMethodCategory.CARD.value,
                )
            ],
            [("SKU-PRINT-MONO", "Workgroup Laser Printer", 1, "275.00")],
            None,
        ),
        (
            "ORD-1016",
            "CUST-1008",
            OrderStatus.CANCELLED.value,
            22,
            None,
            InvoiceStatus.VOID.value,
            [],
            [("SKU-TONER-XL", "High-Yield Toner Pack", 2, "55.00")],
            None,
        ),
        (
            "ORD-1017",
            "CUST-1009",
            OrderStatus.DELIVERED.value,
            6,
            3,
            InvoiceStatus.PAID.value,
            [
                (
                    "PAY-1017",
                    "360.00",
                    PaymentStatus.COMPLETED.value,
                    6,
                    PaymentMethodCategory.CARD.value,
                )
            ],
            [("SKU-BAR-SCAN", "Wireless Barcode Scanner", 4, "90.00")],
            None,
        ),
        (
            "ORD-1018",
            "CUST-1009",
            OrderStatus.DELIVERED.value,
            15,
            11,
            InvoiceStatus.PAID.value,
            [
                (
                    "PAY-1018",
                    "130.00",
                    PaymentStatus.COMPLETED.value,
                    15,
                    PaymentMethodCategory.BANK_TRANSFER.value,
                )
            ],
            [("SKU-LABEL-PR", "Thermal Label Printer", 1, "130.00")],
            None,
        ),
        (
            "ORD-1019",
            "CUST-1010",
            OrderStatus.PENDING.value,
            1,
            None,
            InvoiceStatus.DRAFT.value,
            [],
            [("SKU-RACK-24U", "24U Equipment Cabinet", 1, "620.00")],
            None,
        ),
        (
            "ORD-1020",
            "CUST-1001",
            OrderStatus.DELIVERED.value,
            25,
            20,
            InvoiceStatus.PAID.value,
            [
                (
                    "PAY-1020",
                    "450.00",
                    PaymentStatus.COMPLETED.value,
                    25,
                    PaymentMethodCategory.CARD.value,
                )
            ],
            [("SKU-STAND-DESK", "Motorized Standing Frame", 1, "450.00")],
            None,
        ),
    ]

    orders_by_ref: dict[str, Order] = {}
    for idx, (
        raw_ord_ref,
        cust_ref,
        ord_status,
        order_days_ago,
        deliv_days_ago,
        inv_status,
        pay_list,
        item_list,
        refund_spec,
    ) in enumerate(order_specs, start=1):
        ord_ref = _ref(raw_ord_ref)
        existing_o = (
            await db.execute(select(Order).where(Order.order_reference == ord_ref))
        ).scalar_one_or_none()
        inv_ref = _ref(f"INV-{1000 + idx}")

        if existing_o is not None:
            _assert_same_owner(existing_o.owner_user_id, ord_ref)
            orders_by_ref[raw_ord_ref] = existing_o
            stats["skipped_existing"] += 1
            continue

        order_date = ref_now - timedelta(days=order_days_ago)
        delivery_date = (
            ref_now - timedelta(days=deliv_days_ago) if deliv_days_ago is not None else None
        )
        total = Decimal("0.00")
        order_items: list[OrderItem] = []
        for sku, prod_name, qty, unit_price_str in item_list:
            up = Decimal(unit_price_str)
            lt = (up * qty).quantize(Decimal("0.01"))
            total += lt
            order_items.append(
                OrderItem(
                    sku=sku,
                    product_name=prod_name,
                    quantity=qty,
                    unit_price=up,
                    line_total=lt,
                )
            )

        cust = customers_by_ref[cust_ref]
        order = Order(
            owner_user_id=cust.owner_user_id,
            customer_id=cust.id,
            order_reference=ord_ref,
            status=ord_status,
            order_date=order_date,
            delivery_date=delivery_date,
            total_amount=total,
            currency="USD",
            items=order_items,
        )
        db.add(order)
        await db.flush()
        orders_by_ref[raw_ord_ref] = order
        stats["orders_inserted"] += 1

        existing_inv = (
            await db.execute(select(Invoice).where(Invoice.invoice_reference == inv_ref))
        ).scalar_one_or_none()
        if existing_inv is None:
            invoice = Invoice(
                owner_user_id=cust.owner_user_id,
                order_id=order.id,
                invoice_reference=inv_ref,
                amount=total,
                currency="USD",
                status=inv_status,
                issue_date=order_date,
                due_date=order_date + timedelta(days=30),
            )
            db.add(invoice)
            await db.flush()
            stats["invoices_inserted"] += 1
        else:
            _assert_same_owner(existing_inv.owner_user_id, inv_ref)
            invoice = existing_inv
            stats["skipped_existing"] += 1

        for raw_pay_ref, pay_amt_str, pay_status, pay_days_ago, pay_method in pay_list:
            pay_ref = _ref(raw_pay_ref)
            existing_pay = (
                await db.execute(select(Payment).where(Payment.payment_reference == pay_ref))
            ).scalar_one_or_none()
            if existing_pay is not None:
                _assert_same_owner(existing_pay.owner_user_id, pay_ref)
                stats["skipped_existing"] += 1
                continue
            pay_date = ref_now - timedelta(days=pay_days_ago) if pay_days_ago is not None else None
            db.add(
                Payment(
                    owner_user_id=cust.owner_user_id,
                    order_id=order.id,
                    invoice_id=invoice.id,
                    payment_reference=pay_ref,
                    amount=Decimal(pay_amt_str),
                    currency="USD",
                    status=pay_status,
                    payment_date=pay_date,
                    payment_method_category=pay_method,
                )
            )
            stats["payments_inserted"] += 1

        if refund_spec is not None:
            raw_ref_id, ref_amt, ref_status, ref_reason = refund_spec
            ref_id = _ref(raw_ref_id)
            existing_ref = (
                await db.execute(select(Refund).where(Refund.refund_reference == ref_id))
            ).scalar_one_or_none()
            if existing_ref is not None:
                _assert_same_owner(existing_ref.owner_user_id, ref_id)
                stats["skipped_existing"] += 1
            else:
                db.add(
                    Refund(
                        owner_user_id=cust.owner_user_id,
                        order_id=order.id,
                        refund_reference=ref_id,
                        amount=Decimal(ref_amt),
                        currency="USD",
                        status=ref_status,
                        reason=ref_reason,
                    )
                )
                stats["refunds_inserted"] += 1

    ticket_specs: list[tuple[str, str, str | None, str, str, str, str]] = [
        (
            "TKT-1001",
            "CUST-1001",
            "ORD-1001",
            "Invoice copy and refund eligibility inquiry for ORD-1001",
            (
                "Customer requested invoice INV-1001 confirmation and return eligibility terms "
                "within 30 days."
            ),
            TicketPriority.MEDIUM.value,
            TicketStatus.OPEN.value,
        ),
        (
            "TKT-1002",
            "CUST-1001",
            "ORD-1002",
            "Pending bank transfer settlement for ORD-1002",
            (
                "Accounting requested status update on pending bank transfer payment for "
                "keyboard order."
            ),
            TicketPriority.LOW.value,
            TicketStatus.IN_PROGRESS.value,
        ),
        (
            "TKT-1003",
            "CUST-1002",
            "ORD-1004",
            "Tracking ETA check for shipped chair ORD-1004",
            (
                "Order shipped 2 days ago; customer asked whether refund applies before "
                "delivery arrives."
            ),
            TicketPriority.MEDIUM.value,
            TicketStatus.OPEN.value,
        ),
        (
            "TKT-1004",
            "CUST-1003",
            "ORD-1005",
            "Failed card payment follow-up for ORD-1005",
            (
                "Card authorization declined for INV-1005; customer asked for overdue "
                "invoice breakdown."
            ),
            TicketPriority.HIGH.value,
            TicketStatus.OPEN.value,
        ),
        (
            "TKT-1005",
            "CUST-1003",
            "ORD-1006",
            "Partial credit confirmation on ORD-1006",
            (
                "Partial refund REF-1001 ($50.00) settled; customer asked remaining "
                "refundable balance."
            ),
            TicketPriority.LOW.value,
            TicketStatus.RESOLVED.value,
        ),
        (
            "TKT-1006",
            "CUST-1004",
            "ORD-1007",
            "Full refund receipt confirmation for ORD-1007",
            "Full refund REF-1002 completed for Studio Desktop Mic return.",
            TicketPriority.LOW.value,
            TicketStatus.CLOSED.value,
        ),
        (
            "TKT-1007",
            "CUST-1004",
            "ORD-1008",
            "Return window exception request for ORD-1008",
            (
                "Delivered 45 days ago; customer inquired about return eligibility after "
                "30-day window."
            ),
            TicketPriority.HIGH.value,
            TicketStatus.OPEN.value,
        ),
        (
            "TKT-1008",
            "CUST-1005",
            None,
            "Billing contact email verification",
            "Verified updated billing point of contact for Solstice BioLabs.",
            TicketPriority.LOW.value,
            TicketStatus.RESOLVED.value,
        ),
    ]

    for raw_tkt_ref, t_cust_ref, t_ord_ref, subj, desc, prio, t_status in ticket_specs:
        tkt_ref = _ref(raw_tkt_ref)
        existing_t = (
            await db.execute(select(SupportTicket).where(SupportTicket.ticket_reference == tkt_ref))
        ).scalar_one_or_none()
        if existing_t is not None:
            _assert_same_owner(existing_t.owner_user_id, tkt_ref)
            stats["skipped_existing"] += 1
            continue
        cust = customers_by_ref[t_cust_ref]
        order_obj = orders_by_ref.get(t_ord_ref) if t_ord_ref else None
        db.add(
            SupportTicket(
                owner_user_id=cust.owner_user_id,
                customer_id=cust.id,
                order_id=order_obj.id if order_obj else None,
                ticket_reference=tkt_ref,
                subject=subj,
                description=desc,
                priority=prio,
                status=t_status,
            )
        )
        stats["tickets_inserted"] += 1

    await db.flush()
    return stats


async def _run_cli(owner_email: str, ref_prefix: str | None = None) -> int:
    settings = get_settings()
    email = owner_email.strip().lower()
    if not email:
        print("ERROR: --owner-email must be provided.", file=sys.stderr)
        return 1

    engine = build_async_engine(settings)
    session_factory = build_session_factory(engine)
    try:
        async with session_factory() as db:
            user = await UserRepository(db).get_by_email(email)
            if user is None or not user.is_active:
                print(
                    f"ERROR: Active user not found for email '{email}'.",
                    file=sys.stderr,
                )
                return 1
            try:
                counts = await seed_business_dataset(
                    db=db,
                    owner_user_id=user.id,
                    ref_prefix=ref_prefix,
                )
            except ValueError as exc:
                await db.rollback()
                print(f"ERROR: {exc}", file=sys.stderr)
                return 1
            await db.commit()
            print(
                f"Seeded synthetic business dataset for owner={user.email} "
                f"(role={user.role.value}): {counts}"
            )
            return 0
    finally:
        await engine.dispose()


def main() -> None:
    """CLI entrypoint."""
    parser = argparse.ArgumentParser(
        description="Idempotently seed Phase 5 synthetic business records for a specific account."
    )
    parser.add_argument(
        "--owner-email",
        required=True,
        help="Explicit active account email that will own the seeded synthetic records.",
    )
    parser.add_argument(
        "--ref-prefix",
        default=None,
        help="Optional prefix for references when seeding a separate owner account.",
    )
    args = parser.parse_args()
    raise SystemExit(asyncio.run(_run_cli(args.owner_email, args.ref_prefix)))


if __name__ == "__main__":
    main()
