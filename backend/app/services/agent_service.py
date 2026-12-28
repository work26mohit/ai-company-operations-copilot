"""Agent orchestration service coordinating LangGraph execution and telemetry persistence."""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
import weakref
from collections.abc import Awaitable, Callable
from contextlib import nullcontext
from decimal import Decimal
from typing import Any, Literal, cast

import httpx
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.types import Command
from psycopg import OperationalError as PsycopgOperationalError
from psycopg_pool import PoolTimeout
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.graph import build_copilot_graph
from app.agents.research.schemas import NormalizedResearchSource, ResearchReportStatus
from app.agents.schemas import (
    CitationReference,
    IntentType,
    OperationsStatus,
    TokenUsageSummary,
    ToolExecutionSummary,
)
from app.agents.state import AgentState
from app.core.config import Settings
from app.core.exceptions import (
    AuthorizationError,
    ConflictError,
    ExternalServiceError,
    ExternalServicePermanentError,
    NotFoundError,
    ValidationAppError,
)
from app.core.logging import correlation_id_ctx
from app.db.redis import RedisManager
from app.db.thread_lock import acquire_thread_execution_lock
from app.integrations.search.base import ExternalSearchProvider
from app.integrations.search.tavily import TavilySearchProvider
from app.llm.gateway import LiteLLMGateway, is_litellm_loaded, prewarm_litellm_runtime
from app.llm.readiness import AIRuntimeReadinessManager, AIRuntimeState
from app.models.agent_run import AgentRun, AgentRunStatus
from app.models.approval import ApprovalStatus
from app.models.conversation import Conversation, ConversationMessageRole, ConversationStatus
from app.models.user import User, UserRole
from app.observability import ObservabilityTracer, SpanKind, get_current_tracer
from app.repositories.agent_run_repository import AgentRunRepository
from app.repositories.approval_repository import ApprovalRepository
from app.repositories.conversation_repository import ConversationRepository
from app.repositories.document_repository import DocumentRepository
from app.repositories.user_repository import UserRepository
from app.retrieval.hybrid_retriever import HybridRetrieverService
from app.schemas.agent import (
    AgentCapabilitiesResponse,
    AgentRunListResponse,
    AgentRunRead,
    AgentRunRequest,
    AgentRunResponse,
    ToolCapabilityRead,
)
from app.schemas.approval import ApprovalDecisionResponse, PendingApprovalSummary
from app.schemas.business import BusinessRecordReference
from app.security.audit import SecurityAuditService
from app.security.exceptions import (
    AIRuntimeNotReadyError,
    RateLimiterUnavailableError,
    RateLimitExceededError,
    SecurityGuardrailError,
)
from app.security.rate_limiter import RedisRateLimiter
from app.security.schemas import GuardrailAction, SecuritySeverity
from app.services.approval_service import ApprovalService
from app.services.business_service import BusinessOperationsService
from app.services.conversation_service import derive_conversation_title
from app.services.research_service import ResearchService
from app.tools.registry import ToolRegistry
from app.tools.research_tools import ResearchSearchToolAdapter
from app.tools.safe_tools import build_phase3_tool_registry

logger = logging.getLogger(__name__)

WORKFLOW_NAME = "copilot_foundation"

_LOOP_SEMAPHORES: weakref.WeakKeyDictionary[
    asyncio.AbstractEventLoop, dict[int, asyncio.Semaphore]
] = weakref.WeakKeyDictionary()


def _get_agent_semaphore(max_concurrent: int) -> asyncio.Semaphore:
    """Return a per-event-loop semaphore bounding concurrent agent runs."""
    loop = asyncio.get_running_loop()
    per_limit = _LOOP_SEMAPHORES.setdefault(loop, {})
    sem = per_limit.get(max_concurrent)
    if sem is None:
        sem = asyncio.Semaphore(max(1, max_concurrent))
        per_limit[max_concurrent] = sem
    return sem


