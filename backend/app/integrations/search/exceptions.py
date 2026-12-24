"""Normalized exceptions for external web search providers."""

from __future__ import annotations

from app.core.exceptions import (
    ExternalServiceError,
    ExternalServicePermanentError,
    ExternalServiceRateLimitError,
    ValidationAppError,
)


class SensitiveQueryError(ValidationAppError):
    """Raised when an outbound query appears to contain confidential credentials or PII."""

    error_code = "sensitive_search_query"


class SearchProviderError(ExternalServiceError):
    """Base error raised for external search provider failures with safe diagnostics."""

    def __init__(
        self,
        message: str,
        *,
        error_category: str = "search_provider_unavailable",
        attempts_used: int = 1,
        retried_count: int = 0,
        status_code_upstream: int | None = None,
    ) -> None:
        super().__init__(message)
        self.error_category = error_category
        self.attempts_used = attempts_used
        self.retried_count = retried_count
        self.status_code_upstream = status_code_upstream


class SearchConfigurationError(ExternalServicePermanentError):
    """Raised when Tavily search is disabled or missing credentials."""

    error_code = "search_not_configured"


class SearchAuthenticationError(SearchProviderError):
    """Raised on provider 401/403 authentication errors (non-retryable)."""

    status_code = 502
    error_code = "search_authentication_failed"


class SearchQuotaError(SearchProviderError):
    """Raised when provider credits or plan quota are exhausted (non-retryable)."""

    status_code = 502
    error_code = "search_quota_exhausted"


class SearchRateLimitError(ExternalServiceRateLimitError):
    """Raised on upstream 429 rate-limit responses."""

    def __init__(
        self,
        message: str,
        *,
        retry_after_seconds: float | None = None,
        attempts_used: int = 1,
        retried_count: int = 0,
    ) -> None:
        super().__init__(message, retry_after_seconds=retry_after_seconds)
        self.error_category = "search_rate_limited"
        self.attempts_used = attempts_used
        self.retried_count = retried_count


class SearchTimeoutError(SearchProviderError):
    """Raised when outbound search calls exceed timeout or workflow deadline."""

    error_code = "search_timeout"


class SearchUnavailableError(SearchProviderError):
    """Raised on upstream 5xx or network connectivity errors."""

    error_code = "search_provider_unavailable"


class SearchMalformedResponseError(SearchProviderError):
    """Raised when provider JSON cannot be validated against the expected schema."""

    error_code = "search_malformed_response"
