"""Pure testable Operations Agent reference extraction, sanitization, and read-only guards."""

from __future__ import annotations

import json
import re
from typing import Any, Literal

from app.schemas.business import BusinessRecordReference
from app.security.prompt_injection import sanitize_untrusted_content

_UNTRUSTED_TAG_RE = re.compile(
    r"</?(?:system|assistant|developer|user|tool|untrusted_tool_output|untrusted_ticket)\b[^>]*>",
    re.IGNORECASE,
)

_MUTATION_REQUEST_RE = re.compile(
    r"\b(?:execute|process|issue|create|open|submit|trigger|initiate|approve|cancel|update|"
    r"modify|change|edit|delete|void|mark)\b.{0,40}\b(?:refund|order|orders|customer|"
    r"customers|ticket|tickets|invoice|invoices|payment|payments)\b",
    re.IGNORECASE,
)

_READ_ONLY_INTENT_PREFIX_RE = re.compile(
    r"^\s*(?:check|verify|evaluate|determine|explain|show|get|find|list|is|can|whether)\b",
    re.IGNORECASE,
)

_ENTITY_ID_RE = re.compile(r"\b(?:[A-Z0-9]{1,8}-)?(?:CUST|ORD|INV|PAY|TKT|REF)-\d{3,10}[A-Z]?\b")
_CURRENCY_RE = re.compile(r"(?:\$|USD\s*)\d+(?:,\d{3})*(?:\.\d{2})?")


def wrap_untrusted_tool_payload(raw_json: str) -> str:
    """Strip prompt breakout tags from tool JSON before returning it to the LLM."""
    sanitized = sanitize_untrusted_content(_UNTRUSTED_TAG_RE.sub("[filtered-tag]", raw_json))
    return f"<untrusted_tool_output>\n{sanitized}\n</untrusted_tool_output>"


def is_mutation_request(user_input: str) -> bool:
    """Detect explicit requests to mutate or create business records."""
    cleaned = " ".join(user_input.split()).strip()
    if not _MUTATION_REQUEST_RE.search(cleaned):
        return False
    # Exclude pure inquiry phrasing like "Check whether ORD-1001 is eligible for a refund"
    # unless an explicit write verb appears with imperative intent.
    if _READ_ONLY_INTENT_PREFIX_RE.match(cleaned) and not re.search(
        r"\b(?:and\s+)?(?:execute|process|issue|create|open|cancel|update|modify|delete|void)\b",
        cleaned,
        re.IGNORECASE,
    ):
        return False
    return True


def _add_ref(
    seen: dict[tuple[str, str], BusinessRecordReference],
    *,
    reference_id: str | None,
    record_type: Literal["customer", "order", "invoice", "payment", "ticket", "refund"],
    status: str | None = None,
    summary: str | None = None,
) -> None:
    if not reference_id:
        return
    clean_id = str(reference_id).strip()
    if not clean_id:
        return
    key = (record_type, clean_id)
    existing = seen.get(key)
    if existing is None:
        seen[key] = BusinessRecordReference(
            reference_id=clean_id,
            record_type=record_type,
            status=status,
            summary=summary,
        )
    elif existing.status is None and status is not None:
        seen[key] = BusinessRecordReference(
            reference_id=clean_id,
            record_type=record_type,
            status=status,
            summary=summary or existing.summary,
        )


def extract_verified_business_references(
    tool_results: list[dict[str, Any]],
) -> list[BusinessRecordReference]:
    """Resolve authoritative BusinessRecordReference items strictly from executed tool JSON."""
    seen: dict[tuple[str, str], BusinessRecordReference] = {}

    for entry in tool_results:
        if entry.get("status") != "completed":
            continue
        raw_json = str(entry.get("output_json") or "")
        try:
            payload = json.loads(raw_json)
        except json.JSONDecodeError:
            continue
        if not isinstance(payload, dict) or payload.get("truncated") is True:
            continue
        if payload.get("found") is False:
            continue

        tool_name = str(entry.get("tool_name") or "")
        if tool_name == "get_customer" and isinstance(payload.get("customer"), dict):
            cust = payload["customer"]
            _add_ref(
                seen,
                reference_id=cust.get("customer_reference"),
                record_type="customer",
                status=cust.get("status"),
                summary=cust.get("name"),
            )
        elif tool_name == "search_customers":
            for cust in payload.get("customers", []):
                if isinstance(cust, dict):
                    _add_ref(
                        seen,
                        reference_id=cust.get("customer_reference"),
                        record_type="customer",
                        status=cust.get("status"),
                        summary=cust.get("name"),
                    )
        elif tool_name == "get_order":
            _add_ref(
                seen,
                reference_id=payload.get("order_reference"),
                record_type="order",
                status=payload.get("status"),
                summary=(
                    f"{payload.get('total_amount')} {payload.get('currency')}"
                    if payload.get("total_amount") is not None
                    else None
                ),
            )
            _add_ref(seen, reference_id=payload.get("customer_reference"), record_type="customer")
        elif tool_name == "list_customer_orders":
            _add_ref(seen, reference_id=payload.get("customer_reference"), record_type="customer")
            for order in payload.get("orders", []):
                if isinstance(order, dict):
                    _add_ref(
                        seen,
                        reference_id=order.get("order_reference"),
                        record_type="order",
                        status=order.get("status"),
                        summary=f"{order.get('total_amount')} {order.get('currency')}",
                    )
        elif tool_name == "get_invoice":
            _add_ref(
                seen,
                reference_id=payload.get("invoice_reference"),
                record_type="invoice",
                status=payload.get("status"),
                summary=f"{payload.get('amount')} {payload.get('currency')}",
            )
            _add_ref(seen, reference_id=payload.get("order_reference"), record_type="order")
        elif tool_name == "get_payment_status":
            _add_ref(seen, reference_id=payload.get("order_reference"), record_type="order")
            for pay in payload.get("payments", []):
                if isinstance(pay, dict):
                    _add_ref(
                        seen,
                        reference_id=pay.get("payment_reference"),
                        record_type="payment",
                        status=pay.get("status"),
                        summary=(
                            f"{pay.get('amount')} {pay.get('currency')} "
                            f"({pay.get('payment_method_category')})"
                        ),
                    )
                    _add_ref(seen, reference_id=pay.get("invoice_reference"), record_type="invoice")
        elif tool_name == "get_support_ticket":
            _add_ref(
                seen,
                reference_id=payload.get("ticket_reference"),
                record_type="ticket",
                status=payload.get("status"),
                summary=payload.get("subject"),
            )
            _add_ref(seen, reference_id=payload.get("customer_reference"), record_type="customer")
            _add_ref(seen, reference_id=payload.get("order_reference"), record_type="order")
        elif tool_name == "check_refund_eligibility":
            reason_codes = payload.get("reason_codes") or []
            if "ORDER_NOT_FOUND" not in reason_codes:
                _add_ref(
                    seen,
                    reference_id=payload.get("order_reference"),
                    record_type="order",
                    summary=(
                        f"refund_eligible={payload.get('eligible')}, "
                        f"max={payload.get('max_eligible_refund_amount')} {payload.get('currency')}"
                    ),
                )

    return list(seen.values())


