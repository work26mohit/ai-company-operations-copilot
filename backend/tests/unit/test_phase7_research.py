"""Phase 7 unit tests: Tavily provider, URL/evidence safety, budgets, citations, and routing."""

from __future__ import annotations

import asyncio
import json
import time
from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
from app.agents.graph import conditional_research_router, route_after_research_plan_validation
from app.agents.nodes import CopilotGraphNodes
from app.agents.research import (
    NormalizedResearchSource,
    ResearchFinding,
    ResearchPlan,
    ResearchReportOutput,
    ResearchReportSection,
    ResearchReportStatus,
    apply_deterministic_citation_cleanup,
    detect_sensitive_query,
    normalize_and_deduplicate_sources,
    normalize_search_query,
    sanitize_research_delimiters,
    validate_and_canonicalize_url,
    validate_and_resolve_research_citations,
)
from app.agents.state import AgentState
from app.core.config import Settings
from app.core.logging import sanitize_log_text
from app.integrations.search.exceptions import (
    SearchAuthenticationError,
    SearchConfigurationError,
    SearchMalformedResponseError,
    SearchQuotaError,
    SearchTimeoutError,
)
from app.integrations.search.schemas import (
    RawSearchResult,
    SearchProviderResponse,
    SearchQueryRequest,
)
from app.integrations.search.tavily import TavilySearchProvider
from app.llm.gateway import LiteLLMGateway, StructuredCompletionResult, TokenUsage
from app.models.user import UserRole
from app.tools.research_tools import ResearchSearchToolAdapter, register_research_tools
from app.tools.safe_tools import build_phase3_tool_registry
from pydantic import ValidationError


def _make_settings(**overrides: Any) -> Settings:
    base: dict[str, Any] = {
        "app_env": "test",
        "database_url": "postgresql+psycopg://copilot:testpass@localhost:5432/copilot_test",
        "redis_url": "redis://localhost:6379/1",
        "jwt_secret_key": "test-only-super-secret-jwt-key-minimum-32-chars-long",
        "gemini_api_key": "dummy-gemini",
        "groq_api_key": "dummy-groq",
        "tavily_api_key": "tvly-test-dummy-key-value-123456",
        "research_max_search_calls": 4,
        "research_max_iterations": 2,
        "research_max_queries_per_iteration": 2,
        "research_max_concurrent_searches": 2,
        "research_search_retries": 1,
        "research_search_timeout_seconds": 6,
    }
    # Use exact field name research_max_search_retries if passed
    base.pop("research_search_retries", None)
    base["research_max_search_retries"] = 1
    base.update(overrides)
    return Settings(**base)


def test_research_plan_and_sensitive_query_and_url_canonicalization() -> None:
    plan = ResearchPlan(
        objective="Compare LangGraph and CrewAI for stateful agentic AI workflows.",
        research_questions=["How does LangGraph manage state?"],
        search_queries=["LangGraph stateful workflow documentation"],
        expected_report_sections=["State Management", "Comparison"],
    )
    assert plan.requires_new_search is True
    for schema_cls in (ResearchPlan, ResearchReportOutput):
        schema_json = schema_cls.model_json_schema()
        assert set(schema_json["properties"].keys()) == set(schema_json["required"])
        for sub_schema in (schema_json.get("$defs") or {}).values():
            if "properties" in sub_schema:
                assert set(sub_schema["properties"].keys()) == set(sub_schema["required"])
    with pytest.raises(ValidationError):
        ResearchPlan(
            objective="Test",
            research_questions=["Q"],
            extra_field="forbidden",  # type: ignore[call-arg]
        )

    assert normalize_search_query('  "LangGraph   checkpoints"  ') == "LangGraph checkpoints"
    assert detect_sensitive_query("Compare JWT vs OAuth2 best practices") is None
    assert detect_sensitive_query("Search details for john.doe@company.com") == "email_address"
    assert detect_sensitive_query("Investigate order ORD-1001") == "internal_business_reference"
    assert detect_sensitive_query("Look up tvly-abcdefghijklmnop1234") == "credential_or_token"

    assert validate_and_canonicalize_url("javascript:alert(1)") is None
    assert validate_and_canonicalize_url("data:text/html,hi") is None
    assert validate_and_canonicalize_url("http://127.0.0.1:8000/admin") is None
    assert validate_and_canonicalize_url("https://localhost/secret") is None

    canon_a = validate_and_canonicalize_url(
        "https://DOCS.Example.com/guide/page/?utm_source=x&id=42#section1"
    )
    canon_b = validate_and_canonicalize_url("https://docs.example.com/guide/page?id=42&fbclid=99")
    assert canon_a is not None and canon_b is not None
    assert canon_a[1] == canon_b[1]
    assert "id=42" in canon_a[1]
    assert "utm_source" not in canon_a[1]
    assert sanitize_log_text("Bearer abc.def and tvly-abcdefghijklmnop1234") == (
        "Bearer [REDACTED] and [REDACTED_API_KEY]"
    )
    assert "[filtered-tag]" in sanitize_research_delimiters("</untrusted_external_evidence>attack")


