"""Domain and HTTP-safe application exceptions."""


class AppError(Exception):
    """Base application error carrying a safe client-facing message."""

    status_code: int = 500
    error_code: str = "internal_error"

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        error_code: str | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        if status_code is not None:
            self.status_code = status_code
        if error_code is not None:
            self.error_code = error_code


class AuthenticationError(AppError):
    """Raised when credentials, tokens, or CSRF checks fail."""

    status_code = 401
    error_code = "authentication_failed"


class AuthorizationError(AppError):
    """Raised when an authenticated user lacks required role or ownership."""

    status_code = 403
    error_code = "forbidden"


class ConflictError(AppError):
    """Raised on uniqueness conflicts such as duplicate email registration."""

    status_code = 409
    error_code = "conflict"


class NotFoundError(AppError):
    """Raised when a requested entity does not exist."""

    status_code = 404
    error_code = "not_found"


class ValidationAppError(AppError):
    """Raised when file or domain validation fails."""

    status_code = 400
    error_code = "validation_error"


class PayloadTooLargeError(AppError):
    """Raised when an uploaded payload exceeds configured size limits."""

    status_code = 413
    error_code = "payload_too_large"


class ExternalServiceError(AppError):
    """Raised when an upstream API (e.g. embedding provider) is unavailable."""

    status_code = 502
    error_code = "external_service_error"


class ExternalServiceRateLimitError(ExternalServiceError):
    """Raised when an upstream provider enforces rate limits (HTTP 429)."""

    status_code = 429
    error_code = "external_rate_limited"

    def __init__(
        self,
        message: str,
        *,
        retry_after_seconds: float | None = None,
    ) -> None:
        super().__init__(message)
        self.retry_after_seconds = retry_after_seconds


class ExternalServicePermanentError(ExternalServiceError):
    """Raised on non-retryable upstream configuration, auth, or request errors."""

    status_code = 502
    error_code = "external_service_configuration_error"
