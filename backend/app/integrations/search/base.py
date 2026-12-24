"""Abstract async search provider protocol for external web search integrations."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from app.integrations.search.schemas import SearchProviderResponse, SearchQueryRequest


@runtime_checkable
class ExternalSearchProvider(Protocol):
    """Protocol implemented by external search integrations such as Tavily."""

    @property
    def provider_name(self) -> str:
        """Return canonical provider identifier (e.g. 'tavily')."""

    def is_configured(self) -> bool:
        """Return whether provider is enabled and has credentials configured."""

    async def search(
        self,
        request: SearchQueryRequest,
        *,
        max_attempts_allowed: int = 2,
        deadline_monotonic: float | None = None,
        run_id: str | None = None,
    ) -> SearchProviderResponse:
        """Execute a bounded search query and return normalized results and telemetry."""

    async def aclose(self) -> None:
        """Release underlying HTTP client resources cleanly."""
