"""Async Tavily Search API client implementing bounded cost, timeout, and error controls."""

from __future__ import annotations

import asyncio
import logging
import time
import weakref
from datetime import UTC, datetime
from typing import Any

import httpx
from pydantic import ValidationError

from app.core.config import Settings
from app.integrations.search.exceptions import (
    SearchAuthenticationError,
    SearchConfigurationError,
    SearchMalformedResponseError,
    SearchProviderError,
    SearchQuotaError,
    SearchRateLimitError,
    SearchTimeoutError,
    SearchUnavailableError,
)
from app.integrations.search.schemas import (
    RawSearchResult,
    SearchProviderResponse,
    SearchQueryRequest,
)

logger = logging.getLogger(__name__)

TAVILY_SEARCH_ENDPOINT = "https://api.tavily.com/search"

_GLOBAL_SEARCH_SEMAPHORES: weakref.WeakKeyDictionary[
    asyncio.AbstractEventLoop, dict[int, asyncio.Semaphore]
] = weakref.WeakKeyDictionary()


def _get_global_search_semaphore(limit: int) -> asyncio.Semaphore:
    """Return a per-event-loop semaphore capping global outbound Tavily concurrency."""
    loop = asyncio.get_running_loop()
    per_limit = _GLOBAL_SEARCH_SEMAPHORES.setdefault(loop, {})
    sem = per_limit.get(limit)
    if sem is None:
        sem = asyncio.Semaphore(max(1, limit))
        per_limit[limit] = sem
    return sem


def _parse_retry_after(header_value: str | None) -> float | None:
    if not header_value:
        return None
    try:
        parsed = float(header_value.strip())
    except ValueError:
        return None
    if parsed <= 0:
        return None
    return min(parsed, 10.0)


def _is_usable_api_key(settings: Settings) -> bool:
    if not settings.research_enabled or settings.tavily_api_key is None:
        return False
    val = settings.tavily_api_key.get_secret_value().strip()
    if not val or val.startswith("YOUR_") or val.startswith("CHANGE_ME"):
        return False
    return True


