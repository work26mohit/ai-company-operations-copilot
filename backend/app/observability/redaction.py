"""Privacy-safe metadata and attribute redaction for observability spans and exports."""

from __future__ import annotations

import re
from typing import Any

from app.core.logging import sanitize_log_text

_SENSITIVE_ATTR_PATTERN = re.compile(
    r"(password|secret|authorization|cookie|jwt|api_key|"
    r"access_token|refresh_token|csrf_token|bearer)",
    re.IGNORECASE,
)

# Keys carrying raw prompts, document chunks, PII-heavy outputs, or tool payloads.
_TEXT_PAYLOAD_KEYS = frozenset(
    {
        "prompt",
        "prompts",
        "messages",
        "user_input",
        "query_text",
        "raw_query",
        "chunk_content",
        "document_text",
        "document_content",
        "final_response",
        "answer_text",
        "output_json",
        "tool_arguments",
        "raw_arguments",
        "customer_email",
        "customer_name",
        "email",
        "phone",
    }
)

_NUMERIC_ALLOWLIST_KEYS = frozenset(
    {
        "input_tokens",
        "output_tokens",
        "total_tokens",
        "token_count",
        "prompt_tokens",
        "completion_tokens",
    }
)


def _truncate(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    if max_chars <= 3:
        return text[:max_chars]
    return f"{text[: max_chars - 3]}..."


def sanitize_telemetry_value(
    key: str,
    value: Any,
    *,
    include_text_payloads: bool = False,
    max_payload_chars: int = 1024,
    _depth: int = 0,
) -> Any:
    """Redact secrets, drop raw prompt/document payloads by default, and bound payload size."""
    normalized_key = key.strip().lower()

    if (
        normalized_key in _NUMERIC_ALLOWLIST_KEYS
        and isinstance(value, (int, float))
        and not isinstance(value, bool)
    ):
        return value

    if _SENSITIVE_ATTR_PATTERN.search(normalized_key):
        return "[REDACTED]"

    if not include_text_payloads and normalized_key in _TEXT_PAYLOAD_KEYS:
        if isinstance(value, str):
            return f"[REDACTED_TEXT len={len(value)}]"
        if isinstance(value, (list, dict)):
            return f"[REDACTED_PAYLOAD items={len(value)}]"
        return "[REDACTED_TEXT]"

    if _depth >= 4:
        return "[TRUNCATED_DEPTH]"

    if isinstance(value, str):
        cleaned = sanitize_log_text(value)
        return _truncate(cleaned, max_payload_chars)

    if isinstance(value, dict):
        result: dict[str, Any] = {}
        for idx, (k, v) in enumerate(value.items()):
            if idx >= 40:
                result["_truncated_keys"] = len(value) - 40
                break
            k_str = str(k)
            result[k_str] = sanitize_telemetry_value(
                k_str,
                v,
                include_text_payloads=include_text_payloads,
                max_payload_chars=max_payload_chars,
                _depth=_depth + 1,
            )
        return result

    if isinstance(value, (list, tuple)):
        limited = list(value[:20])
        items = [
            sanitize_telemetry_value(
                normalized_key,
                item,
                include_text_payloads=include_text_payloads,
                max_payload_chars=max_payload_chars,
                _depth=_depth + 1,
            )
            for item in limited
        ]
        if len(value) > 20:
            items.append(f"[+{len(value) - 20} more]")
        return items

    if isinstance(value, (int, float, bool)) or value is None:
        return value

    return _truncate(sanitize_log_text(str(value)), max_payload_chars)


def sanitize_telemetry_attributes(
    attributes: dict[str, Any],
    *,
    include_text_payloads: bool = False,
    max_payload_chars: int = 1024,
) -> dict[str, Any]:
    """Sanitize a dictionary of telemetry attributes with bounded depth and payload sizes."""
    cleaned = sanitize_telemetry_value(
        "attributes",
        attributes,
        include_text_payloads=include_text_payloads,
        max_payload_chars=max_payload_chars,
        _depth=0,
    )
    return cleaned if isinstance(cleaned, dict) else {}
