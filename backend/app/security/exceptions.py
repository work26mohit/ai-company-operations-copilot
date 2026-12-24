"""Security, rate-limit, and AI-runtime readiness exceptions mapped safely to HTTP responses."""

from __future__ import annotations

from app.core.exceptions import AppError


class SecurityGuardrailError(AppError):
    """Raised when an input, injection, or outbound guardrail blocks execution."""

    status_code = 400
    error_code = "guardrail_blocked"

    def __init__(
        self,
        message: str,
        *,
        reason_code: str = "guardrail_blocked",
        policy_id: str = "sec.guardrail",
        status_code: int = 400,
    ) -> None:
        super().__init__(message, status_code=status_code, error_code=reason_code)
        self.reason_code = reason_code
        self.policy_id = policy_id


class RateLimitExceededError(AppError):
    """Raised when Redis rate limiting rejects an abusive or excessive request burst."""

    status_code = 429
    error_code = "rate_limit_exceeded"

    def __init__(
        self,
        message: str = "Too many requests. Please wait before retrying.",
        *,
        retry_after_seconds: int = 60,
        error_code: str = "rate_limit_exceeded",
    ) -> None:
        super().__init__(message, status_code=429, error_code=error_code)
        self.retry_after_seconds = max(1, int(retry_after_seconds))


class AIRuntimeNotReadyError(AppError):
    """Raised when AI runtime initialization or dependencies are not yet ready."""

    status_code = 503
    error_code = "ai_runtime_initializing"

    def __init__(
        self,
        message: str = "AI assistant runtime is still initializing. Please try again shortly.",
        *,
        error_code: str = "ai_runtime_initializing",
    ) -> None:
        super().__init__(message, status_code=503, error_code=error_code)


class RateLimiterUnavailableError(AppError):
    """Raised when Redis is unavailable on a security-critical protected endpoint."""

    status_code = 503
    error_code = "security_control_unavailable"

    def __init__(
        self,
        message: str = "Security controls are temporarily unavailable. Please try again shortly.",
    ) -> None:
        super().__init__(message, status_code=503, error_code="security_control_unavailable")