class TavilySearchProvider:
    """Official Tavily Search API client enforcing basic depth, budgets, and timeouts."""

    provider_name = "tavily"

    def __init__(
        self,
        settings: Settings,
        *,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._settings = settings
        self._http_client = http_client
        self._owns_client = http_client is None

    def is_configured(self) -> bool:
        """Return True when research is enabled and a non-placeholder Tavily key exists."""
        return _is_usable_api_key(self._settings)

    def _get_api_key(self) -> str:
        if not self._settings.research_enabled:
            raise SearchConfigurationError("External Research Agent is disabled by configuration.")
        if not self.is_configured() or self._settings.tavily_api_key is None:
            raise SearchConfigurationError(
                "Tavily web search is not configured (TAVILY_API_KEY missing)."
            )
        return self._settings.tavily_api_key.get_secret_value().strip()

    async def _ensure_client(self) -> httpx.AsyncClient:
        if self._http_client is None:
            timeout = httpx.Timeout(
                connect=min(4.0, float(self._settings.research_search_timeout_seconds)),
                read=float(self._settings.research_search_timeout_seconds),
                write=5.0,
                pool=5.0,
            )
            self._http_client = httpx.AsyncClient(
                timeout=timeout,
                follow_redirects=False,
                limits=httpx.Limits(max_connections=16, max_keepalive_connections=8),
            )
            self._owns_client = True
        return self._http_client

    async def aclose(self) -> None:
        """Close owned httpx.AsyncClient cleanly."""
        if self._owns_client and self._http_client is not None:
            await self._http_client.aclose()
            self._http_client = None

    async def search(
        self,
        request: SearchQueryRequest,
        *,
        max_attempts_allowed: int = 2,
        deadline_monotonic: float | None = None,
        run_id: str | None = None,
    ) -> SearchProviderResponse:
        """Execute a bounded basic Tavily search consuming explicit attempt budget."""
        api_key = self._get_api_key()
        if max_attempts_allowed <= 0:
            raise SearchProviderError(
                "Search attempt budget exhausted.",
                error_category="search_budget_exhausted",
                attempts_used=0,
                retried_count=0,
            )

        max_attempts = min(
            max_attempts_allowed, 1 + max(0, self._settings.research_max_search_retries)
        )
        bounded_max_results = min(
            request.max_results, self._settings.research_max_results_per_search
        )
        payload: dict[str, Any] = {
            "query": request.query,
            "search_depth": self._settings.research_search_depth,
            "max_results": bounded_max_results,
            "include_answer": False,
            "include_raw_content": False,
        }
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

        client = await self._ensure_client()
        global_sem = _get_global_search_semaphore(
            self._settings.research_global_max_concurrent_searches
        )
        started = time.monotonic()
        attempts_used = 0
        last_exc: Exception | None = None

        for attempt in range(max_attempts):
            if deadline_monotonic is not None:
                remaining = deadline_monotonic - time.monotonic()
                if remaining <= 0.75:
                    raise SearchTimeoutError(
                        "Insufficient workflow budget remaining for external web search.",
                        error_category="search_timeout",
                        attempts_used=attempts_used,
                        retried_count=max(0, attempts_used - 1),
                    )
                attempt_timeout = min(
                    float(self._settings.research_search_timeout_seconds), remaining
                )
            else:
                attempt_timeout = float(self._settings.research_search_timeout_seconds)

            attempts_used += 1
            retry_sleep = min(1.0 * (attempt + 1), 2.5)
            try:
                async with global_sem:
                    resp = await client.post(
                        TAVILY_SEARCH_ENDPOINT,
                        json=payload,
                        headers=headers,
                        timeout=attempt_timeout,
                    )
            except (httpx.TimeoutException, TimeoutError) as exc:
                last_exc = SearchTimeoutError(
                    "External search request timed out.",
                    error_category="search_timeout",
                    attempts_used=attempts_used,
                    retried_count=max(0, attempts_used - 1),
                )
                logger.warning(
                    "Tavily search timed out",
                    extra={
                        "run_id": run_id,
                        "attempt": attempts_used,
                        "timeout_s": round(attempt_timeout, 2),
                    },
                )
                if attempt + 1 < max_attempts and _can_sleep(deadline_monotonic, retry_sleep):
                    await asyncio.sleep(retry_sleep)
                    continue
                raise last_exc from exc
            except httpx.RequestError as exc:
                last_exc = SearchUnavailableError(
                    "External search provider network failure.",
                    error_category="search_provider_unavailable",
                    attempts_used=attempts_used,
                    retried_count=max(0, attempts_used - 1),
                )
                logger.warning(
                    "Tavily search transport error",
                    extra={
                        "run_id": run_id,
                        "attempt": attempts_used,
                        "error_type": type(exc).__name__,
                    },
                )
                if attempt + 1 < max_attempts and _can_sleep(deadline_monotonic, retry_sleep):
                    await asyncio.sleep(retry_sleep)
                    continue
                raise last_exc from exc

            status_code = resp.status_code
            if status_code in (401, 403):
                logger.error(
                    "Tavily authentication failed",
                    extra={"run_id": run_id, "http_status": status_code},
                )
                raise SearchAuthenticationError(
                    "External search authentication failed.",
                    error_category="search_authentication_failed",
                    attempts_used=attempts_used,
                    retried_count=max(0, attempts_used - 1),
                    status_code_upstream=status_code,
                )
            if status_code in (402, 432, 433):
                logger.error(
                    "Tavily quota or credit limit reached",
                    extra={"run_id": run_id, "http_status": status_code},
                )
                raise SearchQuotaError(
                    "External search quota or credit limit has been reached.",
                    error_category="search_quota_exhausted",
                    attempts_used=attempts_used,
                    retried_count=max(0, attempts_used - 1),
                    status_code_upstream=status_code,
                )
            if status_code == 429:
                retry_after = _parse_retry_after(resp.headers.get("Retry-After")) or retry_sleep
                logger.warning(
                    "Tavily rate limit hit",
                    extra={"run_id": run_id, "attempt": attempts_used, "http_status": 429},
                )
                last_exc = SearchRateLimitError(
                    "External search rate limit reached.",
                    retry_after_seconds=retry_after,
                    attempts_used=attempts_used,
                    retried_count=max(0, attempts_used - 1),
                )
                if attempt + 1 < max_attempts and _can_sleep(deadline_monotonic, retry_after):
                    await asyncio.sleep(retry_after)
                    continue
                raise last_exc
            if status_code >= 500:
                logger.warning(
                    "Tavily server error",
                    extra={"run_id": run_id, "attempt": attempts_used, "http_status": status_code},
                )
                last_exc = SearchUnavailableError(
                    "External search provider is temporarily unavailable.",
                    error_category="search_provider_unavailable",
                    attempts_used=attempts_used,
                    retried_count=max(0, attempts_used - 1),
                    status_code_upstream=status_code,
                )
                if attempt + 1 < max_attempts and _can_sleep(deadline_monotonic, retry_sleep):
                    await asyncio.sleep(retry_sleep)
                    continue
                raise last_exc
            if status_code >= 400:
                logger.warning(
                    "Tavily rejected search request",
                    extra={"run_id": run_id, "attempt": attempts_used, "http_status": status_code},
                )
                raise SearchProviderError(
                    "External search request was rejected by provider.",
                    error_category="search_bad_request",
                    attempts_used=attempts_used,
                    retried_count=max(0, attempts_used - 1),
                    status_code_upstream=status_code,
                )

            try:
                body = resp.json()
            except ValueError as exc:
                raise SearchMalformedResponseError(
                    "External search provider returned malformed JSON.",
                    error_category="search_malformed_response",
                    attempts_used=attempts_used,
                    retried_count=max(0, attempts_used - 1),
                    status_code_upstream=status_code,
                ) from exc

            if not isinstance(body, dict) or not isinstance(body.get("results"), list):
                raise SearchMalformedResponseError(
                    "External search provider returned an unexpected response structure.",
                    error_category="search_malformed_response",
                    attempts_used=attempts_used,
                    retried_count=max(0, attempts_used - 1),
                    status_code_upstream=status_code,
                )

            parsed_results: list[RawSearchResult] = []
            for raw_item in body["results"]:
                if not isinstance(raw_item, dict):
                    continue
                try:
                    parsed_results.append(RawSearchResult.model_validate(raw_item))
                except ValidationError:
                    continue

            provider_credits: float | None = None
            usage_block = body.get("usage")
            if isinstance(usage_block, dict) and isinstance(
                usage_block.get("credits"), int | float
            ):
                provider_credits = float(usage_block["credits"])

            duration_ms = int((time.monotonic() - started) * 1000)
            return SearchProviderResponse(
                provider=self.provider_name,
                query=request.query,
                search_depth=self._settings.research_search_depth,
                results=parsed_results,
                attempts_used=attempts_used,
                retried_count=max(0, attempts_used - 1),
                duration_ms=duration_ms,
                retrieved_at=datetime.now(UTC),
                estimated_credits=float(attempts_used),
                provider_usage_credits=provider_credits,
            )

        if last_exc is not None:
            raise last_exc
        raise SearchUnavailableError(
            "External search provider failed after retry exhaustion.",
            attempts_used=attempts_used,
            retried_count=max(0, attempts_used - 1),
        )


def _can_sleep(deadline_monotonic: float | None, delay_s: float) -> bool:
    if deadline_monotonic is None:
        return True
    return (deadline_monotonic - time.monotonic()) > (delay_s + 1.5)
