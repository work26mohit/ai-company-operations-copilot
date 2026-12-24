"""External web search provider abstractions and implementations."""

from app.integrations.search.base import ExternalSearchProvider
from app.integrations.search.exceptions import (
    SearchAuthenticationError,
    SearchConfigurationError,
    SearchMalformedResponseError,
    SearchProviderError,
    SearchQuotaError,
    SearchRateLimitError,
    SearchTimeoutError,
    SearchUnavailableError,
    SensitiveQueryError,
)
from app.integrations.search.schemas import (
    RawSearchResult,
    SearchProviderResponse,
    SearchQueryRequest,
)
from app.integrations.search.tavily import TavilySearchProvider

__all__ = [
    "ExternalSearchProvider",
    "RawSearchResult",
    "SearchAuthenticationError",
    "SearchConfigurationError",
    "SearchMalformedResponseError",
    "SearchProviderError",
    "SearchProviderResponse",
    "SearchQueryRequest",
    "SearchQuotaError",
    "SearchRateLimitError",
    "SearchTimeoutError",
    "SearchUnavailableError",
    "SensitiveQueryError",
    "TavilySearchProvider",
]
