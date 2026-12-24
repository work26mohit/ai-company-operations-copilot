"""Domain service for owner-isolated ResearchReport persistence, queries, and follow-ups."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.research.evidence import sanitize_research_delimiters
from app.agents.research.schemas import NormalizedResearchSource, ResearchPlan, ResearchReportOutput
from app.core.exceptions import NotFoundError
from app.models.research import ResearchReport, ResearchSource
from app.models.user import User
from app.repositories.research_repository import ResearchRepository
from app.schemas.research import (
    ResearchReportDetailResponse,
    ResearchReportListResponse,
    ResearchReportSummaryRead,
    ResearchSourceRead,
    ResearchSourcesListResponse,
)


class ResearchService:
    """Business logic for Phase 7 research history, follow-up context, and idempotent saves."""

    def __init__(
        self,
        *,
        db: AsyncSession,
        repository: ResearchRepository | None = None,
    ) -> None:
        self._db = db
        self._repo = repository or ResearchRepository(db)

    async def list_reports(
        self,
        *,
        current_user: User,
        limit: int = 20,
        offset: int = 0,
    ) -> ResearchReportListResponse:
        """List research reports strictly owned by current_user."""
        rows, total = await self._repo.list_for_owner(
            owner_user_id=current_user.id,
            limit=limit,
            offset=offset,
        )
        return ResearchReportListResponse(
            items=[ResearchReportSummaryRead.model_validate(r) for r in rows],
            total=total,
            limit=limit,
            offset=offset,
        )

    async def get_report_detail(
        self,
        *,
        current_user: User,
        report_id: uuid.UUID,
    ) -> ResearchReportDetailResponse:
        """Return full persisted report and sources strictly if owned by current_user."""
        row = await self._repo.get_for_owner(
            report_id=report_id,
            owner_user_id=current_user.id,
            with_sources=True,
        )
        if row is None:
            raise NotFoundError("Research report not found")

        return ResearchReportDetailResponse(
            report=ResearchReportSummaryRead.model_validate(row),
            report_content=dict(row.report_content or {}),
            research_plan=dict(row.research_plan or {}),
            sources=[ResearchSourceRead.model_validate(s) for s in row.sources],
        )

    async def get_report_sources(
        self,
        *,
        current_user: User,
        report_id: uuid.UUID,
    ) -> ResearchSourcesListResponse:
        """Return sources strictly for an owner-authorized ResearchReport."""
        report, sources = await self._repo.get_sources_for_report(
            report_id=report_id,
            owner_user_id=current_user.id,
        )
        if report is None:
            raise NotFoundError("Research report not found")
        return ResearchSourcesListResponse(
            report_id=report.id,
            items=[ResearchSourceRead.model_validate(s) for s in sources],
            total=len(sources),
        )

    async def persist_report(
        self,
        *,
        owner_user_id: uuid.UUID,
        conversation_id: uuid.UUID | None,
        agent_run_id: uuid.UUID,
        objective: str,
        report_output: ResearchReportOutput,
        research_plan: ResearchPlan | dict[str, Any],
        sources: Sequence[NormalizedResearchSource | dict[str, Any]],
        search_attempt_count: int,
        successful_search_count: int,
        failed_search_count: int,
        research_iteration_count: int,
        estimated_search_credits: float,
        duration_ms: int,
    ) -> ResearchReport:
        """Persist a validated research report and deduplicated sources idempotently per run."""
        existing = await self._repo.get_by_agent_run_id(
            agent_run_id=agent_run_id,
            owner_user_id=owner_user_id,
        )
        if existing is not None:
            return existing

        plan_dict = (
            research_plan.model_dump(mode="json")
            if isinstance(research_plan, ResearchPlan)
            else dict(research_plan)
        )
        report_dict = report_output.model_dump(mode="json")

        report_id = uuid.uuid4()
        report_row = ResearchReport(
            id=report_id,
            owner_user_id=owner_user_id,
            conversation_id=conversation_id,
            agent_run_id=agent_run_id,
            title=report_output.title[:260],
            objective=objective[:600],
            status=report_output.status.value,
            executive_summary=report_output.executive_summary,
            report_content=report_dict,
            research_plan=plan_dict,
            search_attempt_count=max(0, search_attempt_count),
            successful_search_count=max(0, successful_search_count),
            failed_search_count=max(0, failed_search_count),
            research_iteration_count=max(0, research_iteration_count),
            source_count=len(sources),
            citation_count=len(report_output.citations),
            estimated_search_credits=round(max(0.0, float(estimated_search_credits)), 2),
            duration_ms=max(0, duration_ms),
        )

        source_rows: list[ResearchSource] = []
        seen_canonical: set[str] = set()
        for raw_src in sources:
            norm = (
                raw_src
                if isinstance(raw_src, NormalizedResearchSource)
                else NormalizedResearchSource.model_validate(raw_src)
            )
            if norm.canonical_url in seen_canonical:
                continue
            seen_canonical.add(norm.canonical_url)
            parsed_retrieved: datetime | None = None
            try:
                parsed_retrieved = datetime.fromisoformat(norm.retrieved_at)
            except ValueError:
                parsed_retrieved = None
            source_rows.append(
                ResearchSource(
                    id=uuid.uuid4(),
                    research_report_id=report_id,
                    source_reference=norm.source_id[:32],
                    title=norm.title[:300],
                    url=norm.url[:2048],
                    canonical_url=norm.canonical_url[:2048],
                    domain=norm.domain[:255],
                    content_excerpt=norm.content_excerpt,
                    provider_relevance_score=norm.provider_relevance_score,
                    published_at=norm.published_at[:64] if norm.published_at else None,
                    retrieved_at=parsed_retrieved,
                    search_query=norm.search_query[:320],
                )
            )

        return await self._repo.create_report_with_sources(
            report=report_row,
            sources=source_rows,
        )

    async def build_conversation_followup_context(
        self,
        *,
        conversation_id: uuid.UUID,
        owner_user_id: uuid.UUID,
        max_chars: int = 8000,
    ) -> tuple[str | None, list[dict[str, Any]], uuid.UUID | None]:
        """Load bounded prior report summary & sources from this conversation for follow-ups."""
        reports = await self._repo.list_recent_for_conversation(
            conversation_id=conversation_id,
            owner_user_id=owner_user_id,
            limit=2,
        )
        if not reports:
            return None, [], None

        latest = reports[0]
        content = dict(latest.report_content or {})
        sections = content.get("sections") or []
        findings = content.get("key_findings") or []

        parts: list[str] = [
            f"Prior Research Report ID: {latest.id}",
            f"Title: {sanitize_research_delimiters(latest.title)}",
            f"Objective: {sanitize_research_delimiters(latest.objective)}",
            f"Status: {latest.status}",
            f"Executive Summary: {sanitize_research_delimiters(latest.executive_summary[:1400])}",
        ]
        if findings:
            f_lines = [
                f"- {sanitize_research_delimiters(str(f.get('statement', ''))[:320])} "
                f"({', '.join(f.get('source_ids') or [])})"
                for f in findings[:6]
                if isinstance(f, dict)
            ]
            if f_lines:
                parts.append("Key Findings:\n" + "\n".join(f_lines))
        if sections:
            sec_lines = [
                f"- {sanitize_research_delimiters(str(s.get('heading', '')))}: "
                f"{sanitize_research_delimiters(str(s.get('content', ''))[:650])} "
                f"({', '.join(s.get('source_ids') or [])})"
                for s in sections[:5]
                if isinstance(s, dict)
            ]
            if sec_lines:
                parts.append("Sections Summary:\n" + "\n".join(sec_lines))

        summary_block = "\n\n".join(parts)[:max_chars]

        prior_sources: list[dict[str, Any]] = [
            NormalizedResearchSource(
                source_id=s.source_reference,
                title=s.title,
                url=s.url,
                canonical_url=s.canonical_url,
                domain=s.domain,
                content_excerpt=s.content_excerpt[:2000],
                provider_relevance_score=s.provider_relevance_score,
                published_at=s.published_at,
                retrieved_at=(
                    s.retrieved_at.isoformat() if s.retrieved_at else latest.created_at.isoformat()
                ),
                search_query=s.search_query,
            ).model_dump()
            for s in latest.sources
        ]
        return summary_block, prior_sources, latest.id
