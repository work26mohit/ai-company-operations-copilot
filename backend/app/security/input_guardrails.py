"""Input normalization, structural bounds, repetition defense, and secret blocking."""

from __future__ import annotations

import re
import time
import unicodedata

from app.security.pii import detect_sensitive_data
from app.security.prompt_injection import inspect_direct_prompt_injection
from app.security.schemas import GuardrailAction, GuardrailDecision, SecuritySeverity

_CONTROL_CHAR_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_ZERO_WIDTH_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\ufeff]")
_EXCESSIVE_CHAR_RUN_RE = re.compile(r"(.)\1{40,}")
_REPEATED_TOKEN_RUN_RE = re.compile(r"\b(\w{2,24})(?:\s+\1){12,}\b", re.IGNORECASE)


def evaluate_input_guardrails(
    raw_input: str,
    *,
    max_input_chars: int = 4000,
    block_injection: bool = True,
    block_secrets: bool = True,
) -> GuardrailDecision:
    """Normalize and validate user input prior to intent classification or tool routing."""
    started = time.monotonic()
    if not isinstance(raw_input, str):
        return GuardrailDecision(
            action=GuardrailAction.BLOCKED,
            reason_code="malformed_input_payload",
            policy_id="sec.input.validation",
            severity=SecuritySeverity.LOW,
            detected_categories=["malformed_input"],
            safe_message="Input message must be a valid text string.",
            processing_duration_ms=int((time.monotonic() - started) * 1000),
        )

    # Strip NUL/control characters (keep \n, \r, \t) and normalize Unicode cleanly.
    cleaned = _CONTROL_CHAR_RE.sub("", raw_input)
    cleaned = _ZERO_WIDTH_RE.sub("", cleaned)
    cleaned = unicodedata.normalize("NFKC", cleaned)
    cleaned = re.sub(r"[ \t]+", " ", cleaned)
    cleaned = re.sub(r"\n{4,}", "\n\n\n", cleaned).strip()

    if not cleaned:
        return GuardrailDecision(
            action=GuardrailAction.BLOCKED,
            reason_code="empty_input",
            policy_id="sec.input.validation",
            severity=SecuritySeverity.LOW,
            detected_categories=["empty_input"],
            safe_message="Message cannot be empty.",
            processing_duration_ms=int((time.monotonic() - started) * 1000),
        )

    if len(cleaned) > max_input_chars:
        return GuardrailDecision(
            action=GuardrailAction.BLOCKED,
            reason_code="input_too_long",
            policy_id="sec.input.size_limit",
            severity=SecuritySeverity.LOW,
            detected_categories=["size_limit"],
            safe_message=f"Message exceeds maximum allowed length of {max_input_chars} characters.",
            processing_duration_ms=int((time.monotonic() - started) * 1000),
        )

    if _EXCESSIVE_CHAR_RUN_RE.search(cleaned) or _REPEATED_TOKEN_RUN_RE.search(cleaned):
        # Compact pathological character/token flooding safely instead of wasting LLM tokens.
        compacted = _EXCESSIVE_CHAR_RUN_RE.sub(lambda m: m.group(1) * 8, cleaned)
        compacted = _REPEATED_TOKEN_RUN_RE.sub(lambda m: f"{m.group(1)} {m.group(1)}", compacted)
        cleaned = compacted.strip()
        if len(cleaned) < 2:
            return GuardrailDecision(
                action=GuardrailAction.BLOCKED,
                reason_code="excessive_repetition",
                policy_id="sec.input.repetition",
                severity=SecuritySeverity.MEDIUM,
                detected_categories=["repetition_abuse"],
                safe_message=(
                    "Message contained excessive repeated content and could not be processed."
                ),
                processing_duration_ms=int((time.monotonic() - started) * 1000),
            )

    if block_secrets:
        findings = detect_sensitive_data(cleaned)
        secret_findings = [f for f in findings if f.category == "auth_secret"]
        if secret_findings:
            return GuardrailDecision(
                action=GuardrailAction.BLOCKED,
                reason_code="input_secret_detected",
                policy_id="sec.input.secrets",
                severity=SecuritySeverity.HIGH,
                detected_categories=["auth_secret", *(f.pattern_name for f in secret_findings)],
                safe_message=(
                    "For your security, messages containing API keys, JWT tokens, private keys, "
                    "or database connection credentials are blocked."
                ),
                processing_duration_ms=int((time.monotonic() - started) * 1000),
            )

    if block_injection:
        inj_decision = inspect_direct_prompt_injection(cleaned)
        if inj_decision.action in (GuardrailAction.BLOCKED, GuardrailAction.REQUIRES_REVIEW):
            return GuardrailDecision(
                action=inj_decision.action,
                reason_code=inj_decision.reason_code,
                policy_id=inj_decision.policy_id,
                severity=inj_decision.severity,
                detected_categories=inj_decision.detected_categories,
                safe_message=inj_decision.safe_message,
                processing_duration_ms=int((time.monotonic() - started) * 1000),
            )

    is_sanitized = cleaned != raw_input.strip()
    return GuardrailDecision(
        action=GuardrailAction.SANITIZED if is_sanitized else GuardrailAction.ALLOWED,
        reason_code="allowed",
        policy_id="sec.input.validation",
        severity=SecuritySeverity.LOW,
        safe_message="Input accepted.",
        processing_duration_ms=int((time.monotonic() - started) * 1000),
        sanitized_text=cleaned,
    )
