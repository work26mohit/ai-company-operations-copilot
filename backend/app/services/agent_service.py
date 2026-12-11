"""Agent orchestration service coordinating LangGraph execution and telemetry persistence."""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.graph import build_copilot_graph
from app.agents.schemas import IntentType, TokenUsageSummary, ToolExecutionSummary
from app.agents.state import AgentState
from app.core.config import Settings
from app.core.exceptions import (
    ExternalServiceError,
    ExternalServicePermanentError,
    NotFoundError,
    ValidationAppError,
)
from app.core.logging import correlation_id_ctx
from app.llm.gateway import LiteLLMGateway
from app.models.agent_run import AgentRun, AgentRunStatus
from app.models.user import User
from app.repositories.agent_run_repository import AgentRunRepository
from app.schemas.agent import (
    AgentCapabilitiesResponse,
    AgentRunListResponse,
    AgentRunRead,
    AgentRunRequest,
    AgentRunResponse,
    ToolCapabilityRead,
)
from app.tools.registry import ToolRegistry
from app.tools.safe_tools import build_phase3_tool_registry

logger = logging.getLogger(__name__)

WORKFLOW_NAME = "copilot_foundation"


class AgentExecutionService:
    """Executes Phase 3 LangGraph workflows for authenticated users and persists telemetry."""

    def __init__(
        self,
        *,
        db: AsyncSession,
        settings: Settings,
        gateway: LiteLLMGateway | None = None,
        tool_registry: ToolRegistry | None = None,
    ) -> None:
        self._db = db
        self._settings = settings
        self._repo = AgentRunRepository(db)
        self._gateway = gateway or LiteLLMGateway(settings)
        self._tool_registry = tool_registry or build_phase3_tool_registry()

    def get_capabilities(self, *, user: User) -> AgentCapabilitiesResponse:
        """Return active Phase 3 models, limits, and permitted tools for the user's role."""
        provider_status = self._gateway.get_provider_status()
        tools = [
            ToolCapabilityRead(
                name=t.name,
                description=t.description,
                read_only=t.read_only,
                timeout_seconds=t.timeout_seconds,
            )
            for t in self._tool_registry.list_tools_for_role(user.role)
        ]
        return AgentCapabilitiesResponse(
            workflow_name=WORKFLOW_NAME,
            active_phase="Phase 3",
            primary_model=str(provider_status["primary_model"]),
            primary_provider=str(provider_status["primary_provider"]),
            primary_configured=bool(provider_status["primary_configured"]),
            fallback_enabled=bool(provider_status["fallback_enabled"]),
            fallback_model=(
                str(provider_status["fallback_model"])
                if provider_status["fallback_model"]
                else None
            ),
            fallback_provider=(
                str(provider_status["fallback_provider"])
                if provider_status["fallback_provider"]
                else None
            ),
            fallback_configured=bool(provider_status["fallback_configured"]),
            supported_intents=[IntentType.GENERAL.value],
            unavailable_future_intents=[
                IntentType.KNOWLEDGE.value,
                IntentType.OPERATIONS.value,
                IntentType.RESEARCH.value,
            ],
            available_tools=tools,
            limits={
                "max_steps": self._settings.agent_max_steps,
                "max_tool_calls": self._settings.agent_max_tool_calls,
                "max_execution_seconds": self._settings.agent_max_execution_seconds,
                "max_input_chars": self._settings.agent_max_input_chars,
            },
        )

    async def run_agent(
        self,
        *,
        user: User,
        payload: AgentRunRequest,
    ) -> AgentRunResponse:
        """Run the Phase 3 LangGraph workflow with trusted user identity and execution limits."""
        cleaned = payload.message.strip()
        if not cleaned:
            raise ValidationAppError("Message cannot be empty")
        if len(cleaned) > self._settings.agent_max_input_chars:
            max_chars = self._settings.agent_max_input_chars
            raise ValidationAppError(
                f"Message exceeds maximum length of {max_chars} characters"
            )

        provider_status = self._gateway.get_provider_status()
        if not provider_status["primary_configured"]:
            raise ExternalServicePermanentError(
                f"Primary LLM provider '{provider_status['primary_provider']}' is not configured"
            )

        request_id = correlation_id_ctx.get()
        run = AgentRun(
            owner_user_id=user.id,
            request_id=request_id,
            workflow_name=WORKFLOW_NAME,
            execution_status=AgentRunStatus.RUNNING.value,
            requested_model=self._settings.llm_primary_model,
        )
        await self._repo.create_run(run)
        await self._db.commit()

        run_id_str = str(run.id)
        started = time.monotonic()

        initial_state: AgentState = {
            "messages": [],
            "request_id": request_id,
            "run_id": run_id_str,
            "user_id": str(user.id),
            "user_role": user.role.value,
            "user_input": cleaned,
            "intent": None,
            "intent_confidence": None,
            "intent_reason": None,
            "current_step": "init",
            "tool_calls": [],
            "tool_results": [],
            "tool_summaries": [],
            "final_response": None,
            "provider_used": None,
            "model_used": None,
            "fallback_used": False,
            "error": None,
            "error_category": None,
            "step_count": 0,
            "tool_call_count": 0,
            "token_usage": {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0},
            "max_steps": self._settings.agent_max_steps,
            "max_tool_calls": self._settings.agent_max_tool_calls,
            "max_input_chars": self._settings.agent_max_input_chars,
        }

        graph = build_copilot_graph(gateway=self._gateway, tool_registry=self._tool_registry)
        final_state: dict[str, Any] = {}

        try:
            final_state = await asyncio.wait_for(
                graph.ainvoke(
                    initial_state,
                    config={"recursion_limit": self._settings.agent_max_steps * 2 + 2},
                ),
                timeout=float(self._settings.agent_max_execution_seconds),
            )
        except TimeoutError as exc:
            duration_ms = int((time.monotonic() - started) * 1000)
            await self._repo.finish_run(
                run,
                execution_status=AgentRunStatus.TIMED_OUT.value,
                detected_intent=None,
                actual_provider=None,
                actual_model=None,
                fallback_used=False,
                input_tokens=None,
                output_tokens=None,
                total_tokens=None,
                duration_ms=duration_ms,
                safe_error_category="execution_timeout",
                tool_summaries=[],
            )
            await self._db.commit()
            logger.warning(
                "Agent workflow timed out",
                extra={"run_id": run_id_str, "duration_ms": duration_ms},
            )
            raise ExternalServiceError("Agent workflow execution timed out") from exc
        except Exception as exc:
            duration_ms = int((time.monotonic() - started) * 1000)
            await self._repo.finish_run(
                run,
                execution_status=AgentRunStatus.FAILED.value,
                detected_intent=None,
                actual_provider=None,
                actual_model=None,
                fallback_used=False,
                input_tokens=None,
                output_tokens=None,
                total_tokens=None,
                duration_ms=duration_ms,
                safe_error_category=type(exc).__name__,
                tool_summaries=[],
            )
            await self._db.commit()
            logger.exception(
                "Unexpected agent workflow error",
                extra={"run_id": run_id_str, "error_type": type(exc).__name__},
            )
            raise ExternalServiceError("Unable to complete agent workflow") from exc

        duration_ms = int((time.monotonic() - started) * 1000)
        usage_dict = final_state.get("token_usage") or {}
        in_tok = int(usage_dict.get("input_tokens", 0))
        out_tok = int(usage_dict.get("output_tokens", 0))
        tot_tok = int(usage_dict.get("total_tokens", 0))
        tool_summaries_raw = list(final_state.get("tool_summaries") or [])
        error_category = final_state.get("error_category")
        has_error = bool(final_state.get("error"))

        await self._repo.finish_run(
            run,
            execution_status=(
                AgentRunStatus.FAILED.value if has_error else AgentRunStatus.COMPLETED.value
            ),
            detected_intent=final_state.get("intent"),
            actual_provider=final_state.get("provider_used"),
            actual_model=final_state.get("model_used"),
            fallback_used=bool(final_state.get("fallback_used", False)),
            input_tokens=in_tok if tot_tok > 0 or in_tok > 0 else None,
            output_tokens=out_tok if tot_tok > 0 or out_tok > 0 else None,
            total_tokens=tot_tok if tot_tok > 0 else None,
            duration_ms=duration_ms,
            safe_error_category=str(error_category) if error_category else None,
            tool_summaries=tool_summaries_raw,
        )
        await self._db.commit()

        if has_error:
            safe_error = str(final_state.get("error") or "Agent execution failed")
            if error_category in ("validation_error", "input_too_long"):
                raise ValidationAppError(safe_error)
            raise ExternalServiceError(safe_error)

        logger.info(
            "Agent workflow completed",
            extra={
                "run_id": run_id_str,
                "workflow_name": WORKFLOW_NAME,
                "execution_status": "completed",
                "intent": final_state.get("intent"),
                "provider": final_state.get("provider_used"),
                "model": final_state.get("model_used"),
                "fallback_used": bool(final_state.get("fallback_used", False)),
                "total_tokens": tot_tok,
                "duration_ms": duration_ms,
            },
        )

        return AgentRunResponse(
            run_id=run.id,
            final_response=str(final_state.get("final_response") or ""),
            detected_intent=str(final_state.get("intent") or IntentType.GENERAL.value),
            intent_confidence=final_state.get("intent_confidence"),
            execution_status=AgentRunStatus.COMPLETED.value,
            actual_provider=final_state.get("provider_used"),
            actual_model=final_state.get("model_used"),
            fallback_used=bool(final_state.get("fallback_used", False)),
            tool_executions=[
                ToolExecutionSummary.model_validate(item) for item in tool_summaries_raw
            ],
            token_usage=TokenUsageSummary(
                input_tokens=in_tok,
                output_tokens=out_tok,
                total_tokens=tot_tok,
            ),
            duration_ms=duration_ms,
        )

    async def list_runs(
        self,
        *,
        owner_user_id: uuid.UUID,
        limit: int = 20,
        offset: int = 0,
    ) -> AgentRunListResponse:
        """Return paginated agent execution runs owned by owner_user_id."""
        items, total = await self._repo.list_for_owner(
            owner_user_id=owner_user_id,
            limit=limit,
            offset=offset,
        )
        return AgentRunListResponse(
            items=[AgentRunRead.model_validate(item) for item in items],
            total=total,
        )

    async def get_run(
        self,
        *,
        run_id: uuid.UUID,
        owner_user_id: uuid.UUID,
    ) -> AgentRunRead:
        """Return a single AgentRun strictly if owned by owner_user_id."""
        run = await self._repo.get_by_id_for_owner(
            run_id=run_id,
            owner_user_id=owner_user_id,
        )
        if run is None:
            raise NotFoundError("Agent run not found")
        return AgentRunRead.model_validate(run)
