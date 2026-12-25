"""Structured JSON logging with correlation ID propagation and secret redaction."""

import json
import logging
import re
import sys
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

correlation_id_ctx: ContextVar[str | None] = ContextVar("correlation_id", default=None)
celery_task_id_ctx: ContextVar[str | None] = ContextVar("celery_task_id", default=None)
trace_id_ctx: ContextVar[str | None] = ContextVar("obs_trace_id", default=None)
span_id_ctx: ContextVar[str | None] = ContextVar("obs_span_id", default=None)
parent_span_id_ctx: ContextVar[str | None] = ContextVar("obs_parent_span_id", default=None)
agent_run_id_ctx: ContextVar[str | None] = ContextVar("obs_agent_run_id", default=None)

_SENSITIVE_KEY_PATTERN = re.compile(
    r"(password|secret|token|authorization|cookie|jwt|api_key)",
    re.IGNORECASE,
)
_NUMERIC_TOKEN_COUNT_KEYS = frozenset(
    {
        "input_tokens",
        "output_tokens",
        "total_tokens",
        "token_count",
        "prompt_tokens",
        "completion_tokens",
        "cached_tokens",
        "reasoning_tokens",
        "knowledge_max_answer_tokens",
        "research_max_report_tokens",
        "llm_max_output_tokens",
        "max_tokens",
    }
)
_BEARER_PATTERN = re.compile(r"(Bearer\s+)[A-Za-z0-9\-_\.]+", re.IGNORECASE)
_API_KEY_TOKEN_PATTERN = re.compile(
    r"(?:AIza[0-9A-Za-z\-_]{20,}|tvly-[0-9A-Za-z\-_]{16,}|gsk_[0-9A-Za-z\-_]{16,}|sk-[0-9A-Za-z\-_]{16,})"
)
_URL_PASSWORD_PATTERN = re.compile(
    r"((?:postgres(?:ql)?(?:\+psycopg)?|rediss?)://[^:/\s]*:)[^@\s]+(@)"
)


def sanitize_log_text(text: str) -> str:
    """Scrub bearer tokens, URL credentials, and API key patterns from text."""
    redacted = _BEARER_PATTERN.sub(r"\1[REDACTED]", text)
    redacted = _URL_PASSWORD_PATTERN.sub(r"\1[REDACTED]\2", redacted)
    return _API_KEY_TOKEN_PATTERN.sub("[REDACTED_API_KEY]", redacted)


def _redact_value(key: str, value: Any) -> Any:
    """Mask potentially sensitive values before emitting logs without redacting token counts."""
    normalized_key = key.strip().lower()
    if (
        normalized_key in _NUMERIC_TOKEN_COUNT_KEYS
        and isinstance(value, (int, float))
        and not isinstance(value, bool)
    ):
        return value
    if _SENSITIVE_KEY_PATTERN.search(key):
        return "[REDACTED]"
    if isinstance(value, str):
        return sanitize_log_text(value)
    if isinstance(value, dict):
        return {str(k): _redact_value(str(k), v) for k, v in value.items()}
    return value


class JsonLogFormatter(logging.Formatter):
    """Format log records as single-line JSON without leaking secrets."""

    _RESERVED_ATTRS = frozenset(
        {
            "args",
            "asctime",
            "created",
            "exc_info",
            "exc_text",
            "filename",
            "funcName",
            "levelname",
            "levelno",
            "lineno",
            "module",
            "msecs",
            "message",
            "msg",
            "name",
            "pathname",
            "process",
            "processName",
            "relativeCreated",
            "stack_info",
            "thread",
            "threadName",
            "taskName",
        }
    )

    def format(self, record: logging.LogRecord) -> str:
        message = sanitize_log_text(record.getMessage())
        payload: dict[str, Any] = {
            "timestamp": datetime.now(UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": message,
        }
        req_id = correlation_id_ctx.get()
        if req_id:
            payload["request_id"] = req_id
        task_id = celery_task_id_ctx.get()
        if task_id:
            payload["task_id"] = task_id
        trace_id = trace_id_ctx.get()
        if trace_id and "trace_id" not in payload:
            payload["trace_id"] = trace_id
        span_id = span_id_ctx.get()
        if span_id and "span_id" not in payload:
            payload["span_id"] = span_id
        parent_span_id = parent_span_id_ctx.get()
        if parent_span_id and "parent_span_id" not in payload:
            payload["parent_span_id"] = parent_span_id
        run_id = agent_run_id_ctx.get()
        if run_id and "agent_run_id" not in payload:
            payload["agent_run_id"] = run_id

        for key, value in record.__dict__.items():
            if key not in self._RESERVED_ATTRS and not key.startswith("_"):
                payload[key] = _redact_value(key, value)

        if record.exc_info:
            payload["exception"] = sanitize_log_text(self.formatException(record.exc_info))

        return json.dumps(payload, default=str)


def configure_logging(log_level: str = "INFO", *, use_stderr: bool = False) -> None:
    """Configure root and framework loggers with structured JSON output."""
    root_logger = logging.getLogger()
    root_logger.setLevel(log_level.upper())

    stream = sys.stderr if use_stderr else sys.stdout
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonLogFormatter())

    root_logger.handlers.clear()
    root_logger.addHandler(handler)

    for noisy_logger in ("uvicorn.access", "sqlalchemy.engine"):
        logging.getLogger(noisy_logger).setLevel(logging.WARNING)