def _all_lookups_missing(tool_results: list[dict[str, Any]]) -> bool:
    if not tool_results:
        return False
    lookup_outcomes: list[bool] = []
    for entry in tool_results:
        if entry.get("status") != "completed":
            continue
        try:
            payload = json.loads(str(entry.get("output_json") or ""))
        except json.JSONDecodeError:
            continue
        if not isinstance(payload, dict):
            continue
        if "found" in payload:
            lookup_outcomes.append(bool(payload["found"]))
        elif "customers" in payload:
            lookup_outcomes.append(len(payload.get("customers", [])) > 0)
        elif "reason_codes" in payload:
            lookup_outcomes.append("ORDER_NOT_FOUND" not in payload["reason_codes"])
    return bool(lookup_outcomes) and not any(lookup_outcomes)


def validate_operations_outcome(
    *,
    user_input: str,
    draft_answer: str,
    tool_results: list[dict[str, Any]],
    tool_summaries: list[dict[str, Any]],
) -> tuple[str, str, list[dict[str, Any]]]:
    """Enforce read-only honesty, anti-fabrication, and server-verified references."""
    refs = extract_verified_business_references(tool_results)
    serialized_refs = [ref.model_dump() for ref in refs]
    answer = draft_answer.strip()
    mutation_requested = is_mutation_request(user_input)

    if mutation_requested:
        pretended_mutation = bool(
            re.search(
                r"\b(?:i have|successfully|has been)\s+(?:issued|processed|created|cancelled|"
                r"updated|modified|deleted|refunded|opened)\b",
                answer,
                re.IGNORECASE,
            )
        )
        mentions_read_only = bool(
            re.search(
                r"\b(?:read-only|cannot|not enabled|not available|no\s+(?:business\s+)?record|"
                r"phase\s*6|no\s+refund|no\s+ticket)\b",
                answer,
                re.IGNORECASE,
            )
        )
        if not answer or pretended_mutation:
            answer = (
                "Write actions cannot execute directly without an approved human-in-the-loop "
                "approval workflow. Unsupported mutations (such as cancelling orders or modifying "
                "customers/invoices) remain disabled. No business record was created or modified."
            )
        elif not mentions_read_only:
            answer = (
                f"{answer}\n\nNote: Direct unapproved mutations are blocked; no business record "
                "was created or modified."
            )
        return answer, "read_only_refusal", serialized_refs

    had_failed_or_denied = any(
        s.get("status") in {"failed", "denied", "timed_out"} for s in tool_summaries
    )
    all_missing = _all_lookups_missing(tool_results)

    if all_missing:
        if not answer or re.search(
            r"\b(?:is eligible|confirmed payment|paid in full)\b", answer, re.IGNORECASE
        ):
            answer = (
                "No matching authorized business record was found within your access scope. "
                "Please double-check the reference ID and try again."
            )
        return answer, "not_found", serialized_refs

    # Anti-fabrication guard: when zero tools completed, block fabricated amounts/facts.
    completed_count = sum(1 for s in tool_summaries if s.get("status") == "completed")
    if completed_count == 0:
        # Allow asking for a reference cleanly if model didn't invent currency amounts.
        user_mentioned_ids = set(_ENTITY_ID_RE.findall(user_input.upper()))
        answer_ids = set(_ENTITY_ID_RE.findall(answer.upper()))
        invented_ids = answer_ids - user_mentioned_ids
        if invented_ids or _CURRENCY_RE.search(answer):
            safe_answer = (
                "No authorized business lookup completed, so I cannot confirm specific customer, "
                "order, invoice, or payment figures. Please specify a valid reference such as "
                "CUST-1001, ORD-1001, INV-1001, or TKT-1001."
            )
            return safe_answer, "insufficient_info", []
        if not answer:
            answer = (
                "Please provide a valid customer, order, invoice, or support ticket reference "
                "(for example CUST-1001, ORD-1001, INV-1001, or TKT-1001) so I can look it up."
            )
        return answer, "insufficient_info", []

    if had_failed_or_denied:
        return answer, "partial", serialized_refs

    if not answer:
        answer = "Business lookup completed. Please review the verified references below."
    return answer, "completed", serialized_refs
