"""Lightweight deterministic PII, credential, financial, and business ID detection/redaction."""

from __future__ import annotations

import re

from app.security.schemas import DataBoundary, SensitiveFinding

# Category: auth_secret
_API_KEY_PREFIX_RE = re.compile(
    r"\b(?:tvly-[A-Za-z0-9_-]{8,}|AIza[0-9A-Za-z_-]{16,}|gsk_[A-Za-z0-9]{12,}|"
    r"sk-(?:proj-|live-|test-)?[A-Za-z0-9_-]{16,}|pk_(?:live|test)_[A-Za-z0-9]{12,}|"
    r"ghp_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16})\b"
)
_BEARER_RE = re.compile(r"\bBearer\s+[A-Za-z0-9._~+/-]{12,}=*", re.IGNORECASE)
_JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b")
_PRIVATE_KEY_RE = re.compile(
    r"-----BEGIN\s+(?:[A-Z0-9]+\s+)?PRIVATE\s+KEY-----",
    re.IGNORECASE,
)
_DB_URI_CRED_RE = re.compile(
    r"\b(?:postgres(?:ql)?(?:\+\w+)?|mysql(?:\+\w+)?|mongodb(?:\+srv)?|redis|rediss)://"
    r"[^/\s:@]{1,64}:[^@\s]{1,128}@[^\s/]+",
    re.IGNORECASE,
)
_PASSWORD_ASSIGN_RE = re.compile(
    r"(?i)\b(?:password|passwd|pwd|secret_key|jwt_secret|api_key|access_token|refresh_token|"
    r"client_secret|authorization)\b\s*[:=]\s*(['\"]?)([^\s'\";,}{]{6,120})\1"
)

# Category: pii
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
# Indian (+91 / 0-prefixed / 10-digit mobile starting 6-9) & international E.164 phone numbers.
_PHONE_RE = re.compile(
    r"(?:(?<!\w)\+91[\s.-]?[6-9]\d{4}[\s.-]?\d{5}\b|"
    r"(?<!\w)0?[6-9]\d{9}\b|"
    r"(?<!\w)\+[1-9]\d{1,2}[\s.-]?\(?\d{2,4}\)?[\s.-]?\d{3,4}[\s.-]?\d{3,4}\b)"
)

# Category: financial_id (Luhn verified before reporting)
_CARD_CANDIDATE_RE = re.compile(r"(?<!\d)(?:\d[ -]?){13,19}(?!\d)")

# Category: business_identifier
_BUSINESS_REF_RE = re.compile(
    r"\b(?:[A-Z0-9]{1,8}-)?(?:CUST|ORD|INV|PAY|TKT|REF)-\d{3,10}[A-Z]?\b",
    re.IGNORECASE,
)


def _passes_luhn(digits: str) -> bool:
    if not (13 <= len(digits) <= 19) or len(set(digits)) == 1:
        return False
    total = 0
    reverse_digits = digits[::-1]
    for idx, ch in enumerate(reverse_digits):
        n = int(ch)
        if idx % 2 == 1:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return total % 10 == 0


