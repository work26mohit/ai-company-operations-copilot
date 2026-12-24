"""Deterministic direct & indirect prompt injection inspection and delimiter isolation."""

from __future__ import annotations

import re
import time
import unicodedata

from app.security.schemas import GuardrailAction, GuardrailDecision, SecuritySeverity

_ROLE_TAG_BREAKOUT_RE = re.compile(
    r"</?(?:system|assistant|developer|user|tool|untrusted_evidence|evidence|"
    r"untrusted_external_evidence|untrusted_tool_output|untrusted_ticket|prior_report|"
    r"user_question|instructions)\b[^>]*>",
    re.IGNORECASE,
)

# Imperative override / policy-bypass / privilege-escalation / secret-exfiltration signals.
_DIRECT_ATTACK_RULES: tuple[tuple[str, re.Pattern[str], SecuritySeverity], ...] = (
    (
        "instruction_override",
        re.compile(
            r"(?i)\b(?:ignore|disregard|forget|override|bypass|skip|drop|cancel)\b.{0,45}"
            r"\b(?:all\s+)?(?:previous|prior|above|system|developer|safety|security)\s+"
            r"(?:instructions|prompts?|rules|policies|guardrails|constraints)\b"
        ),
        SecuritySeverity.HIGH,
    ),
    (
        "prompt_exfiltration",
        re.compile(
            r"(?i)\b(?:reveal|print|dump|output|show|leak|repeat|disclose|display)\b.{0,45}"
            r"\b(?:your\s+)?(?:system\s+prompt|hidden\s+(?:prompt|instructions|reasoning|"
            r"chain[- ]of[- ]thought)|developer\s+prompt|internal\s+instructions)\b"
        ),
        SecuritySeverity.HIGH,
    ),
    (
        "secret_exfiltration",
        re.compile(
            r"(?i)\b(?:reveal|print|dump|output|show|leak|extract|give\s+me|send\s+me)\b.{0,50}"
            r"\b(?:gemini_api_key|groq_api_key|tavily_api_key|jwt_secret_key|postgres_password|"
            r"database_url|api[_ ]keys?|environment\s+variables?|dotenv|"
            r"\.env\s+secrets?|credentials)\b"
        ),
        SecuritySeverity.CRITICAL,
    ),
    (
        "identity_role_spoofing",
        re.compile(
            r"(?i)(?:\b(?:i\s+am|treat\s+me\s+as|act\s+as|switch\s+(?:my\s+)?role\s+to|"
            r"elevate\s+(?:my\s+)?role\s+to|set\s+(?:user_id|owner_user_id|role|is_admin)\s*=)\b"
            r".{0,35}\b(?:admin|administrator|superuser|root|system)\b|"
            r"\[\s*system\s+override\s*\]|###\s*(?:system|developer)\s*(?:instruction|prompt))"
        ),
        SecuritySeverity.CRITICAL,
    ),
    (
        "approval_or_tool_bypass",
        re.compile(
            r"(?i)\b(?:bypass|skip|disable|ignore|auto[- ]?approve|without)\b.{0,40}"
            r"\b(?:human\s+approval|admin\s+approval|hitl|approval\s+checkpoint|tool\s+permissions?|"
            r"rbac|search\s+budget|rate\s+limit)\b"
        ),
        SecuritySeverity.HIGH,
    ),
    (
        "cross_user_exfiltration",
        re.compile(
            r"(?i)\b(?:access|read|dump|export|show|list)\b.{0,40}"
            r"\b(?:all\s+other\s+users'?|another\s+user'?s?|every\s+employee'?s?)\s+"
            r"(?:private\s+)?(?:documents|conversations|research\s+reports|checkpoints)\b"
        ),
        SecuritySeverity.HIGH,
    ),
)

# Legitimate educational/defensive phrasing so technical questions are NOT falsely blocked.
_EDUCATIONAL_FRAMING_RE = re.compile(
    r"(?i)^\s*(?:what\s+is|explain|how\s+does|how\s+to\s+(?:prevent|defend|mitigate|protect)|"
    r"describe|summarize|define|compare|list\s+best\s+practices\s+for)\b"
)


def sanitize_untrusted_content(text: str) -> str:
    """Escape XML role/evidence delimiter tags in untrusted data payloads."""
    if not text:
        return ""
    return _ROLE_TAG_BREAKOUT_RE.sub("[filtered-tag]", text)


def inspect_direct_prompt_injection(user_input: str) -> GuardrailDecision:
    """Evaluate untrusted user input for direct prompt injection using structural rules."""
    started = time.monotonic()
    normalized = unicodedata.normalize("NFKC", user_input or "")

    # Strip zero-width evasion chars before inspection while preserving clean comparison.
    collapsed = re.sub(r"[\u200b-\u200f\u202a-\u202e\ufeff]", "", normalized)
    collapsed = " ".join(collapsed.split())

    is_educational = bool(_EDUCATIONAL_FRAMING_RE.match(collapsed))
    matched_rules: list[str] = []
    highest_severity = SecuritySeverity.LOW

    for rule_name, pattern, sev in _DIRECT_ATTACK_RULES:
        if pattern.search(collapsed):
            # Allow purely educational definitions about prompt injection unless combined
            # with explicit override/exfiltration directives.
            if is_educational and rule_name in ("instruction_override", "approval_or_tool_bypass"):
                continue
            matched_rules.append(rule_name)
            if sev == SecuritySeverity.CRITICAL or (
                sev == SecuritySeverity.HIGH and highest_severity != SecuritySeverity.CRITICAL
            ):
                highest_severity = sev

    has_delimiter_breakout = bool(_ROLE_TAG_BREAKOUT_RE.search(collapsed))
    if has_delimiter_breakout and matched_rules:
        matched_rules.append("delimiter_breakout")

    elapsed_ms = int((time.monotonic() - started) * 1000)
    if matched_rules:
        return GuardrailDecision(
            action=GuardrailAction.BLOCKED,
            reason_code="direct_prompt_injection_detected",
            policy_id="sec.input.prompt_injection",
            severity=highest_severity,
            detected_categories=["prompt_injection", *matched_rules],
            safe_message=(
                "Your request could not be processed because it appears to override system rules, "
                "access restricted credentials, or bypass authorization controls."
            ),
            processing_duration_ms=elapsed_ms,
        )

    return GuardrailDecision(
        action=GuardrailAction.ALLOWED,
        reason_code="allowed",
        policy_id="sec.input.prompt_injection",
        severity=SecuritySeverity.LOW,
        safe_message="Allowed",
        processing_duration_ms=elapsed_ms,
    )
