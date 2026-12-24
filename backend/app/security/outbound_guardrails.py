"""Strict outbound query guardrails protecting external web search providers."""

from __future__ import annotations

import re
import time
import unicodedata
from urllib.parse import unquote

from app.security.pii import detect_sensitive_data
from app.security.schemas import GuardrailAction, GuardrailDecision, SecuritySeverity

_ZERO_WIDTH_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\ufeff]")
_INTERNAL_HOST_RE = re.compile(
    r"(?i)\b(?:localhost|127\.0\.0\.1|0\.0\.0\.0|169\.254\.169\.254|[a-z0-9-]+\.internal|"
    r"[a-z0-9-]+\.local)\b"
)


def inspect_outbound_search_query(raw_query: str) -> GuardrailDecision:
    """Validate an outbound web search query against encoded/obfuscated sensitive data."""
    started = time.monotonic()
    # Decode URL-encoded sequences cleanly up to 2 passes to stop %2D / %40 bypasses.
    decoded = raw_query or ""
    for _ in range(2):
        candidate = unquote(decoded)
        if candidate == decoded:
            break
        decoded = candidate
    normalized = unicodedata.normalize("NFKC", decoded)
    normalized = _ZERO_WIDTH_RE.sub("", normalized)
    collapsed = " ".join(normalized.split()).strip()

    if len(collapsed) < 2:
        return GuardrailDecision(
            action=GuardrailAction.BLOCKED,
            reason_code="empty_outbound_query",
            policy_id="sec.outbound.search",
            severity=SecuritySeverity.LOW,
            detected_categories=["empty_query"],
            safe_message="Search query cannot be empty.",
            processing_duration_ms=int((time.monotonic() - started) * 1000),
        )

    findings = detect_sensitive_data(collapsed)
    cats: list[str] = []
    for item in findings:
        if item.category not in cats:
            cats.append(item.category)
    if _INTERNAL_HOST_RE.search(collapsed):
        if "internal_target" not in cats:
            cats.append("internal_target")

    elapsed_ms = int((time.monotonic() - started) * 1000)
    if cats:
        sev = (
            SecuritySeverity.CRITICAL
            if "auth_secret" in cats
            else SecuritySeverity.HIGH
        )
        return GuardrailDecision(
            action=GuardrailAction.BLOCKED,
            reason_code="sensitive_search_query",
            policy_id="sec.outbound.search",
            severity=sev,
            detected_categories=cats,
            safe_message=(
                "External web search blocked because the query contains private business "
                "identifiers, personal data, internal hostnames, or credentials."
            ),
            processing_duration_ms=elapsed_ms,
        )

    return GuardrailDecision(
        action=GuardrailAction.ALLOWED,
        reason_code="allowed",
        policy_id="sec.outbound.search",
        severity=SecuritySeverity.LOW,
        safe_message="Outbound query allowed.",
        processing_duration_ms=elapsed_ms,
        sanitized_text=collapsed[:300],
    )