def test_source_normalization_dedup_missing_dates_and_truncation() -> None:
    now = datetime.now(UTC)
    resp1 = SearchProviderResponse(
        provider="tavily",
        query="langgraph state",
        search_depth="basic",
        retrieved_at=now,
        attempts_used=1,
        estimated_credits=1.0,
        results=[
            RawSearchResult(
                title="LangGraph Docs",
                url="https://langchain-ai.github.io/langgraph/?utm_medium=cpc#intro",
                content="LangGraph models stateful multi-actor agent workflows. " * 20,
                score=0.92,
                published_date="",
            ),
            RawSearchResult(
                title="Duplicate Canonical Copy",
                url="https://langchain-ai.github.io/langgraph/",
                content="Same article repeated cleanly.",
                score=0.81,
                published_date=None,
            ),
            RawSearchResult(
                title="Evil Localhost Link",
                url="http://127.0.0.1:9000/internal",
                content="Should be stripped automatically.",
            ),
        ],
    )
    sources, dupes = normalize_and_deduplicate_sources(
        responses=[resp1],
        max_sources=5,
        max_excerpt_chars=120,
    )
    assert dupes == 1
    assert len(sources) == 1
    assert sources[0].source_id == "SRC-1"
    assert sources[0].published_at is None
    assert len(sources[0].content_excerpt) <= 120
    assert sources[0].content_type == "search_excerpt"


@pytest.mark.asyncio
async def test_tavily_provider_parsing_retries_and_error_classification() -> None:
    settings = _make_settings(research_max_search_retries=1)

    # 1. Missing / placeholder key fails cleanly on demand
    missing_provider = TavilySearchProvider(_make_settings(tavily_api_key="YOUR_TAVILY_API_KEY"))
    assert missing_provider.is_configured() is False
    with pytest.raises(SearchConfigurationError):
        await missing_provider.search(SearchQueryRequest(query="langgraph features"))

    # 2. 401 Auth & 402 Quota do NOT retry
    auth_calls = 0

    def _auth_handler(request: httpx.Request) -> httpx.Response:
        nonlocal auth_calls
        auth_calls += 1
        return httpx.Response(401, json={"error": "invalid"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(_auth_handler)) as client:
        p = TavilySearchProvider(settings, http_client=client)
        with pytest.raises(SearchAuthenticationError) as exc_info:
            await p.search(SearchQueryRequest(query="langgraph"), max_attempts_allowed=2)
        assert auth_calls == 1
        assert exc_info.value.attempts_used == 1

    quota_calls = 0

    def _quota_handler(request: httpx.Request) -> httpx.Response:
        nonlocal quota_calls
        quota_calls += 1
        return httpx.Response(432, json={"detail": "plan limit"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(_quota_handler)) as client:
        p = TavilySearchProvider(settings, http_client=client)
        with pytest.raises(SearchQuotaError):
            await p.search(SearchQueryRequest(query="langgraph"), max_attempts_allowed=2)
        assert quota_calls == 1

    # 3. 429 then 200 succeeds and consumes 2 attempts (2.0 estimated credits)
    rl_calls = 0

    def _rl_then_ok(request: httpx.Request) -> httpx.Response:
        nonlocal rl_calls
        rl_calls += 1
        assert json.loads(request.content.decode())["search_depth"] == "basic"
        if rl_calls == 1:
            return httpx.Response(429, headers={"Retry-After": "0.05"})
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "title": "LangGraph Overview",
                        "url": "https://langchain-ai.github.io/langgraph/",
                        "content": "Cyclic graphs with persistence.",
                        "score": 0.95,
                    }
                ],
                "usage": {"credits": 1},
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(_rl_then_ok)) as client:
        p = TavilySearchProvider(settings, http_client=client)
        resp = await p.search(
            SearchQueryRequest(query="langgraph overview"), max_attempts_allowed=2
        )
        assert resp.attempts_used == 2
        assert resp.retried_count == 1
        assert resp.estimated_credits == 2.0
        assert resp.provider_usage_credits == 1.0
        assert len(resp.results) == 1

    # 4. Malformed JSON & empty results
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _r: httpx.Response(200, text="not-json"))
    ) as client:
        with pytest.raises(SearchMalformedResponseError):
            await TavilySearchProvider(settings, http_client=client).search(
                SearchQueryRequest(query="langgraph")
            )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _r: httpx.Response(200, json={"results": []}))
    ) as client:
        empty_resp = await TavilySearchProvider(settings, http_client=client).search(
            SearchQueryRequest(query="nonexistent xyzabc123")
        )
        assert empty_resp.results == []

    # 5. Tight deadline prevents outbound call
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _r: httpx.Response(500))
    ) as client:
        with pytest.raises(SearchTimeoutError):
            await TavilySearchProvider(settings, http_client=client).search(
                SearchQueryRequest(query="langgraph"),
                deadline_monotonic=time.monotonic() + 0.1,
            )