class AgentExecutionService:
    """Executes Phase 3 LangGraph workflows for authenticated users and persists telemetry."""

    def __init__(
        self,
        *,
        db: AsyncSession,
        settings: Settings,
        gateway: LiteLLMGateway | None = None,
        tool_registry: ToolRegistry | None = None,
        retriever: HybridRetrieverService | None = None,
        doc_repo: DocumentRepository | None = None,
        business_service: BusinessOperationsService | None = None,
        approval_service: ApprovalService | None = None,
        search_provider: ExternalSearchProvider | None = None,
        search_http_client: httpx.AsyncClient | None = None,
        research_service: ResearchService | None = None,
        checkpointer: BaseCheckpointSaver[Any] | None = None,
        redis_manager: RedisManager | None = None,
        readiness_manager: AIRuntimeReadinessManager | None = None,
        checkpoint_manager: Any = None,
        tracer: ObservabilityTracer | None = None,
    ) -> None:
        self._db = db
        self._settings = settings
        self._tracer = tracer or get_current_tracer(settings)
        self._repo = AgentRunRepository(db)
        self._conv_repo = ConversationRepository(db)
        self._approval_repo = ApprovalRepository(db)
        self._doc_repo = doc_repo or DocumentRepository(db)
        self._user_repo = UserRepository(db)
        self._business_service = business_service or BusinessOperationsService(
            db=db, settings=settings
        )
        self._approval_service = approval_service or ApprovalService(db=db, settings=settings)
        self._search_provider: ExternalSearchProvider = search_provider or TavilySearchProvider(
            settings,
            http_client=search_http_client,
        )
        self._research_service = research_service or ResearchService(db=db)
        self._gateway = gateway or LiteLLMGateway(settings, tracer=self._tracer)
        self._tool_registry = tool_registry or build_phase3_tool_registry(
            business_service=self._business_service,
            research_adapter=ResearchSearchToolAdapter(
                provider=self._search_provider,
                settings=settings,
            ),
            settings=settings,
        )
        self._retriever: HybridRetrieverService | None = retriever
        self._checkpointer = checkpointer
        self._redis_manager = redis_manager
        self._readiness_manager = readiness_manager
        self._checkpoint_manager = checkpoint_manager

    def _get_retriever(self) -> HybridRetrieverService:
        if self._retriever is None:
            self._retriever = HybridRetrieverService(db=self._db, settings=self._settings)
        return self._retriever

    def get_capabilities(self, *, user: User) -> AgentCapabilitiesResponse:
        """Return active Phase 8 models, limits, and permitted tools for the user's role."""
        provider_status = self._gateway.get_provider_status()
        research_ready = self._settings.research_enabled and self._search_provider.is_configured()
        tools = [
            ToolCapabilityRead(
                name=t.name,
                description=t.description,
                read_only=t.read_only,
                action_classification=t.action_classification,
                timeout_seconds=t.timeout_seconds,
                tool_category=t.tool_category,
            )
            for t in self._tool_registry.list_tools_for_role(user.role)
        ]
        supported = [
            IntentType.GENERAL.value,
            IntentType.KNOWLEDGE.value,
            IntentType.OPERATIONS.value,
        ]
        unavailable: list[str] = []
        if research_ready:
            supported.append(IntentType.RESEARCH.value)
        else:
            unavailable.append(IntentType.RESEARCH.value)
        return AgentCapabilitiesResponse(
            workflow_name=WORKFLOW_NAME,
            active_phase="Phase 7",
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
            research_configured=research_ready,
            research_search_depth=self._settings.research_search_depth,
            ai_runtime_status=(
                self._readiness_manager.status.value
                if self._readiness_manager is not None
                else AIRuntimeState.READY.value
            ),
            supported_intents=supported,
            unavailable_future_intents=unavailable,
            available_tools=tools,
            limits={
                "max_steps": self._settings.agent_max_steps,
                "max_tool_calls": self._settings.agent_max_tool_calls,
                "max_tool_result_chars": self._settings.agent_max_tool_result_chars,
                "max_execution_seconds": self._settings.agent_max_execution_seconds,
                "max_input_chars": self._settings.agent_max_input_chars,
                "knowledge_retrieval_top_k": self._settings.knowledge_retrieval_top_k,
                "knowledge_max_context_chars": self._settings.knowledge_max_context_chars,
                "conversation_max_context_messages": (
                    self._settings.conversation_max_context_messages
                ),
                "conversation_max_context_chars": self._settings.conversation_max_context_chars,
                "approval_expiration_hours": self._settings.approval_expiration_hours,
                "research_max_search_calls": self._settings.research_max_search_calls,
                "research_max_iterations": self._settings.research_max_iterations,
                "research_max_queries_per_iteration": (
                    self._settings.research_max_queries_per_iteration
                ),
                "research_max_results_per_search": self._settings.research_max_results_per_search,
                "research_max_sources": self._settings.research_max_sources,
            },
        )

    async def _assert_active_authorized_user(
        self,
        user_id: uuid.UUID,
        *,
        expected_role: UserRole | None = None,
        allow_must_change_password: bool = False,
        label: str = "User",
    ) -> User | None:
        """Re-read authoritative DB user state to block deactivated accounts mid-flight."""
        if not isinstance(self._db, AsyncSession):
            return None
        if not self._db.is_active:
            await self._db.rollback()
        fresh = await self._user_repo.get_by_id(user_id, populate_existing=True)
        if fresh is None or not fresh.is_active:
            raise AuthorizationError(
                f"{label} account is inactive or no longer authorized.",
                error_code="user_account_inactive",
            )
        if not allow_must_change_password and fresh.must_change_password:
            raise AuthorizationError(
                f"{label} must change their password before continuing.",
                error_code="password_change_required",
            )
        if expected_role is not None and fresh.role != expected_role:
            raise AuthorizationError(
                f"{label} authorization role has changed.",
                error_code="role_authorization_changed",
            )
        return fresh

    async def _authorize_user_for_graph(self, user_id: uuid.UUID) -> None:
        """Graph node callback enforcing active DB user state before sensitive steps."""
        await self._assert_active_authorized_user(user_id)

    def _compile_graph(
        self,
        *,
        on_research_routed: Callable[[float], Awaitable[None]] | None = None,
    ) -> Any:
        return build_copilot_graph(
            gateway=self._gateway,
            tool_registry=self._tool_registry,
            retriever=self._get_retriever(),
            doc_repo=self._doc_repo,
            approval_service=self._approval_service,
            search_provider=self._search_provider,
            research_service=self._research_service,
            checkpointer=self._checkpointer,
            settings=self._settings,
            redis_manager=self._redis_manager,
            on_research_routed=on_research_routed,
            authorize_user_fn=self._authorize_user_for_graph,
            tracer=self._tracer,
        )

    async def run_agent(
        self,
        *,
        user: User,
        payload: AgentRunRequest,
    ) -> AgentRunResponse:
        """Run Phase 6 LangGraph workflow with optional conversation memory and HITL approvals."""
        cleaned = payload.message.strip()
        if not cleaned:
            raise ValidationAppError("Message cannot be empty")
        if len(cleaned) > self._settings.agent_max_input_chars:
            max_chars = self._settings.agent_max_input_chars
            raise ValidationAppError(f"Message exceeds maximum length of {max_chars} characters")

        provider_status = self._gateway.get_provider_status()
        if not provider_status["primary_configured"]:
            raise ExternalServicePermanentError(
                f"Primary LLM provider '{provider_status['primary_provider']}' is not configured"
            )
        if self._readiness_manager is not None:
            ai_state = await self._readiness_manager.wait_briefly_if_initializing(
                self._settings.ai_readiness_wait_seconds
            )
            if ai_state == AIRuntimeState.INITIALIZING:
                raise AIRuntimeNotReadyError()
            if ai_state == AIRuntimeState.UNAVAILABLE:
                raise ExternalServicePermanentError(
                    "Primary and fallback LLM providers are currently unavailable"
                )

        conv: Conversation | None = None
        if payload.conversation_id is not None:
            conv = await self._conv_repo.get_by_id_for_owner(
                conversation_id=payload.conversation_id,
                owner_user_id=user.id,
            )
            if conv is None:
                raise NotFoundError("Conversation not found")
            if conv.status != ConversationStatus.ACTIVE.value:
                raise ValidationAppError("Cannot send new messages to an archived conversation.")
            await self._approval_service.expire_overdue_requests(owner_user_id=user.id)
            active_approval = await self._conv_repo.get_active_approval_for_conversation(
                conversation_id=conv.id,
                owner_user_id=user.id,
            )
            if active_approval is not None:
                raise ConflictError(
                    "This conversation has a pending approval request. "
                    "Approve, reject, or cancel it before starting a new turn."
                )

        run_id_pre = uuid.uuid4()
        thread_id = conv.thread_id if conv is not None else f"run-{run_id_pre}"
        default_budget_s = float(self._settings.agent_max_execution_seconds)
        research_budget_s = float(
            max(
                self._settings.agent_max_execution_seconds,
                self._settings.research_max_execution_seconds,
            )
        )
        allow_research_extension = bool(
            self._settings.research_enabled and research_budget_s > default_budget_s
        )

        async with acquire_thread_execution_lock(
            thread_id=thread_id,
            redis_manager=self._redis_manager,
            ttl_seconds=max(60, int(default_budget_s) + 30),
            operation_timeout_seconds=self._settings.redis_operation_timeout_seconds,
            key_prefix=self._settings.redis_key_prefix,
        ) as lock_guard:
            request_id = correlation_id_ctx.get()
            run = AgentRun(
                id=run_id_pre,
                owner_user_id=user.id,
                conversation_id=conv.id if conv is not None else None,
                request_id=request_id,
                trace_id=request_id or str(run_id_pre),
                workflow_name=WORKFLOW_NAME,
                execution_status=AgentRunStatus.RUNNING.value,
                requested_model=self._settings.llm_primary_model,
            )
            await self._repo.create_run(run)
            await lock_guard.ensure_held()
            await self._db.commit()

            run_id_str = str(run.id)
            tracer = self._tracer
            agent_span_cm = (
                tracer.start_span(
                    "agent.run",
                    kind=SpanKind.AGENT_RUN,
                    trace_id=request_id or run_id_str,
                    agent_run_id=run_id_str,
                    user_id=str(user.id),
                    conversation_id=str(conv.id) if conv is not None else None,
                    thread_id=thread_id,
                    attributes={
                        "workflow_name": WORKFLOW_NAME,
                        "requested_model": self._settings.llm_primary_model,
                    },
                )
                if tracer is not None
                else nullcontext()
            )
            agent_span_scope = agent_span_cm.__enter__()
            _agent_span_exc: tuple[Any, Any, Any] = (None, None, None)
            try:
                if self._settings.app_env != "test" and not is_litellm_loaded():
                    prewarm_models = [self._settings.llm_primary_model]
                    if self._settings.llm_fallback_enabled and self._settings.llm_fallback_model:
                        prewarm_models.append(self._settings.llm_fallback_model)
                    await asyncio.to_thread(prewarm_litellm_runtime, model_ids=prewarm_models)
                started = time.monotonic()
                finalization_reserve_s = min(4.0, default_budget_s * 0.1)
                workflow_deadline = started + max(2.0, default_budget_s - finalization_reserve_s)
                deadline_box: dict[str, float] = {"hard_deadline": started + default_budget_s}
                rate_limit_box: dict[str, Exception | None] = {"exc": None}

                async def _on_research_routed(new_hard_deadline: float) -> None:
                    clamped_hard = min(started + research_budget_s, float(new_hard_deadline))
                    deadline_box["hard_deadline"] = max(deadline_box["hard_deadline"], clamped_hard)
                    rem_secs = int(deadline_box["hard_deadline"] - time.monotonic())
                    rem_lock_ttl = max(60, rem_secs + 30)
                    await lock_guard.renew(rem_lock_ttl)
                    if self._redis_manager is not None:
                        try:
                            limiter = RedisRateLimiter(
                                redis_manager=self._redis_manager,
                                settings=self._settings,
                            )
                            await limiter.check_limit(
                                policy_group="research_run",
                                subject_key=str(user.id),
                                limit=self._settings.rate_limit_research_per_window,
                            )
                        except (RateLimitExceededError, RateLimiterUnavailableError) as rl_exc:
                            rate_limit_box["exc"] = rl_exc
                            raise ValidationAppError(rl_exc.message) from rl_exc

                initial_state: AgentState = {
                    "messages": [],
                    "request_id": request_id,
                    "run_id": run_id_str,
                    "user_id": str(user.id),
                    "user_role": user.role.value,
                    "user_input": cleaned,
                    "conversation_id": str(conv.id) if conv is not None else None,
                    "thread_id": thread_id,
                    "context_max_messages": self._settings.conversation_max_context_messages,
                    "context_max_chars": self._settings.conversation_max_context_chars,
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
                    "limit_reached": False,
                    "error": None,
                    "error_category": None,
                    "step_count": 0,
                    "tool_call_count": 0,
                    "token_usage": {
                        "input_tokens": None,
                        "output_tokens": None,
                        "total_tokens": None,
                    },
                    "max_steps": self._settings.agent_max_steps,
                    "max_tool_calls": self._settings.agent_max_tool_calls,
                    "max_tool_result_chars": self._settings.agent_max_tool_result_chars,
                    "max_input_chars": self._settings.agent_max_input_chars,
                    "deadline_monotonic": workflow_deadline,
                    "workflow_started_monotonic": started,
                    "allow_research_deadline_extension": allow_research_extension,
                    "guardrail_action": GuardrailAction.ALLOWED.value,
                    "guardrail_reason_code": None,
                    "guardrail_policy_id": None,
                    "output_redacted_count": 0,
                    "knowledge_query": None,
                    "knowledge_rewrites_used": 0,
                    "retrieval_mode": None,
                    "retrieval_duration_ms": None,
                    "retrieved_candidate_count": None,
                    "evidence_items": [],
                    "has_accessible_documents": None,
                    "documents_processing_count": 0,
                    "evidence_sufficient": False,
                    "answer_status": None,
                    "citation_ids": [],
                    "citations": [],
                    "generation_duration_ms": None,
                    "citation_correction_used": False,
                    "knowledge_status": None,
                    "operations_status": None,
                    "business_references": [],
                    "proposed_action": None,
                    "proposal_error": None,
                    "approval_request_id": None,
                    "approval_decision": None,
                    "approval_valid": False,
                    "execution_outcome": None,
                    "pending_approval": None,
                    "research_objective": None,
                    "research_plan": None,
                    "research_questions": [],
                    "pending_search_queries": [],
                    "pending_search_results_batch": [],
                    "executed_search_queries": [],
                    "research_iteration": 0,
                    "search_attempt_count": 0,
                    "successful_search_count": 0,
                    "failed_search_count": 0,
                    "search_retried_count": 0,
                    "duplicate_source_count": 0,
                    "research_sources": [],
                    "evidence_coverage": None,
                    "unanswered_questions": [],
                    "should_continue_research": False,
                    "research_requires_new_search": True,
                    "prior_report_context": None,
                    "prior_report_sources": [],
                    "prior_research_report_id": None,
                    "research_status": None,
                    "research_report_id": None,
                    "research_report": None,
                    "research_citation_correction_used": False,
                    "research_planning_duration_ms": None,
                    "research_duration_ms": None,
                    "search_duration_ms": None,
                    "estimated_search_credits": 0.0,
                    "research_stages_completed": [],
                }

                try:
                    await self._assert_active_authorized_user(user.id, expected_role=user.role)
                except AuthorizationError as auth_exc:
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
                        safe_error_category=auth_exc.error_code,
                        tool_summaries=[],
                        estimated_cost_usd=self._compute_run_cost_usd(run_id_str=run_id_str),
                    )
                    await SecurityAuditService(db=self._db).record_event(
                        event_category="account_security",
                        severity=SecuritySeverity.HIGH,
                        policy_id="sec.agent.deactivated_user",
                        reason_code=auth_exc.error_code,
                        action_outcome="blocked",
                        user_id=user.id,
                        agent_run_id=run.id,
                        route_path="/api/v1/agents/run",
                        duration_ms=duration_ms,
                    )
                    await self._db.commit()
                    raise

                graph = self._compile_graph(on_research_routed=_on_research_routed)
                final_state: dict[str, Any] = {}
                semaphore = _get_agent_semaphore(self._settings.agent_max_concurrent_runs)
                invoke_config: dict[str, Any] = {
                    "recursion_limit": max(36, self._settings.agent_max_steps * 2 + 8),
                }
                if self._checkpointer is not None:
                    invoke_config["configurable"] = {"thread_id": thread_id}

                async def _invoke_bounded() -> dict[str, Any]:
                    async with semaphore:
                        wf_ctx = (
                            tracer.start_span(
                                "langgraph.workflow",
                                kind=SpanKind.WORKFLOW,
                                agent_run_id=run_id_str,
                                user_id=str(user.id),
                                conversation_id=str(conv.id) if conv is not None else None,
                                thread_id=thread_id,
                                attributes={"workflow_name": WORKFLOW_NAME},
                            )
                            if tracer is not None
                            else nullcontext()
                        )
                        with wf_ctx:
                            result = await graph.ainvoke(initial_state, config=invoke_config)
                            return cast(dict[str, Any], result)

                graph_task = asyncio.create_task(_invoke_bounded())
                try:
                    while True:
                        remaining_s = deadline_box["hard_deadline"] - time.monotonic()
                        if remaining_s <= 0:
                            graph_task.cancel()
                            await asyncio.wait({graph_task}, timeout=1.0)
                            raise TimeoutError("Agent workflow execution timed out")
                        done, _ = await asyncio.wait({graph_task}, timeout=remaining_s)
                        if graph_task in done:
                            final_state = graph_task.result()
                            break
                except TimeoutError as exc:
                    duration_ms = int((time.monotonic() - started) * 1000)
                    if not self._db.is_active:
                        await self._db.rollback()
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
                        estimated_cost_usd=self._compute_run_cost_usd(run_id_str=run_id_str),
                    )
                    await SecurityAuditService(db=self._db).record_event(
                        event_category="execution_timeout",
                        severity=SecuritySeverity.HIGH,
                        policy_id="sec.execution_budget",
                        reason_code="execution_timeout",
                        action_outcome="blocked",
                        user_id=user.id,
                        agent_run_id=run.id,
                        route_path="/api/v1/agents/run",
                        duration_ms=duration_ms,
                    )
                    await self._db.commit()
                    logger.warning(
                        "Agent workflow timed out",
                        extra={"run_id": run_id_str, "duration_ms": duration_ms},
                    )
                    raise ExternalServiceError("Agent workflow execution timed out") from exc
                except (PoolTimeout, PsycopgOperationalError) as exc:
                    if not graph_task.done():
                        graph_task.cancel()
                        await asyncio.wait({graph_task}, timeout=1.0)
                    duration_ms = int((time.monotonic() - started) * 1000)
                    if not self._db.is_active:
                        await self._db.rollback()
                    err_cat = (
                        "checkpoint_pool_timeout"
                        if isinstance(exc, PoolTimeout)
                        else "checkpoint_storage_unavailable"
                    )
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
                        safe_error_category=err_cat,
                        tool_summaries=[],
                        estimated_cost_usd=self._compute_run_cost_usd(run_id_str=run_id_str),
                    )
                    await SecurityAuditService(db=self._db).record_event(
                        event_category="checkpoint_storage",
                        severity=SecuritySeverity.HIGH,
                        policy_id="sec.checkpoint_pool",
                        reason_code=err_cat,
                        action_outcome="blocked",
                        user_id=user.id,
                        agent_run_id=run.id,
                        route_path="/api/v1/agents/run",
                        duration_ms=duration_ms,
                    )
                    await self._db.commit()
                    pool_stats = (
                        self._checkpoint_manager.get_pool_stats()
                        if self._checkpoint_manager is not None
                        else {}
                    )
                    logger.warning(
                        "Checkpoint storage acquisition failed cleanly",
                        extra={
                            "run_id": run_id_str,
                            "error_category": err_cat,
                            "pool_stats": pool_stats,
                        },
                    )
                    raise ExternalServiceError(
                        "Conversation checkpoint storage is temporarily busy. "
                        "Please try again in a moment.",
                        status_code=503,
                        error_code=err_cat,
                    ) from exc
                except asyncio.CancelledError:
                    if not graph_task.done():
                        graph_task.cancel()
                        await asyncio.wait({graph_task}, timeout=1.0)
                    duration_ms = int((time.monotonic() - started) * 1000)
                    await asyncio.shield(
                        self._finalize_cancelled_run(run=run, duration_ms=duration_ms)
                    )
                    raise
                except Exception as exc:
                    if not graph_task.done():
                        graph_task.cancel()
                        await asyncio.wait({graph_task}, timeout=1.0)
                    duration_ms = int((time.monotonic() - started) * 1000)
                    if not self._db.is_active:
                        await self._db.rollback()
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
                        estimated_cost_usd=self._compute_run_cost_usd(run_id_str=run_id_str),
                    )
                    await self._db.commit()
                    logger.exception(
                        "Unexpected agent workflow error",
                        extra={"run_id": run_id_str, "error_type": type(exc).__name__},
                    )
                    raise ExternalServiceError("Unable to complete agent workflow") from exc

                duration_ms = int((time.monotonic() - started) * 1000)
                usage_dict = final_state.get("token_usage") or {}
                in_tok = usage_dict.get("input_tokens")
                out_tok = usage_dict.get("output_tokens")
                tot_tok = usage_dict.get("total_tokens")
                tool_summaries_raw = list(final_state.get("tool_summaries") or [])
                error_category = final_state.get("error_category")
                has_error = bool(final_state.get("error"))
                limit_reached = bool(final_state.get("limit_reached"))
                has_interrupt = bool(final_state.get("__interrupt__")) or bool(
                    final_state.get("pending_approval")
                )
                post_run_auth_error: AuthorizationError | None = None
                try:
                    await self._assert_active_authorized_user(user.id, expected_role=user.role)
                except AuthorizationError as auth_exc:
                    post_run_auth_error = auth_exc
                    if not has_error:
                        has_error = True
                        error_category = auth_exc.error_code
                        final_state["error"] = auth_exc.message
                        final_state["error_category"] = auth_exc.error_code
                        has_interrupt = False

                if has_error or limit_reached:
                    execution_status = AgentRunStatus.FAILED.value
                elif has_interrupt:
                    execution_status = AgentRunStatus.AWAITING_APPROVAL.value
                else:
                    execution_status = AgentRunStatus.COMPLETED.value

                detected_intent = final_state.get("intent")
                is_knowledge = detected_intent == IntentType.KNOWLEDGE.value
                is_operations = detected_intent == IntentType.OPERATIONS.value
                is_research = detected_intent == IntentType.RESEARCH.value
                citations_raw = list(final_state.get("citations") or [])
                evidence_raw = list(final_state.get("evidence_items") or [])
                business_refs_raw = list(final_state.get("business_references") or [])
                answer_status = final_state.get("answer_status")
                operations_status = final_state.get("operations_status")
                retrieval_mode = final_state.get("retrieval_mode")
                retrieval_duration_ms = final_state.get("retrieval_duration_ms")
                retrieved_candidate_count = final_state.get("retrieved_candidate_count")
                generation_duration_ms = final_state.get("generation_duration_ms")
                approval_id_raw = final_state.get("approval_request_id")
                approval_uuid = uuid.UUID(str(approval_id_raw)) if approval_id_raw else None

                res_report_id_raw = final_state.get("research_report_id")
                res_report_uuid = (
                    uuid.UUID(str(res_report_id_raw)) if is_research and res_report_id_raw else None
                )
                res_status = final_state.get("research_status") if is_research else None
                res_report_dict = (
                    dict(final_state.get("research_report") or {})
                    if is_research and final_state.get("research_report")
                    else None
                )
                res_sources_raw = (
                    list(final_state.get("research_sources") or []) if is_research else []
                )
                res_citations_count = (
                    len(list((res_report_dict or {}).get("citations") or []))
                    if is_research and res_report_dict is not None
                    else (0 if is_research else None)
                )
                res_search_attempts = (
                    int(final_state.get("search_attempt_count") or 0) if is_research else None
                )
                res_succ_searches = (
                    int(final_state.get("successful_search_count") or 0) if is_research else None
                )
                res_fail_searches = (
                    int(final_state.get("failed_search_count") or 0) if is_research else None
                )
                res_iterations = (
                    int(final_state.get("research_iteration") or 0) if is_research else None
                )
                res_source_count = len(res_sources_raw) if is_research else None
                res_credits = (
                    float(final_state.get("estimated_search_credits") or 0.0)
                    if is_research
                    else None
                )
                res_search_ms = (
                    int(final_state.get("search_duration_ms") or 0) if is_research else None
                )
                res_total_ms = (
                    int(final_state.get("research_duration_ms") or duration_ms)
                    if is_research
                    else None
                )
                res_stages = (
                    list(final_state.get("research_stages_completed") or []) if is_research else []
                )
                guardrail_action = str(
                    final_state.get("guardrail_action") or GuardrailAction.ALLOWED.value
                )
                guardrail_reason_code = final_state.get("guardrail_reason_code")
                guardrail_policy_id = final_state.get("guardrail_policy_id")
                output_redacted_count = int(final_state.get("output_redacted_count") or 0)

                if not self._db.is_active:
                    await self._db.rollback()

                await self._repo.finish_run(
                    run,
                    execution_status=execution_status,
                    detected_intent=detected_intent,
                    actual_provider=final_state.get("provider_used"),
                    actual_model=final_state.get("model_used"),
                    fallback_used=bool(final_state.get("fallback_used", False)),
                    input_tokens=int(in_tok) if in_tok is not None else None,
                    output_tokens=int(out_tok) if out_tok is not None else None,
                    total_tokens=int(tot_tok) if tot_tok is not None else None,
                    duration_ms=duration_ms,
                    safe_error_category=str(error_category) if error_category else None,
                    tool_summaries=tool_summaries_raw,
                    retrieval_mode=str(retrieval_mode) if is_knowledge and retrieval_mode else None,
                    retrieval_duration_ms=(
                        int(retrieval_duration_ms)
                        if is_knowledge and retrieval_duration_ms is not None
                        else None
                    ),
                    retrieved_candidate_count=(
                        int(retrieved_candidate_count)
                        if is_knowledge and retrieved_candidate_count is not None
                        else None
                    ),
                    selected_evidence_count=len(evidence_raw) if is_knowledge else None,
                    citation_count=len(citations_raw) if is_knowledge else None,
                    answer_status=str(answer_status) if is_knowledge and answer_status else None,
                    generation_duration_ms=(
                        int(generation_duration_ms)
                        if (is_knowledge or is_research) and generation_duration_ms is not None
                        else None
                    ),
                    operations_status=(
                        str(operations_status) if is_operations and operations_status else None
                    ),
                    business_reference_count=len(business_refs_raw) if is_operations else None,
                    approval_request_id=approval_uuid,
                    research_report_id=res_report_uuid,
                    research_status=str(res_status) if res_status else None,
                    search_attempt_count=res_search_attempts,
                    successful_search_count=res_succ_searches,
                    failed_search_count=res_fail_searches,
                    research_iteration_count=res_iterations,
                    research_source_count=res_source_count,
                    research_citation_count=res_citations_count,
                    estimated_search_credits=res_credits,
                    search_duration_ms=res_search_ms,
                    guardrail_action=guardrail_action,
                    guardrail_reason_code=(
                        str(guardrail_reason_code) if guardrail_reason_code else None
                    ),
                    output_redacted_count=output_redacted_count,
                    estimated_cost_usd=self._compute_run_cost_usd(run_id_str=run_id_str),
                )

                audit_svc = SecurityAuditService(db=self._db)
                if post_run_auth_error is not None or error_category in (
                    "user_account_inactive",
                    "password_change_required",
                    "role_authorization_changed",
                ):
                    await audit_svc.record_event(
                        event_category="account_security",
                        severity=SecuritySeverity.HIGH,
                        policy_id="sec.agent.deactivated_user",
                        reason_code=str(error_category or "user_account_inactive"),
                        action_outcome="blocked",
                        user_id=user.id,
                        agent_run_id=run.id,
                        route_path="/api/v1/agents/run",
                        duration_ms=duration_ms,
                    )
                if guardrail_action in (
                    GuardrailAction.BLOCKED.value,
                    GuardrailAction.REQUIRES_REVIEW.value,
                ):
                    await audit_svc.record_event(
                        event_category=(
                            "prompt_injection"
                            if "injection" in str(guardrail_reason_code or "")
                            else "input_guardrail"
                        ),
                        severity=SecuritySeverity.HIGH,
                        policy_id=str(guardrail_policy_id or "sec.input_guardrail"),
                        reason_code=str(guardrail_reason_code or "guardrail_blocked"),
                        action_outcome=guardrail_action,
                        user_id=user.id,
                        agent_run_id=run.id,
                        route_path="/api/v1/agents/run",
                        duration_ms=duration_ms,
                    )
                if output_redacted_count > 0:
                    await audit_svc.record_event(
                        event_category="output_redaction",
                        severity=SecuritySeverity.MEDIUM,
                        policy_id="sec.output_guardrail",
                        reason_code="sensitive_output_redacted",
                        action_outcome="sanitized",
                        user_id=user.id,
                        agent_run_id=run.id,
                        route_path="/api/v1/agents/run",
                        duration_ms=duration_ms,
                    )

                pending_summary_obj: PendingApprovalSummary | None = None
                raw_pending = final_state.get("pending_approval")
                if isinstance(raw_pending, dict):
                    pending_summary_obj = PendingApprovalSummary.model_validate(raw_pending)

                validated_citations = [
                    CitationReference.model_validate(item) for item in citations_raw
                ]
                validated_refs = [
                    BusinessRecordReference.model_validate(item) for item in business_refs_raw
                ]
                validated_res_sources = [
                    NormalizedResearchSource.model_validate(item) for item in res_sources_raw
                ]
                final_text = str(final_state.get("final_response") or "")

                if conv is not None and not has_error:
                    if conv.title == "New Conversation":
                        conv.title = derive_conversation_title(cleaned)
                    await self._conv_repo.append_message(
                        conversation=conv,
                        role=ConversationMessageRole.USER,
                        content=cleaned,
                        agent_run_id=run.id,
                        display_metadata={"request_id": request_id},
                    )
                    await self._conv_repo.append_message(
                        conversation=conv,
                        role=ConversationMessageRole.ASSISTANT,
                        content=final_text,
                        agent_run_id=run.id,
                        display_metadata={
                            "detected_intent": detected_intent,
                            "execution_status": execution_status,
                            "answer_status": answer_status if is_knowledge else None,
                            "operations_status": operations_status if is_operations else None,
                            "citation_count": len(validated_citations) if is_knowledge else 0,
                            "business_reference_count": len(validated_refs) if is_operations else 0,
                            "pending_approval_id": (
                                str(pending_summary_obj.id) if pending_summary_obj else None
                            ),
                            "research_report_id": str(res_report_uuid) if res_report_uuid else None,
                            "research_status": str(res_status) if res_status else None,
                            "research_source_count": (
                                len(validated_res_sources) if is_research else 0
                            ),
                        },
                    )

                await lock_guard.ensure_held()
                await self._db.commit()

                if has_error:
                    if rate_limit_box["exc"] is not None:
                        raise rate_limit_box["exc"]
                    if post_run_auth_error is not None:
                        raise post_run_auth_error
                    safe_error = str(final_state.get("error") or "Agent execution failed")
                    if error_category in (
                        "user_account_inactive",
                        "password_change_required",
                        "role_authorization_changed",
                    ):
                        raise AuthorizationError(safe_error, error_code=str(error_category))
                    if error_category in (
                        "direct_prompt_injection_detected",
                        "input_secret_detected",
                        "guardrail_blocked",
                        "repeated_token_attack_detected",
                    ):
                        raise SecurityGuardrailError(
                            safe_error,
                            reason_code=str(
                                guardrail_reason_code or error_category or "guardrail_blocked"
                            ),
                            policy_id=str(guardrail_policy_id or "sec.input_guardrail"),
                        )
                    if error_category in (
                        "validation_error",
                        "input_too_long",
                        "sensitive_search_query",
                    ):
                        raise ValidationAppError(safe_error)
                    raise ExternalServiceError(safe_error)

                logger.info(
                    "Agent workflow finished",
                    extra={
                        "run_id": run_id_str,
                        "conversation_id": str(conv.id) if conv else None,
                        "workflow_name": WORKFLOW_NAME,
                        "execution_status": execution_status,
                        "intent": detected_intent,
                        "answer_status": answer_status,
                        "operations_status": operations_status,
                        "research_status": res_status,
                        "research_source_count": res_source_count,
                        "search_attempt_count": res_search_attempts,
                        "requires_approval": has_interrupt,
                        "provider": final_state.get("provider_used"),
                        "model": final_state.get("model_used"),
                        "fallback_used": bool(final_state.get("fallback_used", False)),
                        "total_tokens": tot_tok,
                        "duration_ms": duration_ms,
                    },
                )

                allowed_ops_statuses = {s.value for s in OperationsStatus}
                allowed_res_statuses = {s.value for s in ResearchReportStatus}
                return AgentRunResponse(
                    run_id=run.id,
                    conversation_id=conv.id if conv is not None else None,
                    final_response=final_text,
                    detected_intent=str(detected_intent or IntentType.GENERAL.value),
                    intent_confidence=final_state.get("intent_confidence"),
                    execution_status=execution_status,
                    actual_provider=final_state.get("provider_used"),
                    actual_model=final_state.get("model_used"),
                    fallback_used=bool(final_state.get("fallback_used", False)),
                    tool_executions=[
                        ToolExecutionSummary.model_validate(item) for item in tool_summaries_raw
                    ],
                    token_usage=TokenUsageSummary(
                        input_tokens=int(in_tok) if in_tok is not None else None,
                        output_tokens=int(out_tok) if out_tok is not None else None,
                        total_tokens=int(tot_tok) if tot_tok is not None else None,
                    ),
                    duration_ms=duration_ms,
                    answer_status=(
                        cast(
                            Literal["answered", "partial_answer", "insufficient_evidence"],
                            str(answer_status),
                        )
                        if is_knowledge
                        and answer_status in ("answered", "partial_answer", "insufficient_evidence")
                        else None
                    ),
                    citations=validated_citations if is_knowledge else [],
                    retrieval_mode=(
                        cast(Literal["hybrid", "vector", "keyword"], str(retrieval_mode))
                        if is_knowledge and retrieval_mode in ("hybrid", "vector", "keyword")
                        else None
                    ),
                    retrieved_chunk_count=len(evidence_raw) if is_knowledge else None,
                    retrieval_duration_ms=(
                        int(retrieval_duration_ms)
                        if is_knowledge and retrieval_duration_ms is not None
                        else None
                    ),
                    generation_duration_ms=(
                        int(generation_duration_ms)
                        if (is_knowledge or is_research) and generation_duration_ms is not None
                        else None
                    ),
                    operations_status=(
                        cast(Any, str(operations_status))
                        if is_operations and operations_status in allowed_ops_statuses
                        else None
                    ),
                    business_references=validated_refs if is_operations else [],
                    requires_approval=has_interrupt,
                    pending_approval=pending_summary_obj,
                    research_report_id=res_report_uuid,
                    research_status=(
                        cast(
                            Literal["completed", "partial", "insufficient_evidence", "failed"],
                            str(res_status),
                        )
                        if is_research and res_status in allowed_res_statuses
                        else None
                    ),
                    research_report=res_report_dict,
                    research_sources=validated_res_sources,
                    research_source_count=res_source_count,
                    research_citation_count=res_citations_count,
                    research_search_attempt_count=res_search_attempts,
                    research_iteration_count=res_iterations,
                    research_duration_ms=res_total_ms,
                    estimated_search_credits=res_credits,
                    research_stages_completed=res_stages,
                    guardrail_action=guardrail_action,
                    guardrail_reason_code=(
                        str(guardrail_reason_code) if guardrail_reason_code else None
                    ),
                    output_redacted_count=output_redacted_count,
                    estimated_cost_usd=self._compute_run_cost_usd(run_id_str=run_id_str),
                )
            except BaseException as exc:
                _agent_span_exc = (type(exc), exc, exc.__traceback__)
                raise
            finally:
                if agent_span_scope is not None and _agent_span_exc[0] is None:
                    agent_span_scope.set_attribute("execution_status", execution_status)
                    agent_span_scope.set_attribute("detected_intent", detected_intent)
                    agent_span_scope.set_attribute(
                        "actual_provider", final_state.get("provider_used")
                    )
                    agent_span_scope.set_attribute("actual_model", final_state.get("model_used"))
                    agent_span_scope.set_attribute(
                        "fallback_used", bool(final_state.get("fallback_used", False))
                    )
                    agent_span_scope.set_attribute("requires_approval", has_interrupt)
                    if in_tok is not None:
                        agent_span_scope.set_attribute("input_tokens", int(in_tok))
                    if out_tok is not None:
                        agent_span_scope.set_attribute("output_tokens", int(out_tok))
                    if tot_tok is not None:
                        agent_span_scope.set_attribute("total_tokens", int(tot_tok))
                agent_span_cm.__exit__(*_agent_span_exc)

    async def _resume_or_fallback(
        self,
        *,
        thread_id: str,
        approval_id: uuid.UUID,
        resume_payload: dict[str, Any],
        actor_user_id: uuid.UUID | None,
    ) -> tuple[str, str, int]:
        """Resume LangGraph interrupt via Command(resume=...) or run deterministic fallback."""
        has_checkpoint = False
        try:
            if self._checkpointer is not None:
                tuple_res = await self._checkpointer.aget_tuple(
                    {"configurable": {"thread_id": thread_id}}
                )
                has_checkpoint = tuple_res is not None
        except (TimeoutError, PoolTimeout, PsycopgOperationalError) as exc:
            logger.warning(
                "Checkpointer lookup timed out during approval resumption",
                extra={"approval_id": str(approval_id), "error_type": type(exc).__name__},
            )
            has_checkpoint = False

        if self._checkpointer is not None and has_checkpoint:
            graph = self._compile_graph()
            semaphore = _get_agent_semaphore(self._settings.agent_max_concurrent_runs)
            config: dict[str, Any] = {
                "configurable": {"thread_id": thread_id},
                "recursion_limit": self._settings.agent_max_steps * 2 + 4,
            }
            try:
                async with semaphore:
                    resumed_state = cast(
                        dict[str, Any],
                        await asyncio.wait_for(
                            graph.ainvoke(Command(resume=resume_payload), config=config),
                            timeout=float(self._settings.agent_max_execution_seconds),
                        ),
                    )
                text = str(
                    resumed_state.get("final_response") or "Approval decision processed cleanly."
                )
                outcome_status = str(resumed_state.get("operations_status") or "completed")
                ref_count = len(list(resumed_state.get("business_references") or []))
                return text, outcome_status, ref_count
            except (TimeoutError, PoolTimeout, PsycopgOperationalError, Exception) as exc:
                # Re-read DB: if mutation already committed before graph checkpoint completion
                # failed, committed business results remain authoritative.
                await self._db.rollback()
                fresh = await self._approval_repo.get_by_id(approval_id=approval_id)
                if fresh is not None and fresh.status == ApprovalStatus.EXECUTED.value:
                    ref_id = (fresh.execution_result_summary or {}).get("reference_id") or ""
                    logger.warning(
                        "LangGraph checkpoint completion failed after authoritative DB commit",
                        extra={"approval_id": str(approval_id), "error_type": type(exc).__name__},
                    )
                    return (
                        f"Approved action executed: Reference {ref_id or fresh.id} was committed.",
                        "approved_executed",
                        1 if ref_id else 0,
                    )
                if fresh is not None and fresh.status in {
                    ApprovalStatus.REJECTED.value,
                    ApprovalStatus.CANCELLED.value,
                    ApprovalStatus.EXPIRED.value,
                }:
                    return (
                        f"Approval request {approval_id} recorded as '{fresh.status}'.",
                        fresh.status,
                        0,
                    )
                if isinstance(exc, (TimeoutError, PoolTimeout, PsycopgOperationalError)):
                    logger.warning(
                        "Approval resumption timed out; state pending reconciliation",
                        extra={"approval_id": str(approval_id), "error_type": type(exc).__name__},
                    )
                    return (
                        f"Approval decision for {approval_id} was recorded, and execution is "
                        "pending reconciliation. Do not submit a duplicate action; an "
                        "administrator can run recovery or refresh the status.",
                        "pending_reconciliation",
                        0,
                    )
                raise

        decision = str(resume_payload.get("decision") or "").lower()
        if decision == "approve":
            ok, msg, _, refs = await self._approval_service.execute_approved_action_atomic(
                approval_id=approval_id,
                actor_user_id=actor_user_id,
                is_recovery=bool(resume_payload.get("recovery", False)),
            )
            return msg, ("approved_executed" if ok else "approval_failed"), len(refs)
        if decision == "reject":
            reason = str(resume_payload.get("reason") or "").strip()
            note = f" Reason: {reason}" if reason else ""
            return (
                f"Administrator rejected approval request {approval_id}.{note} "
                "No business record was created or modified.",
                "rejected",
                0,
            )
        if decision == "cancel":
            reason = str(resume_payload.get("reason") or "").strip()
            note = f" Reason: {reason}" if reason else ""
            return (
                f"Approval request {approval_id} was cancelled by the requester.{note} "
                "No business record was created or modified.",
                "cancelled",
                0,
            )
        return (
            f"Approval request {approval_id} resolved in status '{decision}'.",
            "approval_failed",
            0,
        )

    def _approval_span(
        self,
        *,
        name: str,
        req: Any,
        actor: User,
        decision: str,
    ) -> Any:
        if self._tracer is None:
            return nullcontext()
        return self._tracer.start_span(
            name,
            kind=SpanKind.APPROVAL_EVENT,
            agent_run_id=str(req.agent_run_id) if req.agent_run_id else None,
            user_id=str(actor.id),
            conversation_id=str(req.conversation_id) if req.conversation_id else None,
            thread_id=req.thread_id,
            approval_id=str(req.id),
            attributes={
                "approval_id": str(req.id),
                "action_type": req.action_type,
                "decision": decision,
                "actor_role": actor.role.value,
            },
        )

    async def decide_approval(
        self,
        *,
        approval_id: uuid.UUID,
        actor: User,
        decision: Literal["approve", "reject"],
        reason: str | None = None,
    ) -> ApprovalDecisionResponse:
        """Apply an admin approve/reject decision under thread lock and resume LangGraph."""
        req = await self._approval_repo.get_by_id(approval_id=approval_id)
        if req is None:
            raise NotFoundError("Approval request not found")

        with self._approval_span(
            name=f"approval.{decision}",
            req=req,
            actor=actor,
            decision=decision,
        ) as span_scope:
            async with acquire_thread_execution_lock(
                thread_id=req.thread_id,
                redis_manager=self._redis_manager,
                ttl_seconds=max(60, self._settings.agent_max_execution_seconds + 30),
                operation_timeout_seconds=self._settings.redis_operation_timeout_seconds,
                key_prefix=self._settings.redis_key_prefix,
            ):
                updated_req = await self._approval_service.prepare_admin_decision(
                    approval_id=approval_id,
                    actor=actor,
                    decision=decision,
                    reason=reason,
                )
                await self._assert_active_authorized_user(
                    actor.id,
                    expected_role=UserRole.ADMIN,
                    label="Administrator",
                )
                text, outcome_status, ref_count = await self._resume_or_fallback(
                    thread_id=updated_req.thread_id,
                    approval_id=updated_req.id,
                    resume_payload={
                        "decision": decision,
                        "actor_user_id": str(actor.id),
                        "actor_role": actor.role.value,
                        "reason": reason or "",
                    },
                    actor_user_id=actor.id,
                )
                result = await self._approval_service.finalize_post_decision_records(
                    approval_id=updated_req.id,
                    resumed_message=text,
                    outcome_status=outcome_status,
                    ref_count=ref_count,
                )
                if span_scope is not None:
                    span_scope.set_attribute("execution_outcome", result.execution_outcome)
                return result

    async def cancel_approval(
        self,
        *,
        approval_id: uuid.UUID,
        actor: User,
        reason: str | None = None,
    ) -> ApprovalDecisionResponse:
        """Allow owner to cancel a pending approval and close the interrupted thread cleanly."""
        req = await self._approval_repo.get_by_id(approval_id=approval_id)
        if req is None:
            raise NotFoundError("Approval request not found")

        with self._approval_span(
            name="approval.cancel",
            req=req,
            actor=actor,
            decision="cancel",
        ) as span_scope:
            async with acquire_thread_execution_lock(
                thread_id=req.thread_id,
                redis_manager=self._redis_manager,
                ttl_seconds=max(60, self._settings.agent_max_execution_seconds + 30),
                operation_timeout_seconds=self._settings.redis_operation_timeout_seconds,
                key_prefix=self._settings.redis_key_prefix,
            ):
                cancelled_req = await self._approval_service.prepare_owner_cancellation(
                    approval_id=approval_id,
                    actor=actor,
                    reason=reason,
                )
                await self._assert_active_authorized_user(
                    actor.id,
                    expected_role=actor.role,
                    label="Requesting user",
                )
                text, outcome_status, ref_count = await self._resume_or_fallback(
                    thread_id=cancelled_req.thread_id,
                    approval_id=cancelled_req.id,
                    resume_payload={
                        "decision": "cancel",
                        "actor_user_id": str(actor.id),
                        "actor_role": actor.role.value,
                        "reason": reason or "",
                    },
                    actor_user_id=actor.id,
                )
                result = await self._approval_service.finalize_post_decision_records(
                    approval_id=cancelled_req.id,
                    resumed_message=text,
                    outcome_status=outcome_status,
                    ref_count=ref_count,
                )
                if span_scope is not None:
                    span_scope.set_attribute("execution_outcome", result.execution_outcome)
                return result

    async def recover_approval(
        self,
        *,
        approval_id: uuid.UUID,
        actor: User,
    ) -> ApprovalDecisionResponse:
        """Admin-only idempotent recovery for approvals left in approved/executing/interrupted."""
        if actor.role != UserRole.ADMIN:
            raise AuthorizationError("Only administrators may recover approval workflows.")

        req = await self._approval_repo.get_by_id(approval_id=approval_id)
        if req is None:
            raise NotFoundError("Approval request not found")

        with self._approval_span(
            name="approval.recover",
            req=req,
            actor=actor,
            decision="recover",
        ):
            async with acquire_thread_execution_lock(
                thread_id=req.thread_id,
                redis_manager=self._redis_manager,
                ttl_seconds=max(60, self._settings.agent_max_execution_seconds + 30),
                operation_timeout_seconds=self._settings.redis_operation_timeout_seconds,
                key_prefix=self._settings.redis_key_prefix,
            ):
                await self._assert_active_authorized_user(
                    actor.id,
                    expected_role=UserRole.ADMIN,
                    label="Administrator",
                )
                await self._approval_service.expire_overdue_requests()
                fresh = await self._approval_repo.get_by_id(approval_id=approval_id)
                if fresh is None:
                    raise NotFoundError("Approval request not found")

                if fresh.status in {ApprovalStatus.APPROVED.value, ApprovalStatus.EXECUTING.value}:
                    if fresh.status == ApprovalStatus.APPROVED.value:
                        text, outcome_status, ref_count = await self._resume_or_fallback(
                            thread_id=fresh.thread_id,
                            approval_id=fresh.id,
                            resume_payload={
                                "decision": "approve",
                                "actor_user_id": str(fresh.decided_by_user_id or actor.id),
                                "actor_role": UserRole.ADMIN.value,
                                "reason": fresh.decision_reason or "",
                                "recovery": True,
                            },
                            actor_user_id=fresh.decided_by_user_id or actor.id,
                        )
                    else:
                        exec_fn = self._approval_service.execute_approved_action_atomic
                        ok, text, _, refs = await exec_fn(
                            approval_id=fresh.id,
                            actor_user_id=fresh.decided_by_user_id or actor.id,
                            is_recovery=True,
                        )
                        outcome_status = "approved_executed" if ok else "approval_failed"
                        ref_count = len(refs)
                    return await self._approval_service.finalize_post_decision_records(
                        approval_id=fresh.id,
                        resumed_message=text,
                        outcome_status=outcome_status,
                        ref_count=ref_count,
                    )

                if fresh.status == ApprovalStatus.EXECUTED.value:
                    # Reconcile any interrupted checkpoint idempotently without re-mutating DB.
                    if self._checkpointer is not None:
                        tuple_res = await self._checkpointer.aget_tuple(
                            {"configurable": {"thread_id": fresh.thread_id}}
                        )
                        if tuple_res is not None and tuple_res.pending_writes:
                            try:
                                await self._resume_or_fallback(
                                    thread_id=fresh.thread_id,
                                    approval_id=fresh.id,
                                    resume_payload={
                                        "decision": "approve",
                                        "actor_user_id": str(fresh.decided_by_user_id or actor.id),
                                        "actor_role": UserRole.ADMIN.value,
                                        "reason": fresh.decision_reason or "",
                                        "recovery": True,
                                    },
                                    actor_user_id=fresh.decided_by_user_id or actor.id,
                                )
                            except Exception as exc:
                                logger.warning(
                                    "Checkpoint sync skipped during recovery of executed approval",
                                    extra={
                                        "approval_id": str(fresh.id),
                                        "error_type": type(exc).__name__,
                                    },
                                )
                    ref_id = (fresh.execution_result_summary or {}).get("reference_id") or ""
                    msg = f"Recovered executed approval summary for {fresh.id}" + (
                        f" (reference: {ref_id})." if ref_id else "."
                    )
                    return await self._approval_service.finalize_post_decision_records(
                        approval_id=fresh.id,
                        resumed_message=msg,
                        outcome_status="approved_executed",
                        ref_count=1 if ref_id else 0,
                    )

                if fresh.status == ApprovalStatus.EXPIRED.value:
                    return await self._approval_service.finalize_post_decision_records(
                        approval_id=fresh.id,
                        resumed_message=(
                            f"Approval request {fresh.id} expired without decision. "
                            "No business record was modified."
                        ),
                        outcome_status="expired",
                        ref_count=0,
                    )

                return ApprovalDecisionResponse(
                    approval=self._approval_service.to_read(fresh),
                    resumed_response=None,
                    agent_run_id=fresh.agent_run_id,
                    conversation_id=fresh.conversation_id,
                    execution_outcome=fresh.status,
                )

    def _compute_run_cost_usd(self, *, run_id_str: str) -> Decimal | None:
        """Sum known, non-double-counted attempt costs for an agent run (None if all unknown)."""
        if self._tracer is None:
            return None
        known_costs = [
            event.estimated_cost_usd
            for event in self._tracer.memory_sink.get_llm_events()
            if event.agent_run_id == run_id_str
            and event.counts_toward_totals
            and event.estimated_cost_usd is not None
        ]
        if not known_costs:
            return None
        return Decimal(str(round(sum(known_costs), 8)))

    async def _finalize_cancelled_run(self, *, run: AgentRun, duration_ms: int) -> None:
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
            safe_error_category="request_cancelled",
            tool_summaries=[],
            estimated_cost_usd=self._compute_run_cost_usd(run_id_str=str(run.id)),
        )
        await self._db.commit()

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
