"""Async repository for user-isolated AgentRun and ToolExecution telemetry."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.agent_run import AgentRun
from app.models.tool_execution import ToolExecution


class AgentRunRepository:
    """PostgreSQL persistence for agent execution telemetry scoped to owner_user_id."""

    def __init__(self, db: AsyncSession) -> None:
        self._db = db

    async def create_run(self, run: AgentRun) -> AgentRun:
        """Persist an initial AgentRun row."""
        self._db.add(run)
        await self._db.flush()
        await self._db.refresh(run)
        return run

    async def finish_run(
        self,
        run: AgentRun,
        *,
        execution_status: str,
        detected_intent: str | None,
        actual_provider: str | None,
        actual_model: str | None,
        fallback_used: bool,
        input_tokens: int | None,
        output_tokens: int | None,
        total_tokens: int | None,
        duration_ms: int,
        safe_error_category: str | None,
        tool_summaries: list[dict[str, object]],
        retrieval_mode: str | None = None,
        retrieval_duration_ms: int | None = None,
        retrieved_candidate_count: int | None = None,
        selected_evidence_count: int | None = None,
        citation_count: int | None = None,
        answer_status: str | None = None,
        generation_duration_ms: int | None = None,
        operations_status: str | None = None,
        business_reference_count: int | None = None,
        approval_request_id: uuid.UUID | None = None,
        approval_wait_ms: int | None = None,
        research_report_id: uuid.UUID | None = None,
        research_status: str | None = None,
        search_attempt_count: int | None = None,
        successful_search_count: int | None = None,
        failed_search_count: int | None = None,
        research_iteration_count: int | None = None,
        research_source_count: int | None = None,
        research_citation_count: int | None = None,
        estimated_search_credits: float | None = None,
        search_duration_ms: int | None = None,
        guardrail_action: str | None = None,
        guardrail_reason_code: str | None = None,
        output_redacted_count: int | None = None,
        estimated_cost_usd: Decimal | None = None,
        completed_at: datetime | None = None,
    ) -> None:
        """Update AgentRun telemetry and persist ToolExecution rows atomically."""
        run.execution_status = execution_status
        run.detected_intent = detected_intent
        run.actual_provider = actual_provider
        run.actual_model = actual_model
        run.fallback_used = fallback_used
        run.input_tokens = input_tokens
        run.output_tokens = output_tokens
        run.total_tokens = total_tokens
        run.duration_ms = duration_ms
        run.safe_error_category = safe_error_category
        run.retrieval_mode = retrieval_mode
        run.retrieval_duration_ms = retrieval_duration_ms
        run.retrieved_candidate_count = retrieved_candidate_count
        run.selected_evidence_count = selected_evidence_count
        run.citation_count = citation_count
        run.answer_status = answer_status
        run.generation_duration_ms = generation_duration_ms
        run.operations_status = operations_status
        run.business_reference_count = business_reference_count
        if approval_request_id is not None:
            run.approval_request_id = approval_request_id
        if approval_wait_ms is not None:
            run.approval_wait_ms = approval_wait_ms
        if research_report_id is not None:
            run.research_report_id = research_report_id
        run.research_status = research_status
        run.search_attempt_count = search_attempt_count
        run.successful_search_count = successful_search_count
        run.failed_search_count = failed_search_count
        run.research_iteration_count = research_iteration_count
        run.research_source_count = research_source_count
        run.research_citation_count = research_citation_count
        run.estimated_search_credits = estimated_search_credits
        run.search_duration_ms = search_duration_ms
        run.guardrail_action = guardrail_action
        run.guardrail_reason_code = guardrail_reason_code
        run.output_redacted_count = output_redacted_count
        if estimated_cost_usd is not None:
            run.estimated_cost_usd = estimated_cost_usd
        run.completed_at = completed_at or (
            None if execution_status == "awaiting_approval" else datetime.now(UTC)
        )

        for summary in tool_summaries:
            self._db.add(
                ToolExecution(
                    agent_run_id=run.id,
                    tool_name=str(summary.get("tool_name", "unknown"))[:64],
                    execution_status=str(summary.get("status", "failed"))[:32],
                    duration_ms=int(str(summary.get("duration_ms", 0))),
                    safe_error_category=(
                        str(summary["safe_error_category"])[:64]
                        if summary.get("safe_error_category") is not None
                        else None
                    ),
                )
            )
        await self._db.flush()

    async def list_for_owner(
        self,
        *,
        owner_user_id: uuid.UUID,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[AgentRun], int]:
        """List agent runs owned strictly by owner_user_id."""
        total_stmt = (
            select(func.count())
            .select_from(AgentRun)
            .where(AgentRun.owner_user_id == owner_user_id)
        )
        total = int((await self._db.execute(total_stmt)).scalar_one())

        items_stmt = (
            select(AgentRun)
            .options(selectinload(AgentRun.tool_executions))
            .where(AgentRun.owner_user_id == owner_user_id)
            .order_by(AgentRun.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
        items = list((await self._db.execute(items_stmt)).scalars().all())
        return items, total

    async def get_by_id(self, *, run_id: uuid.UUID) -> AgentRun | None:
        """Fetch an AgentRun by ID internally (e.g. during approval resumption)."""
        stmt = (
            select(AgentRun)
            .options(selectinload(AgentRun.tool_executions))
            .where(AgentRun.id == run_id)
        )
        return (await self._db.execute(stmt)).scalar_one_or_none()

    async def get_by_id_for_owner(
        self,
        *,
        run_id: uuid.UUID,
        owner_user_id: uuid.UUID,
    ) -> AgentRun | None:
        """Fetch an AgentRun with tool executions only if owned by owner_user_id."""
        stmt = (
            select(AgentRun)
            .options(selectinload(AgentRun.tool_executions))
            .where(
                AgentRun.id == run_id,
                AgentRun.owner_user_id == owner_user_id,
            )
        )
        result = await self._db.execute(stmt)
        return result.scalar_one_or_none()
