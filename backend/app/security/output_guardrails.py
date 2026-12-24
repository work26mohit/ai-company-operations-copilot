"""Output guardrails for redacting secrets, stack traces, and unsafe links safely."""

from __future__ import annotations

import re
import time

from app.security.pii import redact_for_boundary
from app.security.schemas import (
    DataBoundary,
    GuardrailAction,
    GuardrailDecision,
    SecuritySeverity,
)

_TRACEBACK_RE = re.compile(
    r"Traceback \(most recent call last\):[\s\S]{0,4000}?(?=\n\n|\Z)",
    re.IGNORECASE,
)
_UNSAFE_MD_LINK_RE = re.compile(
    r"\[([^\]]{1,200})\]\(\s*(?:javascript|data|vbscript|file):[^)]*\)",
    re.IGNORECASE,
)


def evaluate_output_guardrails(
    text: str,
    *,
    boundary: DataBoundary = DataBoundary.USER_OUTPUT,
    redact_pii: bool = False,
) -> GuardrailDecision:
    """Inspect and redact secrets, stack traces, and unsafe markdown links without dropping refs."""
    started = time.monotonic()
    if not text:
        return GuardrailDecision(
            action=GuardrailAction.ALLOWED,
            reason_code="allowed",
            policy_id="sec.output.validation",
            severity=SecuritySeverity.LOW,
            safe_message="Empty output allowed.",
            processing_duration_ms=0,
            sanitized_text=text,
            redaction_count=0,
        )

    redacted, count, categories = redact_for_boundary(
        text,
        boundary=boundary,
        redact_pii=redact_pii,
        allow_business_identifiers=True,
    )

    redacted, tb_count = _TRACEBACK_RE.subn("[REDACTED-INTERNAL-TRACEBACK]", redacted)
    if tb_count:
        count += tb_count
        categories.append("stack_trace")

    redacted, link_count = _UNSAFE_MD_LINK_RE.subn(r"\1", redacted)
    if link_count:
        count += link_count
        categories.append("unsafe_link")

    elapsed_ms = int((time.monotonic() - started) * 1000)
    if count > 0:
        sev = (
            SecuritySeverity.HIGH
            if "auth_secret" in categories or "financial_id" in categories
            else SecuritySeverity.MEDIUM
        )
        return GuardrailDecision(
            action=GuardrailAction.SANITIZED,
            reason_code="output_redacted",
            policy_id="sec.output.validation",
            severity=sev,
            detected_categories=categories,
            safe_message="Output sanitized to protect sensitive data.",
            processing_duration_ms=elapsed_ms,
            sanitized_text=redacted,
            redaction_count=count,
        )

    return GuardrailDecision(
        action=GuardrailAction.ALLOWED,
        reason_code="allowed",
        policy_id="sec.output.validation",
        severity=SecuritySeverity.LOW,
        safe_message="Output passed.",
        processing_duration_ms=elapsed_ms,
        sanitized_text=text,
        redaction_count=0,
    )