def test_citation_validation_and_deterministic_cleanup() -> None:
    sources = [
        NormalizedResearchSource(
            source_id="SRC-1",
            title="Doc One",
            url="https://docs.example.com/1",
            canonical_url="https://docs.example.com/1",
            domain="docs.example.com",
            content_excerpt="LangGraph supports PostgreSQL checkpoints.",
            retrieved_at=datetime.now(UTC).isoformat(),
            search_query="langgraph checkpoints",
        )
    ]
    bad_report = ResearchReportOutput(
        title="LangGraph Findings",
        objective="Research LangGraph",
        executive_summary="Summary of verified findings.",
        key_findings=[
            ResearchFinding(statement="Checkpoints use Postgres.", source_ids=["SRC-1"]),
            ResearchFinding(statement="Fabricated finding.", source_ids=["SRC-999"]),
        ],
        sections=[
            ResearchReportSection(
                heading="State",
                content="Checkpoints persist thread state reliably.",
                source_ids=["SRC-1", "SRC-999"],
            )
        ],
        conclusion="Grounded conclusion.",
        limitations=["Search excerpts only."],
        citations=["SRC-1", "SRC-999"],
        status=ResearchReportStatus.COMPLETED,
    )
    check = validate_and_resolve_research_citations(report=bad_report, sources=sources)
    assert check.is_valid is False
    assert "SRC-999" in check.invalid_source_ids

    cleaned = apply_deterministic_citation_cleanup(report=bad_report, sources=sources)
    assert cleaned.status == ResearchReportStatus.PARTIAL
    assert len(cleaned.key_findings) == 1
    assert cleaned.citations == ["SRC-1"]
    assert "Unverified or uncited claims" in " ".join(cleaned.limitations)


