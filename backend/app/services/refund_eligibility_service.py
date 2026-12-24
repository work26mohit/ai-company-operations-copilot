"""Deterministic demonstration refund eligibility evaluation service (read-only)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from app.models.business import (
    Order,
    OrderStatus,
    Payment,
    PaymentStatus,
    Refund,
    RefundStatus,
)
from app.schemas.business import RefundEligibilityOutput

_QUANT = Decimal("0.01")

_POLICY_SUMMARY = (
    "Demonstration platform refund policy: completed payment required; only delivered or "
    "partially refunded orders (plus paid cancelled orders) qualify; delivered orders must be "
    "within the {window_days}-day return window; prior completed and pending refunds reduce the "
    "remaining refundable balance. Evaluation only — no refund is created."
)


class RefundEligibilityService:
    """Evaluates refund eligibility deterministically using Decimal math and an injected clock."""

    def __init__(
        self,
        *,
        refund_window_days: int = 30,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._refund_window_days = refund_window_days
        self._clock = clock or (lambda: datetime.now(UTC))

    def evaluate(
        self,
        *,
        order: Order | None,
        order_reference: str,
        payments: list[Payment] | None = None,
        refunds: list[Refund] | None = None,
        requested_amount: Decimal | None = None,
        currency: str | None = None,
    ) -> RefundEligibilityOutput:
        """Compute authoritative eligibility and exact refundable balance."""
        policy_text = _POLICY_SUMMARY.format(window_days=self._refund_window_days)

        if order is None:
            return RefundEligibilityOutput(
                order_reference=order_reference,
                eligible=False,
                reason_codes=["ORDER_NOT_FOUND"],
                explanation=(
                    f"Order {order_reference} was not found within your authorized scope."
                ),
                max_eligible_refund_amount=Decimal("0.00"),
                policy_summary=policy_text,
            )

        order_payments = list(payments if payments is not None else order.payments)
        order_refunds = list(refunds if refunds is not None else order.refunds)
        order_currency = order.currency.upper()

        collected_paid = sum(
            (
                Decimal(str(p.amount))
                for p in order_payments
                if p.currency.upper() == order_currency
                and p.status
                in {
                    PaymentStatus.COMPLETED.value,
                    PaymentStatus.PARTIALLY_REFUNDED.value,
                    PaymentStatus.REFUNDED.value,
                }
            ),
            Decimal("0.00"),
        ).quantize(_QUANT)

        completed_refunded = sum(
            (
                Decimal(str(r.amount))
                for r in order_refunds
                if r.currency.upper() == order_currency and r.status == RefundStatus.COMPLETED.value
            ),
            Decimal("0.00"),
        ).quantize(_QUANT)

        pending_refunded = sum(
            (
                Decimal(str(r.amount))
                for r in order_refunds
                if r.currency.upper() == order_currency and r.status == RefundStatus.PENDING.value
            ),
            Decimal("0.00"),
        ).quantize(_QUANT)

        order_total = Decimal(str(order.total_amount)).quantize(_QUANT)
        capped_paid = min(order_total, collected_paid).quantize(_QUANT)
        remaining_refundable = max(
            Decimal("0.00"),
            (capped_paid - completed_refunded - pending_refunded).quantize(_QUANT),
        )

        reasons: list[str] = []
        notes: list[str] = []

        if requested_amount is not None:
            req_dec = Decimal(str(requested_amount)).quantize(_QUANT)
            if req_dec <= Decimal("0.00"):
                reasons.append("INVALID_REFUND_AMOUNT")
                notes.append("Requested refund amount must be strictly positive.")

        if currency is not None and currency.strip().upper() != order_currency:
            reasons.append("CURRENCY_MISMATCH")
            notes.append(
                f"Requested currency {currency.strip().upper()} does not match order currency "
                f"{order_currency}."
            )

        if collected_paid <= Decimal("0.00"):
            reasons.append("PAYMENT_NOT_COMPLETED")
            notes.append("Order does not have a completed payment.")

        if order.status == OrderStatus.REFUNDED.value:
            reasons.append("ALREADY_FULLY_REFUNDED")
            notes.append("Order has already been fully refunded.")
        elif order.status in {
            OrderStatus.PENDING.value,
            OrderStatus.CONFIRMED.value,
            OrderStatus.SHIPPED.value,
        }:
            reasons.append("ORDER_STATUS_NOT_ELIGIBLE")
            notes.append(
                f"Order status '{order.status}' is not eligible under the demonstration policy "
                "(shipment/fulfillment must be delivered before refund evaluation)."
            )
        elif order.status == OrderStatus.CANCELLED.value:
            if collected_paid <= Decimal("0.00"):
                if "ORDER_STATUS_NOT_ELIGIBLE" not in reasons:
                    reasons.append("ORDER_STATUS_NOT_ELIGIBLE")
                notes.append("Cancelled order has no settled payment to refund.")
            elif remaining_refundable <= Decimal("0.00"):
                if "ALREADY_FULLY_REFUNDED" not in reasons:
                    reasons.append("ALREADY_FULLY_REFUNDED")
                if pending_refunded > Decimal("0.00"):
                    notes.append(
                        f"A pending refund of {pending_refunded} {order_currency} already consumes "
                        "the remaining refundable balance."
                    )
                else:
                    notes.append("Remaining refundable balance is 0.00.")

        if order.status in {
            OrderStatus.DELIVERED.value,
            OrderStatus.PARTIALLY_REFUNDED.value,
        }:
            if remaining_refundable <= Decimal("0.00") and collected_paid > Decimal("0.00"):
                if "ALREADY_FULLY_REFUNDED" not in reasons:
                    reasons.append("ALREADY_FULLY_REFUNDED")
                if pending_refunded > Decimal("0.00"):
                    notes.append(
                        f"A pending refund of {pending_refunded} {order_currency} already consumes "
                        "the remaining refundable balance."
                    )
                else:
                    notes.append("Remaining refundable balance is 0.00.")

            anchor = order.delivery_date or order.order_date
            if anchor.tzinfo is None:
                anchor = anchor.replace(tzinfo=UTC)
            now = self._clock()
            if now.tzinfo is None:
                now = now.replace(tzinfo=UTC)
            window_cutoff = anchor + timedelta(days=self._refund_window_days)
            if now > window_cutoff:
                reasons.append("REFUND_WINDOW_EXPIRED")
                days_since = (now - anchor).days
                notes.append(
                    f"Delivered {days_since} days ago, exceeding the "
                    f"{self._refund_window_days}-day return window."
                )

        if requested_amount is not None:
            req_dec = Decimal(str(requested_amount)).quantize(_QUANT)
            if (
                req_dec > Decimal("0.00")
                and req_dec > remaining_refundable
                and "ALREADY_FULLY_REFUNDED" not in reasons
                and "PAYMENT_NOT_COMPLETED" not in reasons
            ):
                reasons.append("AMOUNT_EXCEEDS_REFUNDABLE_BALANCE")
                notes.append(
                    f"Requested {req_dec} {order_currency} exceeds the remaining refundable "
                    f"balance of {remaining_refundable} {order_currency}."
                )

        if not reasons and remaining_refundable > Decimal("0.00"):
            pending_note = (
                f" (after subtracting {pending_refunded} {order_currency} in pending refunds)"
                if pending_refunded > Decimal("0.00")
                else ""
            )
            return RefundEligibilityOutput(
                order_reference=order.order_reference,
                eligible=True,
                reason_codes=["ELIGIBLE"],
                explanation=(
                    f"Order {order.order_reference} is eligible for a refund of up to "
                    f"{remaining_refundable} {order_currency}{pending_note}. "
                    "Read-only eligibility evaluation only; no refund was created."
                ),
                max_eligible_refund_amount=remaining_refundable,
                already_refunded_amount=completed_refunded,
                pending_refund_amount=pending_refunded,
                currency=order_currency,
                policy_summary=policy_text,
            )

        if not reasons:
            reasons.append("ALREADY_FULLY_REFUNDED")
            notes.append("No remaining refundable balance is available.")

        return RefundEligibilityOutput(
            order_reference=order.order_reference,
            eligible=False,
            reason_codes=reasons,
            explanation=" ".join(notes).strip(),
            max_eligible_refund_amount=Decimal("0.00"),
            already_refunded_amount=completed_refunded,
            pending_refund_amount=pending_refunded,
            currency=order_currency,
            policy_summary=policy_text,
        )
