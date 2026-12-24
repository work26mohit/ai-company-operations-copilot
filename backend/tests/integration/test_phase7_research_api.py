"""Phase 7 integration tests: multi-step Research Agent, iteration loop, follow-up, & errors."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any, cast
from unittest.mock import AsyncMock

import pytest
from app.agents.research.schemas import (
    ResearchComparisonRow,
    ResearchEvidenceAssessment,
    ResearchFinding,
    ResearchPlan,
    ResearchReportOutput,
    ResearchReportSection,
    ResearchReportStatus,
)
from app.agents.schemas import IntentClassification, IntentType
from app.core.config import Settings, get_settings
from app.integrations.search.exceptions import SearchUnavailableError
from app.integrations.search.schemas import (
    RawSearchResult,
    SearchProviderResponse,
    SearchQueryRequest,
)
from app.integrations.search.tavily import TavilySearchProvider
from app.llm.gateway import (
    ChatCompletionResult,
    LiteLLMGateway,
    StructuredCompletionResult,
    TokenUsage,
)
from app.models.agent_run import AgentRun
from app.models.research import ResearchReport, ResearchSource
from httpx import AsyncClient
from langchain_core.messages import AIMessage
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from tests.conftest import get_test_settings


def _override_settings(client: AsyncClient, **overrides: Any) -> Settings:
    base = get_test_settings().model_dump()
    base.update(
        {
            "gemini_api_key": SecretStr("dummy-gemini"),
            "groq_api_key": SecretStr("dummy-groq"),
            "tavily_api_key": SecretStr("tvly-dummy-integration-test-key-123"),
            "research_enabled": True,
            "research_max_search_calls": 4,
            "research_max_iterations": 2,
        }
    )
    base.update(overrides)
    test_settings = Settings(**base)
    cast(Any, client._transport).app.dependency_overrides[get_settings] = lambda: test_settings
    return test_settings


async def _register_and_login(
    client: AsyncClient,
    *,
    email: str = "res_user@company.com",
    secret: str = "StrongPass123!",  # noqa: S107
) -> str:
    reg = await client.post(
        "/api/v1/auth/register",
        json={"email": email, "full_name": "Research User", "password": secret},
    )
    assert reg.status_code == 201
    login = await client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": secret},
    )
    assert login.status_code == 200
    return str(login.json()["access_token"])


@pytest.mark.asyncio
async def test_multi_iteration_research_persistence_and_contextual_followup(
    client: AsyncClient,
    db_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _override_settings(client)
    token = await _register_and_login(client, email="iter_research@company.com")
    headers = {"Authorization": f"Bearer {token}"}

    executed_queries: list[str] = []

    async def _fake_tavily(
        self: TavilySearchProvider,
        request: SearchQueryRequest,
        *,
        max_attempts_allowed: int = 2,
        deadline_monotonic: float | None = None,
        run_id: str | None = None,
    ) -> SearchProviderResponse:
        executed_queries.append(request.query)
        idx = len(executed_queries)
        return SearchProviderResponse(
            provider="tavily",
            query=request.query,
            search_depth="basic",
            attempts_used=1,
            retried_count=0,
            duration_ms=35,
            retrieved_at=datetime.now(UTC),
            estimated_credits=1.0,
            results=[
                RawSearchResult(
                    title=f"Source {idx} for {request.query}",
                    url=f"https://docs.example.com/topic-{idx}",
                    content=f"Evidence chunk {idx} covering {request.query} with verified details.",
                    score=0.91,
                )
            ],
        )

    monkeypatch.setattr(TavilySearchProvider, "search", _fake_tavily)

    call_idx = 0

    async def _fake_structured(
        self: LiteLLMGateway,
        messages: list[Any],
        *,
        schema: type[Any],
        **kwargs: Any,
    ) -> StructuredCompletionResult:
        nonlocal call_idx
        call_idx += 1
        if schema is IntentClassification:
            return StructuredCompletionResult(
                parsed=IntentClassification(
                    intent=IntentType.RESEARCH,
                    confidence=0.96,
                    reason="Multi-step external comparison requested.",
                ),
                provider="gemini",
                model="gemini/gemini-3.5-flash-lite",
                fallback_used=False,
                token_usage=TokenUsage(10, 8, 18),
                duration_ms=12,
            )
        if schema is ResearchPlan:
            # Turn 2 follow-up summarizes prior report without searching
            if call_idx > 4:
                return StructuredCompletionResult(
                    parsed=ResearchPlan(
                        objective="Summarize state management from previous comparison.",
                        research_questions=["How is state managed?"],
                        search_queries=[],
                        expected_report_sections=["State"],
                        requires_new_search=False,
                    ),
                    provider="gemini",
                    model="gemini/gemini-3.5-flash-lite",
                    fallback_used=False,
                    token_usage=TokenUsage(15, 10, 25),
                    duration_ms=10,
                )
            return StructuredCompletionResult(
                parsed=ResearchPlan(
                    objective="Compare LangGraph and CrewAI",
                    research_questions=[
                        "How does LangGraph handle state checkpoints?",
                        "How does CrewAI orchestrate multi-agent roles?",
                    ],
                    search_queries=["LangGraph state management documentation"],
                    expected_report_sections=["State Management", "Comparison"],
                    requires_new_search=True,
                ),
                provider="gemini",
                model="gemini/gemini-3.5-flash-lite",
                fallback_used=False,
                token_usage=TokenUsage(20, 15, 35),
                duration_ms=14,
            )
        if schema is ResearchEvidenceAssessment:
            return StructuredCompletionResult(
                parsed=ResearchEvidenceAssessment(
                    covered_questions=["How does LangGraph handle state checkpoints?"],
                    unanswered_questions=["How does CrewAI orchestrate multi-agent roles?"],
                    conflicting_evidence=[],
                    additional_search_queries=["CrewAI role orchestration documentation"],
                    should_continue=True,
                ),
                provider="gemini",
                model="gemini/gemini-3.5-flash-lite",
                fallback_used=False,
                token_usage=TokenUsage(22, 14, 36),
                duration_ms=11,
            )
        if schema is ResearchReportOutput:
            return StructuredCompletionResult(
                parsed=ResearchReportOutput(
                    title="LangGraph vs CrewAI Comparison",
                    objective="Compare LangGraph and CrewAI",
                    executive_summary="Both frameworks address agent orchestration differently.",
                    key_findings=[
                        ResearchFinding(
                            statement="LangGraph models explicit stateful graphs.",
                            source_ids=["SRC-1"],
                        ),
                        ResearchFinding(
                            statement="CrewAI focuses on role-based multi-agent crews.",
                            source_ids=["SRC-2"],
                        ),
                    ],
                    sections=[
                        ResearchReportSection(
                            heading="Architecture",
                            content=(
                                "LangGraph emphasizes cyclic state [SRC-1] vs "
                                "CrewAI crews [SRC-2]."
                            ),
                            source_ids=["SRC-1", "SRC-2"],
                        )
                    ],
                    comparison=[
                        ResearchComparisonRow(
                            criterion="Orchestration",
                            details=["Graph state machine [SRC-1]", "Role-based crews [SRC-2]"],
                            source_ids=["SRC-1", "SRC-2"],
                        )
                    ],
                    conclusion="Choose based on graph state control vs role delegation.",
                    recommendations=["Evaluate state durability needs before selecting."],
                    limitations=["Based on search-result excerpts only."],
                    unanswered_questions=[],
                    citations=["SRC-1", "SRC-2"],
                    status=ResearchReportStatus.COMPLETED,
                ),
                provider="gemini",
                model="gemini/gemini-3.5-flash-lite",
                fallback_used=False,
                token_usage=TokenUsage(50, 40, 90),
                duration_ms=25,
            )
        raise AssertionError(f"Unexpected schema: {schema}")

    monkeypatch.setattr(LiteLLMGateway, "ainvoke_structured", _fake_structured)
    monkeypatch.setattr(
        LiteLLMGateway,
        "ainvoke_chat",
        AsyncMock(
            return_value=ChatCompletionResult(
                message=AIMessage(
                    content=(
                        "From the saved report [SRC-1], LangGraph manages state "
                        "via checkpoints."
                    )
                ),
                provider="gemini",
                model="gemini/gemini-3.5-flash-lite",
                fallback_used=False,
                token_usage=TokenUsage(18, 12, 30),
                duration_ms=10,
            )
        ),
    )

    conv_res = await client.post(
        "/api/v1/conversations", headers=headers, json={"title": "Res Thread"}
    )
    assert conv_res.status_code == 201
    conv_id = conv_res.json()["id"]

    # Turn 1: genuine 2-iteration research
    r1 = await client.post(
        "/api/v1/agents/run",
        headers=headers,
        json={"conversation_id": conv_id, "message": "Compare LangGraph and CrewAI."},
    )
    assert r1.status_code == 200
    b1 = r1.json()
    assert b1["detected_intent"] == "research"
    assert b1["research_status"] == "completed"
    assert b1["research_iteration_count"] == 2
    assert b1["research_search_attempt_count"] == 2
    assert b1["research_source_count"] == 2
    assert b1["research_citation_count"] == 2
    assert b1["estimated_search_credits"] == 2.0
    assert executed_queries == [
        "LangGraph state management documentation",
        "CrewAI role orchestration documentation",
    ]
    report_id = b1["research_report_id"]
    assert report_id is not None

    # Verify history & detail endpoints
    hist = await client.get("/api/v1/research", headers=headers)
    assert hist.status_code == 200
    assert hist.json()["total"] == 1
    assert hist.json()["items"][0]["id"] == report_id

    detail = await client.get(f"/api/v1/research/{report_id}", headers=headers)
    assert detail.status_code == 200
    assert len(detail.json()["sources"]) == 2

    srcs = await client.get(f"/api/v1/research/{report_id}/sources", headers=headers)
    assert srcs.status_code == 200
    assert srcs.json()["total"] == 2

    # Turn 2: contextual follow-up WITHOUT triggering new Tavily searches
    r2 = await client.post(
        "/api/v1/agents/run",
        headers=headers,
        json={
            "conversation_id": conv_id,
            "message": "Expand briefly on LangGraph state management from that report.",
        },
    )
    assert r2.status_code == 200
    b2 = r2.json()
    assert b2["detected_intent"] == "research"
    assert b2["research_search_attempt_count"] == 0
    assert len(executed_queries) == 2
    assert "[SRC-1]" in b2["final_response"]

    # Verify DB rows intact and non-duplicated
    factory = async_sessionmaker(bind=db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        reports = (await session.execute(select(ResearchReport))).scalars().all()
        sources = (await session.execute(select(ResearchSource))).scalars().all()
        runs = (await session.execute(select(AgentRun))).scalars().all()
        assert len(reports) == 1
        assert len(sources) == 2
        assert len(runs) == 2


@pytest.mark.asyncio
async def test_partial_report_insufficient_evidence_and_disabled_tavily(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _override_settings(client)
    token = await _register_and_login(client, email="partial_res@company.com")
    headers = {"Authorization": f"Bearer {token}"}

    mode = {"case": "partial"}

    async def _conditional_search(
        self: TavilySearchProvider,
        request: SearchQueryRequest,
        **kwargs: Any,
    ) -> SearchProviderResponse:
        if mode["case"] == "partial" and "fail" in request.query.lower():
            raise SearchUnavailableError("503 upstream", attempts_used=1, retried_count=0)
        if mode["case"] == "empty":
            return SearchProviderResponse(
                provider="tavily",
                query=request.query,
                search_depth="basic",
                attempts_used=1,
                retried_count=0,
                duration_ms=15,
                retrieved_at=datetime.now(UTC),
                estimated_credits=1.0,
                results=[],
            )
        return SearchProviderResponse(
            provider="tavily",
            query=request.query,
            search_depth="basic",
            attempts_used=1,
            retried_count=0,
            duration_ms=15,
            retrieved_at=datetime.now(UTC),
            estimated_credits=1.0,
            results=[
                RawSearchResult(
                    title="Official pgvector Docs",
                    url="https://github.com/pgvector/pgvector",
                    content="pgvector adds vector similarity search to PostgreSQL.",
                )
            ],
        )

    monkeypatch.setattr(TavilySearchProvider, "search", _conditional_search)

    async def _fake_structured(
        self: LiteLLMGateway,
        messages: list[Any],
        *,
        schema: type[Any],
        **kwargs: Any,
    ) -> StructuredCompletionResult:
        if schema is IntentClassification:
            return StructuredCompletionResult(
                parsed=IntentClassification(
                    intent=IntentType.RESEARCH, confidence=0.95, reason="Research."
                ),
                provider="gemini",
                model="gemini/gemini-3.5-flash-lite",
                fallback_used=False,
                token_usage=TokenUsage(5, 5, 10),
                duration_ms=5,
            )
        if schema is ResearchPlan:
            return StructuredCompletionResult(
                parsed=ResearchPlan(
                    objective="Compare pgvector and FAISS",
                    research_questions=["Q1", "Q2"],
                    search_queries=["pgvector official overview", "faiss fail test query"],
                    expected_report_sections=["Overview"],
                    requires_new_search=True,
                ),
                provider="gemini",
                model="gemini/gemini-3.5-flash-lite",
                fallback_used=False,
                token_usage=TokenUsage(10, 10, 20),
                duration_ms=5,
            )
        if schema is ResearchEvidenceAssessment:
            return StructuredCompletionResult(
                parsed=ResearchEvidenceAssessment(should_continue=False),
                provider="gemini",
                model="gemini/gemini-3.5-flash-lite",
                fallback_used=False,
                token_usage=TokenUsage(5, 5, 10),
                duration_ms=5,
            )
        if schema is ResearchReportOutput:
            return StructuredCompletionResult(
                parsed=ResearchReportOutput(
                    title="Partial Comparison",
                    objective="Compare pgvector and FAISS",
                    executive_summary="Only pgvector search succeeded.",
                    key_findings=[
                        ResearchFinding(
                            statement="pgvector extends PostgreSQL.", source_ids=["SRC-1"]
                        )
                    ],
                    sections=[],
                    conclusion="Partial evidence collected.",
                    limitations=["Search excerpts only."],
                    citations=["SRC-1"],
                    status=ResearchReportStatus.COMPLETED,
                ),
                provider="gemini",
                model="gemini/gemini-3.5-flash-lite",
                fallback_used=False,
                token_usage=TokenUsage(20, 20, 40),
                duration_ms=10,
            )
        raise AssertionError(schema)

    monkeypatch.setattr(LiteLLMGateway, "ainvoke_structured", _fake_structured)

    # 1. Partial report when 1 of 2 searches fails
    r_partial = await client.post(
        "/api/v1/agents/run",
        headers=headers,
        json={"message": "Research pgvector vs FAISS"},
    )
    assert r_partial.status_code == 200
    assert r_partial.json()["research_status"] == "partial"

    # 2. Empty search results -> insufficient_evidence without fabricating citations
    mode["case"] = "empty"
    r_empty = await client.post(
        "/api/v1/agents/run",
        headers=headers,
        json={"message": "Research obscure non-indexed topic"},
    )
    assert r_empty.status_code == 200
    assert r_empty.json()["research_status"] == "insufficient_evidence"
    assert r_empty.json()["research_citation_count"] == 0

    # 3. Missing Tavily key -> Research reports unavailable cleanly without breaking General
    _override_settings(client, tavily_api_key=None)
    r_unavail = await client.post(
        "/api/v1/agents/run",
        headers=headers,
        json={"message": "Research RAG architectures"},
    )
    assert r_unavail.status_code == 200
    assert "unavailable" in r_unavail.json()["final_response"].lower()

    # Check Research ID placeholder check for 404
    r_404 = await client.get(f"/api/v1/research/{uuid.uuid4()}", headers=headers)
    assert r_404.status_code == 404


@pytest.mark.asyncio
async def test_concurrent_research_runs_and_rate_limit_failure(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify 2x concurrent bounded research runs and safe 429 rate-limit failure."""
    import asyncio

    from app.integrations.search.exceptions import SearchRateLimitError

    _override_settings(client)
    token = await _register_and_login(client, email="conc_res@company.com")
    headers = {"Authorization": f"Bearer {token}"}

    mode = {"rate_limited": False}

    async def _search_fn(
        self: TavilySearchProvider,
        request: SearchQueryRequest,
        **kwargs: Any,
    ) -> SearchProviderResponse:
        if mode["rate_limited"]:
            raise SearchRateLimitError("429 upstream limit", attempts_used=2, retried_count=1)
        await asyncio.sleep(0.05)
        return SearchProviderResponse(
            provider="tavily",
            query=request.query,
            search_depth="basic",
            attempts_used=1,
            retried_count=0,
            duration_ms=20,
            retrieved_at=datetime.now(UTC),
            estimated_credits=1.0,
            results=[
                RawSearchResult(
                    title=f"Doc {request.query}",
                    url=f"https://docs.example.com/{abs(hash(request.query)) % 1000}",
                    content=f"Evidence about {request.query}.",
                )
            ],
        )

    monkeypatch.setattr(TavilySearchProvider, "search", _search_fn)

    async def _fake_structured(
        self: LiteLLMGateway,
        messages: list[Any],
        *,
        schema: type[Any],
        **kwargs: Any,
    ) -> StructuredCompletionResult:
        if schema is IntentClassification:
            return StructuredCompletionResult(
                parsed=IntentClassification(
                    intent=IntentType.RESEARCH, confidence=0.95, reason="Research"
                ),
                provider="gemini",
                model="gemini/gemini-3.5-flash-lite",
                fallback_used=False,
                token_usage=TokenUsage(5, 5, 10),
                duration_ms=5,
            )
        if schema is ResearchPlan:
            return StructuredCompletionResult(
                parsed=ResearchPlan(
                    objective="Concurrent topic",
                    research_questions=["Q1"],
                    search_queries=["concurrent research query"],
                    expected_report_sections=["Summary"],
                    requires_new_search=True,
                ),
                provider="gemini",
                model="gemini/gemini-3.5-flash-lite",
                fallback_used=False,
                token_usage=TokenUsage(8, 8, 16),
                duration_ms=5,
            )
        if schema is ResearchEvidenceAssessment:
            return StructuredCompletionResult(
                parsed=ResearchEvidenceAssessment(should_continue=False),
                provider="gemini",
                model="gemini/gemini-3.5-flash-lite",
                fallback_used=False,
                token_usage=TokenUsage(5, 5, 10),
                duration_ms=5,
            )
        if schema is ResearchReportOutput:
            return StructuredCompletionResult(
                parsed=ResearchReportOutput(
                    title="Concurrent Research Summary",
                    objective="Concurrent topic",
                    executive_summary="Grounded summary.",
                    key_findings=[
                        ResearchFinding(statement="Fact verified.", source_ids=["SRC-1"])
                    ],
                    sections=[],
                    conclusion="Done.",
                    limitations=["Search snippets only."],
                    citations=["SRC-1"],
                    status=ResearchReportStatus.COMPLETED,
                ),
                provider="gemini",
                model="gemini/gemini-3.5-flash-lite",
                fallback_used=False,
                token_usage=TokenUsage(15, 15, 30),
                duration_ms=8,
            )
        raise AssertionError(schema)

    monkeypatch.setattr(LiteLLMGateway, "ainvoke_structured", _fake_structured)

    c1 = (await client.post("/api/v1/conversations", headers=headers, json={"title": "C1"})).json()
    c2 = (await client.post("/api/v1/conversations", headers=headers, json={"title": "C2"})).json()
    res1, res2 = await asyncio.gather(
        client.post(
            "/api/v1/agents/run",
            headers=headers,
            json={"conversation_id": c1["id"], "message": "Research topic one"},
        ),
        client.post(
            "/api/v1/agents/run",
            headers=headers,
            json={"conversation_id": c2["id"], "message": "Research topic two"},
        ),
    )
    assert res1.status_code == 200 and res2.status_code == 200
    assert res1.json()["research_status"] == "completed"
    assert res2.json()["research_status"] == "completed"
    assert res1.json()["research_report_id"] != res2.json()["research_report_id"]

    # Rate limit failure on all searches produces safe failed/insufficient report cleanly
    mode["rate_limited"] = True
    r_429 = await client.post(
        "/api/v1/agents/run",
        headers=headers,
        json={"message": "Research rate limited topic"},
    )
    assert r_429.status_code == 200
    assert r_429.json()["research_status"] == "failed"
    assert r_429.json()["research_citation_count"] == 0