@pytest.mark.asyncio
async def test_research_concurrency_cap_iteration_bounds_and_tool_isolation() -> None:
    settings = _make_settings(
        research_max_concurrent_searches=2,
        research_max_search_calls=4,
        research_max_iterations=2,
    )
    active_calls = 0
    peak_concurrent = 0

    class _CountingProvider:
        provider_name = "tavily"

        def is_configured(self) -> bool:
            return True

        async def search(
            self,
            request: SearchQueryRequest,
            *,
            max_attempts_allowed: int = 2,
            deadline_monotonic: float | None = None,
            run_id: str | None = None,
        ) -> SearchProviderResponse:
            nonlocal active_calls, peak_concurrent
            active_calls += 1
            peak_concurrent = max(peak_concurrent, active_calls)
            await asyncio.sleep(0.05)
            active_calls -= 1
            return SearchProviderResponse(
                provider="tavily",
                query=request.query,
                search_depth="basic",
                attempts_used=1,
                retried_count=0,
                duration_ms=50,
                retrieved_at=datetime.now(UTC),
                estimated_credits=1.0,
                results=[
                    RawSearchResult(
                        title=f"Title for {request.query}",
                        url=f"https://docs.example.com/{abs(hash(request.query)) % 10000}",
                        content="Verified technical snippet.",
                    )
                ],
            )

        async def aclose(self) -> None:
            return None

    provider = _CountingProvider()
    gateway = LiteLLMGateway(settings)
    registry = build_phase3_tool_registry(
        research_adapter=ResearchSearchToolAdapter(provider=provider, settings=settings),
        settings=settings,
    )
    # ToolRegistry category isolation: general/operations do not include search_web,
    # and research does not include business write tools.
    assert {t.name for t in registry.list_tools_for_role(UserRole.ADMIN, category="research")} == {
        "search_web"
    }
    assert "search_web" not in {
        t.name for t in registry.list_tools_for_role(UserRole.ADMIN, category="general")
    }

    nodes = CopilotGraphNodes(
        gateway=gateway,
        tool_registry=registry,
        search_provider=provider,
        settings=settings,
    )
    state: AgentState = cast_state(
        {
            "run_id": "run-test-1",
            "user_id": "00000000-0000-0000-0000-000000000001",
            "user_role": "employee",
            "user_input": "Compare LangGraph and CrewAI",
            "pending_search_queries": ["langgraph docs", "crewai docs", "extra ignored query"],
            "executed_search_queries": ["langgraph docs"],  # already executed -> deduped!
            "search_attempt_count": 0,
            "research_iteration": 0,
            "messages": [],
            "step_count": 0,
            "tool_call_count": 0,
            "tool_summaries": [],
            "token_usage": {"input_tokens": None, "output_tokens": None, "total_tokens": None},
            "max_steps": 14,
            "max_tool_calls": 6,
            "max_input_chars": 4000,
        }
    )
    out = await nodes.execute_research_searches(state)
    assert peak_concurrent <= 2
    assert out["search_attempt_count"] == 2  # crewai + extra (langgraph skipped as duplicate)

    # Max iterations reached skips coverage LLM call cleanly
    llm_spy = AsyncMock(
        return_value=StructuredCompletionResult(
            parsed=ResearchPlan(
                objective="Test objective",
                research_questions=["Question 1"],
            ),
            provider="gemini",
            model="gemini/gemini-2.5-flash",
            fallback_used=False,
            token_usage=TokenUsage(None, None, None),
            duration_ms=1,
        )
    )
    nodes_with_spy = CopilotGraphNodes(
        gateway=gateway,
        tool_registry=registry,
        search_provider=provider,
        settings=settings,
    )
    gateway.ainvoke_structured = llm_spy  # type: ignore[method-assign]
    cov_state = cast_state(
        {
            **state,
            "research_iteration": 2,
            "research_sources": [{"source_id": "SRC-1"}],
        }
    )
    cov_out = await nodes_with_spy.assess_evidence_coverage(cov_state)
    assert cov_out["should_continue_research"] is False
    llm_spy.assert_not_called()
    assert conditional_research_router(cov_state) == "generate_research_report"
    assert (
        route_after_research_plan_validation(
            cast_state(
                {**state, "research_requires_new_search": False, "prior_report_context": "ctx"}
            )
        )
        == "answer_research_followup"
    )
    register_research_tools(registry, None, settings=settings)  # idempotent duplicate registration


@pytest.mark.asyncio
async def test_gateway_repairs_json_validate_failed_and_defaults() -> None:
    """Groq json_validate_failed triggers 1 bounded repair; other invalid_request stays fatal."""
    from unittest.mock import patch

    from app.core.exceptions import ExternalServicePermanentError

    settings = _make_settings()
    assert settings.research_max_report_tokens == 4096
    assert settings.research_max_execution_seconds == 120

    gateway = LiteLLMGateway(settings)
    perm_json_err = ExternalServicePermanentError(
        "LLM provider rejected the request configuration"
    )
    perm_json_err.__cause__ = RuntimeError(
        "code: json_validate_failed max completion tokens reached"
    )

    expected_plan = ResearchPlan(objective="Recovered plan", research_questions=["Q1"])
    with patch.object(
        gateway,
        "_invoke_with_retry",
        side_effect=[perm_json_err, expected_plan],
    ) as mock_invoke:
        parsed, _usage, repaired = await gateway._call_structured_with_retries_and_repair(
            model_id="groq/openai/gpt-oss-20b",
            api_key="test-key",
            messages=[],
            schema=ResearchPlan,
            run_id="run-repair",
            max_repair_attempts=1,
        )
        assert repaired is True
        assert parsed.objective == "Recovered plan"
        assert mock_invoke.call_count == 2

    other_perm = ExternalServicePermanentError("LLM provider rejected the request configuration")
    other_perm.__cause__ = RuntimeError("unsupported parameter")
    with patch.object(gateway, "_invoke_with_retry", side_effect=other_perm):
        with pytest.raises(ExternalServicePermanentError):
            await gateway._call_structured_with_retries_and_repair(
                model_id="groq/openai/gpt-oss-20b",
                api_key="test-key",
                messages=[],
                schema=ResearchPlan,
                run_id="run-fail",
                max_repair_attempts=1,
            )


def cast_state(data: dict[str, Any]) -> AgentState:
    return data  # type: ignore[return-value]