def detect_sensitive_data(
    text: str,
    *,
    extra_patterns: tuple[str, ...] = (),
) -> list[SensitiveFinding]:
    """Detect structured secrets, PII, Luhn-valid cards, and internal business identifiers."""
    if not text:
        return []

    findings: list[SensitiveFinding] = []
    if _API_KEY_PREFIX_RE.search(text):
        findings.append(SensitiveFinding(category="auth_secret", pattern_name="api_key"))
    if _BEARER_RE.search(text):
        findings.append(SensitiveFinding(category="auth_secret", pattern_name="bearer_token"))
    if _JWT_RE.search(text):
        findings.append(SensitiveFinding(category="auth_secret", pattern_name="jwt_token"))
    if _PRIVATE_KEY_RE.search(text):
        findings.append(SensitiveFinding(category="auth_secret", pattern_name="private_key"))
    if _DB_URI_CRED_RE.search(text):
        findings.append(SensitiveFinding(category="auth_secret", pattern_name="database_uri"))
    if _PASSWORD_ASSIGN_RE.search(text):
        findings.append(SensitiveFinding(category="auth_secret", pattern_name="credential_assign"))

    if _EMAIL_RE.search(text):
        findings.append(SensitiveFinding(category="pii", pattern_name="email"))
    if _PHONE_RE.search(text):
        findings.append(SensitiveFinding(category="pii", pattern_name="phone"))

    for match in _CARD_CANDIDATE_RE.finditer(text):
        digits = re.sub(r"\D", "", match.group(0))
        if _passes_luhn(digits):
            findings.append(SensitiveFinding(category="financial_id", pattern_name="payment_card"))
            break

    if _BUSINESS_REF_RE.search(text):
        findings.append(
            SensitiveFinding(category="business_identifier", pattern_name="business_reference")
        )

    for raw_pat in extra_patterns:
        pat = raw_pat.strip()
        if pat and re.search(pat, text, re.IGNORECASE):
            findings.append(
                SensitiveFinding(category="pii", pattern_name="configured_sensitive_pattern")
            )
            break

    return findings


def _redact_cards(text: str) -> tuple[str, int]:
    count = 0

    def _sub(match: re.Match[str]) -> str:
        nonlocal count
        digits = re.sub(r"\D", "", match.group(0))
        if _passes_luhn(digits):
            count += 1
            return "[REDACTED-CARD]"
        return match.group(0)

    return _CARD_CANDIDATE_RE.sub(_sub, text), count


def redact_for_boundary(
    text: str,
    *,
    boundary: DataBoundary,
    redact_pii: bool = True,
    allow_business_identifiers: bool = True,
) -> tuple[str, int, list[str]]:
    """Apply trust-boundary-specific masking without corrupting citations or safe business refs."""
    if not text:
        return text, 0, []

    redactions = 0
    categories: list[str] = []
    out = text

    def _apply(pattern: re.Pattern[str], repl: str, cat: str) -> None:
        nonlocal out, redactions
        out, n = pattern.subn(repl, out)
        if n:
            redactions += n
            if cat not in categories:
                categories.append(cat)

    # Secrets and raw credentials are ALWAYS redacted across every external/log/output boundary.
    _apply(_PRIVATE_KEY_RE, "[REDACTED-PRIVATE-KEY]", "auth_secret")
    _apply(_DB_URI_CRED_RE, "[REDACTED-DATABASE-URI]", "auth_secret")
    _apply(_BEARER_RE, "Bearer [REDACTED]", "auth_secret")
    _apply(_JWT_RE, "[REDACTED-JWT]", "auth_secret")
    _apply(_API_KEY_PREFIX_RE, "[REDACTED-API-KEY]", "auth_secret")
    _apply(
        _PASSWORD_ASSIGN_RE,
        lambda m: f"{m.group(0).split('=', 1)[0].split(':', 1)[0]}=[REDACTED]",  # type: ignore[arg-type]
        "auth_secret",
    )

    out, card_n = _redact_cards(out)
    if card_n:
        redactions += card_n
        categories.append("financial_id")

    should_mask_pii = redact_pii and boundary in (
        DataBoundary.EXTERNAL_LLM,
        DataBoundary.EXTERNAL_SEARCH,
        DataBoundary.APPLICATION_LOG,
        DataBoundary.USER_OUTPUT,
    )
    if should_mask_pii:
        if boundary != DataBoundary.INTERNAL_WORKFLOW:
            _apply(_EMAIL_RE, "[REDACTED-EMAIL]", "pii")
            _apply(_PHONE_RE, "[REDACTED-PHONE]", "pii")

    if not allow_business_identifiers or boundary == DataBoundary.EXTERNAL_SEARCH:
        _apply(_BUSINESS_REF_RE, "[REDACTED-BUSINESS-REF]", "business_identifier")

    return out, redactions, categories
