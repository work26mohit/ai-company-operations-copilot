"""Controlled read-only web search tool restricted to the Phase 7 Research Agent."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from app.core.config import Settings
from app.integrations.search.base import ExternalSearchProvider
from app.integrations.search.exceptions import SensitiveQueryError
from app.integrations.search.schemas import SearchProviderResponse, SearchQueryRequest
from app.models.user import UserRole
from app.security.outbound_guardrails import inspect_outbound_search_query
from app.security.schemas import GuardrailAction
from app.tools.registry import ToolDefinition, ToolRegistry


class SearchWebInput(BaseModel):
    """Strict input schema for read-only web search (server controls depth, count, endpoint)."""

    model_config = ConfigDict(extra="forbid")

    query: str = Field(
        ...,
        min_length=2,
        max_length=260,
        description="Targeted public web search query without secrets or private customer data.",
    )


class SearchWebOutput(BaseModel):
    """Safe structured output summarizing a bounded external web search."""

    provider: str
    query: str
    search_depth: str
    results_count: int
    attempts_used: int
    retried_count: int
    duration_ms: int
    estimated_credits: float


class ResearchSearchToolAdapter:
    """Server-controlled adapter tying search_web execution to TavilySearchProvider limits."""

    def __init__(
        self,
        *,
        provider: ExternalSearchProvider,
        settings: Settings,
    ) -> None:
        self._provider = provider
        self._settings = settings

    async def execute_search(
        self,
        *,
        query: str,
        max_attempts_allowed: int,
        deadline_monotonic: float | None = None,
        run_id: str | None = None,
    ) -> SearchProviderResponse:
        """Validate query safety & bounds, then invoke configured ExternalSearchProvider."""
        decision = inspect_outbound_search_query(query)
        if decision.action == GuardrailAction.BLOCKED or not decision.sanitized_text:
            raise SensitiveQueryError(
                f"Outbound search query blocked for safety ({decision.reason_code})."
            )
        cleaned_query = decision.sanitized_text[:260]
        req = SearchQueryRequest(
            query=cleaned_query,
            max_results=self._settings.research_max_results_per_search,
            search_depth=self._settings.research_search_depth,
        )
        return await self._provider.search(
            req,
            max_attempts_allowed=max_attempts_allowed,
            deadline_monotonic=deadline_monotonic,
            run_id=run_id,
        )


def register_research_tools(
    registry: ToolRegistry,
    adapter: ResearchSearchToolAdapter | None,
    settings: Settings | None = None,
) -> None:
    """Register the read-only `search_web` tool restricted strictly to category='research'."""
    if registry.get("search_web") is not None:
        return

    all_roles = frozenset({UserRole.EMPLOYEE, UserRole.ADMIN})
    timeout_s = float(settings.research_search_timeout_seconds + 2) if settings else 10.0

    async def _run_search_web(args: BaseModel) -> SearchWebOutput:
        parsed = SearchWebInput.model_validate(args)
        if adapter is None:
            raise RuntimeError("Research search adapter is not configured.")
        resp = await adapter.execute_search(query=parsed.query, max_attempts_allowed=1)
        return SearchWebOutput(
            provider=resp.provider,
            query=resp.query,
            search_depth=resp.search_depth,
            results_count=len(resp.results),
            attempts_used=resp.attempts_used,
            retried_count=resp.retried_count,
            duration_ms=resp.duration_ms,
            estimated_credits=resp.estimated_credits,
        )

    registry.register(
        ToolDefinition(
            name="search_web",
            description=(
                "Execute a read-only external web search using server-configured Tavily settings."
            ),
            input_schema=SearchWebInput,
            output_schema=SearchWebOutput,
            required_permission="research:search_web",
            allowed_roles=all_roles,
            handler=_run_search_web,
            timeout_seconds=timeout_s,
            read_only=True,
            action_classification="read_only",
            tool_category="research",
            allowed_workflows=frozenset({"research"}),
            data_sensitivity="public",
            requires_context=False,
            max_result_chars=6000,
        )
    )
