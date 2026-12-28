"""Independently testable LangGraph workflow nodes for Phase 3 orchestration."""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal, cast

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage
from langgraph.types import interrupt

from app.agents.knowledge import (
    INSUFFICIENT_EVIDENCE_MESSAGES,
    build_evidence_items,
    format_evidence_block,
    normalize_retrieval_query,
    sanitize_prompt_delimiters,
    validate_and_resolve_citations,
)
from app.agents.memory import format_recent_turn_context, trim_conversation_messages
from app.agents.operations import validate_operations_outcome, wrap_untrusted_tool_payload
from app.agents.prompts import (
    GENERAL_ASSISTANT_SYSTEM_PROMPT,
    INTENT_CLASSIFIER_PROMPT,
    KNOWLEDGE_ANSWER_PROMPT,
    KNOWLEDGE_CITATION_CORRECTION_PROMPT,
    KNOWLEDGE_QUERY_REWRITE_PROMPT,
    OPERATIONS_AGENT_SYSTEM_PROMPT,
    RESEARCH_CITATION_CORRECTION_PROMPT,
    RESEARCH_COVERAGE_ASSESSMENT_PROMPT,
    RESEARCH_FOLLOWUP_PROMPT,
    RESEARCH_PLANNER_PROMPT,
    RESEARCH_REPORT_PROMPT,
)
from app.agents.research import (
    NormalizedResearchSource,
    ResearchEvidenceAssessment,
    ResearchPlan,
    ResearchReportOutput,
    ResearchReportStatus,
    apply_deterministic_citation_cleanup,
    detect_sensitive_query,
    format_research_evidence_block,
    normalize_and_deduplicate_sources,
    normalize_search_query,
    pack_research_evidence_with_ids,
    render_research_report_markdown,
    sanitize_research_delimiters,
    validate_and_resolve_research_citations,
)
from app.agents.schemas import (
    AnswerStatus,
    IntentClassification,
    IntentType,
    KnowledgeGroundedOutput,
    KnowledgeQueryRewrite,
    OperationsStatus,
)
from app.agents.state import AgentState
from app.core.config import Settings
from app.core.exceptions import AppError, AuthorizationError, ExternalServiceError
from app.integrations.search.base import ExternalSearchProvider
from app.integrations.search.exceptions import (
    SearchAuthenticationError,
    SearchConfigurationError,
    SearchQuotaError,
    SearchRateLimitError,
)
from app.integrations.search.schemas import SearchProviderResponse, SearchQueryRequest
from app.llm.gateway import LiteLLMGateway, TokenUsage
from app.models.approval import ApprovalStatus
from app.models.user import UserRole
from app.repositories.document_repository import DocumentRepository
from app.retrieval.hybrid_retriever import HybridRetrieverService
from app.schemas.approval import PendingApprovalSummary
from app.schemas.document import RetrievalSearchRequest
from app.security.input_guardrails import evaluate_input_guardrails
from app.security.outbound_guardrails import inspect_outbound_search_query
from app.security.output_guardrails import evaluate_output_guardrails
from app.security.policies import SecurityPolicyEngine
from app.security.rate_limiter import RedisRateLimiter
from app.security.schemas import GuardrailAction
from app.tools.registry import ToolExecutionContext, ToolRegistry

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from app.db.redis import RedisManager
    from app.services.approval_service import ApprovalService
    from app.services.research_service import ResearchService

logger = logging.getLogger(__name__)

_UNAVAILABLE_MESSAGES: dict[str, str] = {
    IntentType.UNSUPPORTED.value: (
        "This request asks for an unsupported or restricted operation. "
        "I can help with Research reports, Business Operations lookups, approval-gated actions "
        "(request_refund, create_support_ticket), Knowledge Base document Q&A, "
        "and safe demo tools (calculator, current time, and platform capabilities)."
    ),
}


def _merge_token_usage(
    existing: dict[str, int | None],
    delta: TokenUsage,
) -> dict[str, int | None]:
    """Aggregate observed token counts without fabricating zero when providers omit usage."""
    if delta.input_tokens is None and delta.output_tokens is None and delta.total_tokens is None:
        return dict(existing)

    def _add_opt(cur: int | None, add: int | None) -> int | None:
        if cur is None and add is None:
            return None
        return (cur or 0) + (add or 0)

    delta_total = (
        delta.total_tokens
        if delta.total_tokens is not None
        else (
            (delta.input_tokens or 0) + (delta.output_tokens or 0)
            if (delta.input_tokens is not None or delta.output_tokens is not None)
            else None
        )
    )
    return {
        "input_tokens": _add_opt(existing.get("input_tokens"), delta.input_tokens),
        "output_tokens": _add_opt(existing.get("output_tokens"), delta.output_tokens),
        "total_tokens": _add_opt(existing.get("total_tokens"), delta_total),
    }


def _extract_ai_text(message: AIMessage) -> str:
    content = message.content
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and item.get("type") == "text":
                parts.append(str(item.get("text", "")))
        return "\n".join(p for p in parts if p).strip()
    return str(content).strip()


def _sanitize_research_report(
    report: ResearchReportOutput,
    *,
    redact_pii: bool,
) -> tuple[ResearchReportOutput, int]:
    """Sanitize free-text fields in a structured research report before persistence/rendering."""
    total_redacted = 0

    def _clean(text: str) -> str:
        nonlocal total_redacted
        if not text:
            return text
        res = evaluate_output_guardrails(text, redact_pii=redact_pii)
        total_redacted += res.redaction_count
        return res.sanitized_text or text

    sanitized_findings = [
        f.model_copy(update={"statement": _clean(f.statement)}) for f in report.key_findings
    ]
    sanitized_sections = [
        s.model_copy(update={"heading": _clean(s.heading), "content": _clean(s.content)})
        for s in report.sections
    ]
    sanitized_comparison = [
        c.model_copy(
            update={
                "criterion": _clean(c.criterion),
                "details": [_clean(d) for d in c.details],
            }
        )
        for c in report.comparison
    ]
    updated = report.model_copy(
        update={
            "title": _clean(report.title),
            "objective": _clean(report.objective),
            "executive_summary": _clean(report.executive_summary),
            "key_findings": sanitized_findings,
            "sections": sanitized_sections,
            "comparison": sanitized_comparison,
            "conclusion": _clean(report.conclusion),
            "recommendations": [_clean(r) for r in report.recommendations],
            "limitations": [_clean(lim) for lim in report.limitations],
            "unanswered_questions": [_clean(q) for q in report.unanswered_questions],
        }
    )
    return updated, total_redacted


class CopilotGraphNodes:
    """Collection of modular LangGraph node callables bound to gateway, retrieval, and tools."""

    def __init__(
        self,
        *,
        gateway: LiteLLMGateway,
        tool_registry: ToolRegistry,
        retriever: HybridRetrieverService | None = None,
        doc_repo: DocumentRepository | None = None,
        approval_service: ApprovalService | None = None,
        search_provider: ExternalSearchProvider | None = None,
        research_service: ResearchService | None = None,
        settings: Settings | None = None,
        redis_manager: RedisManager | None = None,
        on_research_routed: Callable[[float], Awaitable[None]] | None = None,
        authorize_user_fn: Callable[[uuid.UUID], Awaitable[None]] | None = None,
    ) -> None:
        self._gateway = gateway
        self._tool_registry = tool_registry
        self._retriever = retriever
        self._doc_repo = doc_repo
        self._approval_service = approval_service
        self._search_provider = search_provider
        self._research_service = research_service
        self._settings = settings
        self._redis_manager = redis_manager
        self._on_research_routed = on_research_routed
        self._authorize_user_fn = authorize_user_fn

    async def _check_user_authorized(
        self,
        user_id_raw: str | None,
    ) -> tuple[bool, str | None, str | None]:
        """Revalidate authoritative user authorization state when callback is configured."""
        if self._authorize_user_fn is None or not user_id_raw:
            return True, None, None
        try:
            uid = uuid.UUID(str(user_id_raw))
            await self._authorize_user_fn(uid)
            return True, None, None
        except AuthorizationError as exc:
            return False, exc.message, exc.error_code
        except ValueError:
            return False, "Invalid user identity in workflow state.", "user_account_inactive"

    async def validate_input(self, state: AgentState) -> dict[str, Any]:
        """Validate input bounds, secret leaks, and direct prompt injection before LLM routing."""
        raw_input = state.get("user_input") or ""
        max_chars = state.get("max_input_chars", 4000)
        if self._settings is not None:
            decision = evaluate_input_guardrails(
                raw_input,
                max_input_chars=max_chars,
                block_injection=self._settings.guardrails_block_prompt_injection,
                block_secrets=self._settings.guardrails_block_input_secrets,
            )
        else:
            decision = evaluate_input_guardrails(
                raw_input,
                max_input_chars=max_chars,
                block_injection=True,
                block_secrets=True,
            )

        if SecurityPolicyEngine.should_halt_execution(decision):
            return {
                "current_step": "validate_input",
                "step_count": state.get("step_count", 0) + 1,
                "error": decision.safe_message,
                "error_category": decision.reason_code,
                "guardrail_action": decision.action.value,
                "guardrail_reason_code": decision.reason_code,
            }

        cleaned = decision.sanitized_text or raw_input.strip()
        return {
            "current_step": "validate_input",
            "step_count": state.get("step_count", 0) + 1,
            "user_input": cleaned,
            "guardrail_action": decision.action.value,
            "guardrail_reason_code": decision.reason_code,
            "messages": [HumanMessage(content=cleaned)],
        }

    async def classify_intent(self, state: AgentState) -> dict[str, Any]:
        """Classify user intent using structured Pydantic output via LiteLLMGateway."""
        run_id = state["run_id"]
        step_count = state.get("step_count", 0) + 1

        prior_msgs = list(state.get("messages", []))[:-1]
        conv_context = format_recent_turn_context(prior_msgs) or "None"
        prompt_msgs = INTENT_CLASSIFIER_PROMPT.format_messages(
            conversation_context=conv_context,
            user_input=state["user_input"],
        )
        try:
            res = await self._gateway.ainvoke_structured(
                prompt_msgs,
                schema=IntentClassification,
                run_id=run_id,
                deadline_monotonic=state.get("deadline_monotonic"),
                attempt_timeout_seconds=15.0,
            )
            parsed = IntentClassification.model_validate(res.parsed)
            logger.info(
                "Classified user intent",
                extra={
                    "run_id": run_id,
                    "node_name": "classify_intent",
                    "intent": parsed.intent.value,
                    "provider": res.provider,
                    "model": res.model,
                    "fallback_used": res.fallback_used,
                    "duration_ms": res.duration_ms,
                },
            )
            update_dict: dict[str, Any] = {
                "current_step": "classify_intent",
                "step_count": step_count,
                "intent": parsed.intent.value,
                "intent_confidence": parsed.confidence,
                "intent_reason": parsed.reason,
                "provider_used": res.provider,
                "model_used": res.model,
                "fallback_used": state.get("fallback_used", False) or res.fallback_used,
                "token_usage": _merge_token_usage(state.get("token_usage", {}), res.token_usage),
            }
            if parsed.intent == IntentType.RESEARCH and state.get(
                "allow_research_deadline_extension"
            ):
                wf_started = state.get("workflow_started_monotonic")
                res_total = (
                    float(self._settings.research_max_execution_seconds)
                    if self._settings is not None
                    else 120.0
                )
                if wf_started is not None:
                    res_reserve = min(4.0, res_total * 0.1)
                    new_deadline = float(wf_started) + max(2.0, res_total - res_reserve)
                    update_dict["deadline_monotonic"] = new_deadline
                    if self._on_research_routed is not None:
                        await self._on_research_routed(float(wf_started) + res_total)
            return update_dict
        except (ExternalServiceError, AppError) as exc:
            category = getattr(exc, "error_category", exc.error_code)
            return {
                "current_step": "classify_intent",
                "step_count": step_count,
                "error": exc.message,
                "error_category": category,
            }

    async def generate_response(self, state: AgentState) -> dict[str, Any]:
        """Generate assistant response or request safe registered tool calls."""
        run_id = state["run_id"]
        step_count = state.get("step_count", 0) + 1
        auth_ok, auth_err, auth_code = await self._check_user_authorized(state.get("user_id"))
        if not auth_ok:
            return {
                "current_step": "generate_response",
                "step_count": step_count,
                "error": auth_err,
                "error_category": auth_code,
            }
        user_role = UserRole(state["user_role"])

        remaining_tools = state.get("max_tool_calls", 4) - state.get("tool_call_count", 0)
        lc_tools = (
            self._tool_registry.get_langchain_tools(user_role, category="general")
            if remaining_tools > 0
            else []
        )

        bounded_history = trim_conversation_messages(
            list(state.get("messages", [])),
            max_messages=state.get("context_max_messages", 12),
            max_chars=state.get("context_max_chars", 24000),
        )
        llm_messages: list[BaseMessage] = [
            SystemMessage(content=GENERAL_ASSISTANT_SYSTEM_PROMPT),
            *bounded_history,
        ]
        try:
            res = await self._gateway.ainvoke_chat(
                llm_messages,
                tools=lc_tools or None,
                run_id=run_id,
                deadline_monotonic=state.get("deadline_monotonic"),
            )
            tool_calls_list = list(getattr(res.message, "tool_calls", None) or [])
            logger.info(
                "Generated assistant turn",
                extra={
                    "run_id": run_id,
                    "node_name": "generate_response",
                    "provider": res.provider,
                    "model": res.model,
                    "fallback_used": res.fallback_used,
                    "requested_tools": len(tool_calls_list),
                    "duration_ms": res.duration_ms,
                },
            )
            return {
                "current_step": "generate_response",
                "step_count": step_count,
                "messages": [res.message],
                "tool_calls": tool_calls_list,
                "provider_used": res.provider,
                "model_used": res.model,
                "fallback_used": state.get("fallback_used", False) or res.fallback_used,
                "token_usage": _merge_token_usage(state.get("token_usage", {}), res.token_usage),
            }
        except (ExternalServiceError, AppError) as exc:
            category = getattr(exc, "error_category", exc.error_code)
            return {
                "current_step": "generate_response",
                "step_count": step_count,
                "error": exc.message,
                "error_category": category,
            }

    async def _execute_tool_batch(
        self,
        state: AgentState,
        *,
        current_step_name: str,
        wrap_untrusted: bool,
        workflow_scope: str = "general",
    ) -> dict[str, Any]:
        """Validate and execute requested tools through ToolRegistry with strict bounds."""
        run_id = state["run_id"]
        user_role = UserRole(state["user_role"])
        try:
            parsed_user_id: uuid.UUID | None = uuid.UUID(state["user_id"])
        except ValueError:
            parsed_user_id = None
        step_count = state.get("step_count", 0) + 1
        max_tool_calls = state.get("max_tool_calls", 6)
        max_result_chars = state.get("max_tool_result_chars", 8000)
        deadline = state.get("deadline_monotonic")
        used_calls = state.get("tool_call_count", 0)
        tool_ctx = (
            ToolExecutionContext(user_id=parsed_user_id, user_role=user_role, run_id=run_id)
            if parsed_user_id is not None
            else None
        )

        requested = list(state.get("tool_calls", []))
        tool_messages: list[ToolMessage] = []
        new_results = list(state.get("tool_results", []))
        new_summaries = list(state.get("tool_summaries", []))
        limit_hit = False
        deadline_hit = False
        auth_revoked_msg: str | None = None
        auth_revoked_code: str | None = None

        for call in requested:
            call_id = str(call.get("id") or f"call_{used_calls}")
            tool_name = str(call.get("name") or "")
            args_candidate = call.get("args")
            raw_args: dict[str, Any] = (
                dict(args_candidate) if isinstance(args_candidate, dict) else {}
            )

            auth_ok, auth_err, auth_code = await self._check_user_authorized(
                state.get("user_id")
            )
            if not auth_ok:
                auth_revoked_msg = auth_err or "User account is inactive or no longer authorized."
                auth_revoked_code = auth_code or "user_account_inactive"
                tool_messages.append(
                    ToolMessage(
                        content=json.dumps({"error": auth_revoked_msg}),
                        tool_call_id=call_id,
                        name=tool_name or "unknown",
                    )
                )
                new_summaries.append(
                    {
                        "tool_name": tool_name or "unknown",
                        "status": "denied",
                        "duration_ms": 0,
                        "safe_error_category": auth_revoked_code,
                    }
                )
                break

            if deadline is not None and time.monotonic() >= deadline:
                deadline_hit = True
                tool_messages.append(
                    ToolMessage(
                        content='{"error": "Overall workflow execution deadline reached"}',
                        tool_call_id=call_id,
                        name=tool_name or "unknown",
                    )
                )
                new_summaries.append(
                    {
                        "tool_name": tool_name or "unknown",
                        "status": "timed_out",
                        "duration_ms": 0,
                        "safe_error_category": "execution_timeout",
                    }
                )
                break

            if used_calls >= max_tool_calls:
                limit_hit = True
                tool_messages.append(
                    ToolMessage(
                        content='{"error": "Maximum tool execution limit reached for this run"}',
                        tool_call_id=call_id,
                        name=tool_name or "unknown",
                    )
                )
                new_summaries.append(
                    {
                        "tool_name": tool_name or "unknown",
                        "status": "denied",
                        "duration_ms": 0,
                        "safe_error_category": "max_tool_calls_exceeded",
                    }
                )
                continue

            outcome = await self._tool_registry.execute_tool(
                tool_name=tool_name,
                raw_arguments=raw_args,
                user_role=user_role,
                run_id=run_id,
                context=tool_ctx,
                max_result_chars=max_result_chars,
                workflow_name=workflow_scope,
            )
            used_calls += 1
            msg_content = (
                wrap_untrusted_tool_payload(outcome.output_json)
                if wrap_untrusted
                else outcome.output_json
            )
            tool_messages.append(
                ToolMessage(
                    content=msg_content,
                    tool_call_id=call_id,
                    name=tool_name,
                )
            )
            new_results.append(
                {
                    "tool_name": outcome.tool_name,
                    "status": outcome.status,
                    "output_json": outcome.output_json,
                }
            )
            new_summaries.append(
                {
                    "tool_name": outcome.tool_name,
                    "status": outcome.status,
                    "duration_ms": outcome.duration_ms,
                    "safe_error_category": outcome.safe_error_category,
                }
            )

        update_payload: dict[str, Any] = {
            "current_step": current_step_name,
            "step_count": step_count,
            "tool_call_count": used_calls,
            "tool_calls": [],
            "messages": tool_messages,
            "tool_results": new_results,
            "tool_summaries": new_summaries,
        }
        if auth_revoked_msg is not None:
            update_payload["error"] = auth_revoked_msg
            update_payload["error_category"] = auth_revoked_code
        elif deadline_hit:
            update_payload["error"] = "Agent workflow execution deadline exceeded"
            update_payload["error_category"] = "execution_timeout"
        elif limit_hit:
            update_payload["limit_reached"] = True
            update_payload["error_category"] = "max_tool_calls_exceeded"
        return update_payload

    async def execute_tools(self, state: AgentState) -> dict[str, Any]:
        """Execute General Assistant tools through ToolRegistry with strict bounds."""
        return await self._execute_tool_batch(
            state,
            current_step_name="execute_tools",
            wrap_untrusted=False,
        )

    async def operations_agent(self, state: AgentState) -> dict[str, Any]:
        """Invoke LLM with Phase 5 read-only business tool schemas."""
        run_id = state["run_id"]
        step_count = state.get("step_count", 0) + 1
        auth_ok, auth_err, auth_code = await self._check_user_authorized(state.get("user_id"))
        if not auth_ok:
            return {
                "current_step": "operations_agent",
                "step_count": step_count,
                "error": auth_err,
                "error_category": auth_code,
            }
        deadline = state.get("deadline_monotonic")
        if deadline is not None and time.monotonic() >= deadline:
            return {
                "current_step": "operations_agent",
                "step_count": step_count,
                "error": "Agent workflow execution deadline exceeded",
                "error_category": "execution_timeout",
            }

        user_role = UserRole(state["user_role"])
        max_tool_calls = state.get("max_tool_calls", 6)
        remaining_tools = max_tool_calls - state.get("tool_call_count", 0)
        ops_tools = (
            self._tool_registry.get_langchain_tools(
                user_role,
                category="operations",
                include_approval_required=True,
            )
            if remaining_tools > 0
            else []
        )

        bounded_history = trim_conversation_messages(
            list(state.get("messages", [])),
            max_messages=state.get("context_max_messages", 12),
            max_chars=state.get("context_max_chars", 24000),
        )
        llm_messages: list[BaseMessage] = [
            SystemMessage(content=OPERATIONS_AGENT_SYSTEM_PROMPT),
            *bounded_history,
        ]
        try:
            res = await self._gateway.ainvoke_chat(
                llm_messages,
                tools=ops_tools or None,
                run_id=run_id,
                deadline_monotonic=state.get("deadline_monotonic"),
            )
            tool_calls_list = list(getattr(res.message, "tool_calls", None) or [])
            logger.info(
                "Operations agent turn finished",
                extra={
                    "run_id": run_id,
                    "node_name": "operations_agent",
                    "provider": res.provider,
                    "model": res.model,
                    "fallback_used": res.fallback_used,
                    "requested_tools": len(tool_calls_list),
                    "duration_ms": res.duration_ms,
                },
            )
            return {
                "current_step": "operations_agent",
                "step_count": step_count,
                "messages": [res.message],
                "tool_calls": tool_calls_list,
                "provider_used": res.provider,
                "model_used": res.model,
                "fallback_used": state.get("fallback_used", False) or res.fallback_used,
                "token_usage": _merge_token_usage(state.get("token_usage", {}), res.token_usage),
            }
        except (ExternalServiceError, AppError) as exc:
            category = getattr(exc, "error_category", exc.error_code)
            return {
                "current_step": "operations_agent",
                "step_count": step_count,
                "error": exc.message,
                "error_category": category,
            }

    async def operations_execute_tools(self, state: AgentState) -> dict[str, Any]:
        """Execute authorized read-only business tools sequentially with untrusted wrapping."""
        return await self._execute_tool_batch(
            state,
            current_step_name="operations_execute_tools",
            wrap_untrusted=True,
            workflow_scope="operations",
        )

    async def validate_operations_response(self, state: AgentState) -> dict[str, Any]:
        """Resolve verified business references and enforce read-only/anti-fabrication."""
        step_count = state.get("step_count", 0) + 1
        draft_answer = ""
        for msg in reversed(state.get("messages", [])):
            if isinstance(msg, AIMessage):
                draft_answer = _extract_ai_text(msg)
                if draft_answer:
                    break

        final_answer, ops_status, verified_refs = validate_operations_outcome(
            user_input=state["user_input"],
            draft_answer=draft_answer,
            tool_results=list(state.get("tool_results") or []),
            tool_summaries=list(state.get("tool_summaries") or []),
        )
        return {
            "current_step": "validate_operations_response",
            "step_count": step_count,
            "final_response": final_answer,
            "operations_status": ops_status or OperationsStatus.COMPLETED.value,
            "business_references": verified_refs,
        }

    async def validate_action_proposal(self, state: AgentState) -> dict[str, Any]:
        """Validate schema, authorization scope, and preconditions before HITL queueing."""
        step_count = state.get("step_count", 0) + 1
        auth_ok, auth_err, auth_code = await self._check_user_authorized(state.get("user_id"))
        if not auth_ok:
            return {
                "current_step": "validate_action_proposal",
                "step_count": step_count,
                "tool_calls": [],
                "proposed_action": None,
                "proposal_error": auth_err,
                "error": auth_err,
                "error_category": auth_code,
                "operations_status": OperationsStatus.APPROVAL_FAILED.value,
            }
        deadline = state.get("deadline_monotonic")
        if deadline is not None and time.monotonic() >= deadline:
            return {
                "current_step": "validate_action_proposal",
                "step_count": step_count,
                "error": "Agent workflow execution deadline exceeded",
                "error_category": "execution_timeout",
            }

        requested = list(state.get("tool_calls") or [])
        tool_messages: list[ToolMessage] = []
        new_summaries = list(state.get("tool_summaries") or [])

        if len(requested) != 1:
            err_msg = (
                "Only one approval-gated business action may be proposed per turn "
                "(complete read-only lookups before proposing a write action)."
            )
            for idx, call in enumerate(requested):
                call_id = str(call.get("id") or f"prop_{idx}")
                tool_name = str(call.get("name") or "unknown")
                tool_messages.append(
                    ToolMessage(
                        content=json.dumps({"status": "proposal_rejected", "reason": err_msg}),
                        tool_call_id=call_id,
                        name=tool_name,
                    )
                )
            return {
                "current_step": "validate_action_proposal",
                "step_count": step_count,
                "tool_calls": [],
                "messages": tool_messages,
                "proposed_action": None,
                "proposal_error": err_msg,
                "operations_status": OperationsStatus.APPROVAL_FAILED.value,
                "final_response": f"{err_msg} No business record was created or modified.",
            }

        call = requested[0]
        call_id = str(call.get("id") or "prop_0")
        tool_name = str(call.get("name") or "")
        raw_args = dict(call.get("args") or {}) if isinstance(call.get("args"), dict) else {}

        if self._approval_service is None:
            err_msg = "Approval service is unavailable in this workflow configuration."
            tool_messages.append(
                ToolMessage(
                    content=json.dumps({"status": "proposal_rejected", "reason": err_msg}),
                    tool_call_id=call_id,
                    name=tool_name or "unknown",
                )
            )
            new_summaries.append(
                {
                    "tool_name": tool_name or "unknown",
                    "status": "failed",
                    "duration_ms": 0,
                    "safe_error_category": "approval_service_unavailable",
                }
            )
            return {
                "current_step": "validate_action_proposal",
                "step_count": step_count,
                "tool_calls": [],
                "messages": tool_messages,
                "tool_summaries": new_summaries,
                "proposed_action": None,
                "proposal_error": err_msg,
                "operations_status": OperationsStatus.APPROVAL_FAILED.value,
                "final_response": err_msg,
            }

        started = time.monotonic()
        owner_id = uuid.UUID(state["user_id"])
        owner_role = UserRole(state["user_role"])
        is_valid, proposal_data, error_reason = await self._approval_service.validate_proposal(
            owner_user_id=owner_id,
            owner_role=owner_role,
            tool_name=tool_name,
            raw_arguments=raw_args,
            thread_id=state.get("thread_id"),
        )
        duration_ms = int((time.monotonic() - started) * 1000)

        if not is_valid or proposal_data is None:
            safe_reason = error_reason or "Action proposal failed domain validation."
            tool_messages.append(
                ToolMessage(
                    content=json.dumps({"status": "proposal_rejected", "reason": safe_reason}),
                    tool_call_id=call_id,
                    name=tool_name,
                )
            )
            new_summaries.append(
                {
                    "tool_name": tool_name,
                    "status": "failed",
                    "duration_ms": duration_ms,
                    "safe_error_category": "proposal_validation_failed",
                }
            )
            return {
                "current_step": "validate_action_proposal",
                "step_count": step_count,
                "tool_calls": [],
                "messages": tool_messages,
                "tool_summaries": new_summaries,
                "proposed_action": None,
                "proposal_error": safe_reason,
                "operations_status": OperationsStatus.APPROVAL_FAILED.value,
                "final_response": (
                    f"Action proposal rejected before approval queue: {safe_reason} "
                    "No business record was created or modified."
                ),
            }

        tool_messages.append(
            ToolMessage(
                content=json.dumps(
                    {
                        "status": "queued_for_approval",
                        "action_type": proposal_data["action_type"],
                        "summary": proposal_data["action_summary"],
                    }
                ),
                tool_call_id=call_id,
                name=tool_name,
            )
        )
        new_summaries.append(
            {
                "tool_name": tool_name,
                "status": "completed",
                "duration_ms": duration_ms,
                "safe_error_category": None,
            }
        )
        return {
            "current_step": "validate_action_proposal",
            "step_count": step_count,
            "tool_calls": [],
            "messages": tool_messages,
            "tool_summaries": new_summaries,
            "proposed_action": proposal_data,
            "proposal_error": None,
        }

    async def prepare_approval_request(self, state: AgentState) -> dict[str, Any]:
        """Persist & commit the ApprovalRequest cleanly BEFORE entering interrupt()."""
        step_count = state.get("step_count", 0) + 1
        auth_ok, auth_err, auth_code = await self._check_user_authorized(state.get("user_id"))
        if not auth_ok:
            return {
                "current_step": "prepare_approval_request",
                "step_count": step_count,
                "error": auth_err,
                "error_category": auth_code,
                "operations_status": OperationsStatus.APPROVAL_FAILED.value,
            }
        proposed = state.get("proposed_action")
        if self._approval_service is None or not proposed:
            return {
                "current_step": "prepare_approval_request",
                "step_count": step_count,
                "error": "Unable to persist pending approval request.",
                "error_category": "approval_prepare_failed",
            }

        conv_id_raw = state.get("conversation_id")
        conv_uuid = uuid.UUID(conv_id_raw) if conv_id_raw else None
        run_uuid = uuid.UUID(state["run_id"])
        thread_id = state.get("thread_id") or f"run-{state['run_id']}"
        try:
            req = await self._approval_service.create_pending_approval(
                owner_user_id=uuid.UUID(state["user_id"]),
                conversation_id=conv_uuid,
                agent_run_id=run_uuid,
                thread_id=thread_id,
                proposed_action=proposed,
            )
        except AppError as exc:
            return {
                "current_step": "prepare_approval_request",
                "step_count": step_count,
                "error": exc.message,
                "error_category": exc.error_code,
            }

        summary_obj = PendingApprovalSummary.model_validate(req).model_dump(mode="json")
        return {
            "current_step": "prepare_approval_request",
            "step_count": step_count,
            "approval_request_id": str(req.id),
            "pending_approval": summary_obj,
            "operations_status": OperationsStatus.PENDING_APPROVAL.value,
            "final_response": (
                f"Approval request created ({req.id}): {req.action_summary}. "
                "Status: Pending Administrator Approval. No business record has been written yet."
            ),
        }

    async def await_human_approval(self, state: AgentState) -> dict[str, Any]:
        """Pure HITL interrupt node — suspends execution until Command(resume=...) is supplied."""
        pending = dict(state.get("pending_approval") or {})
        resume_val = interrupt(
            {
                "approval_request_id": state.get("approval_request_id"),
                "action_type": pending.get("action_type"),
                "action_summary": pending.get("action_summary"),
                "risk_level": pending.get("risk_level"),
                "expires_at": pending.get("expires_at"),
            }
        )
        decision = (
            dict(resume_val) if isinstance(resume_val, dict) else {"decision": str(resume_val)}
        )
        return {
            "current_step": "await_human_approval",
            "approval_decision": decision,
        }

    async def validate_approval_decision(self, state: AgentState) -> dict[str, Any]:
        """Verify resumed decision authority, separation of duties, and request status."""
        step_count = state.get("step_count", 0) + 1
        decision_payload = dict(state.get("approval_decision") or {})
        decision = str(decision_payload.get("decision") or "").lower()
        approval_id_raw = state.get("approval_request_id")

        if not approval_id_raw or self._approval_service is None:
            return {
                "current_step": "validate_approval_decision",
                "step_count": step_count,
                "approval_valid": False,
                "execution_outcome": "failed",
                "proposal_error": "Approval request context missing during resume.",
                "operations_status": OperationsStatus.APPROVAL_FAILED.value,
            }

        if decision == "approve":
            actor_id = str(decision_payload.get("actor_user_id") or "")
            actor_role = str(decision_payload.get("actor_role") or "")
            if actor_role != UserRole.ADMIN.value or not actor_id or actor_id == state["user_id"]:
                return {
                    "current_step": "validate_approval_decision",
                    "step_count": step_count,
                    "approval_valid": False,
                    "execution_outcome": "failed",
                    "proposal_error": "Invalid or unauthorized approval actor.",
                    "operations_status": OperationsStatus.APPROVAL_FAILED.value,
                }
            owner_ok, owner_err, _ = await self._check_user_authorized(state.get("user_id"))
            if not owner_ok:
                return {
                    "current_step": "validate_approval_decision",
                    "step_count": step_count,
                    "approval_valid": False,
                    "execution_outcome": "failed",
                    "proposal_error": owner_err or "Requesting user account is inactive.",
                    "operations_status": OperationsStatus.APPROVAL_FAILED.value,
                }
            actor_ok, actor_err, _ = await self._check_user_authorized(actor_id)
            if not actor_ok:
                return {
                    "current_step": "validate_approval_decision",
                    "step_count": step_count,
                    "approval_valid": False,
                    "execution_outcome": "failed",
                    "proposal_error": actor_err or "Approving administrator account is inactive.",
                    "operations_status": OperationsStatus.APPROVAL_FAILED.value,
                }
            return {
                "current_step": "validate_approval_decision",
                "step_count": step_count,
                "approval_valid": True,
            }

        outcome_map = {
            "reject": (ApprovalStatus.REJECTED.value, OperationsStatus.REJECTED.value),
            "cancel": (ApprovalStatus.CANCELLED.value, OperationsStatus.CANCELLED.value),
            "expire": (ApprovalStatus.EXPIRED.value, OperationsStatus.EXPIRED.value),
        }
        mapped = outcome_map.get(decision, ("failed", OperationsStatus.APPROVAL_FAILED.value))
        return {
            "current_step": "validate_approval_decision",
            "step_count": step_count,
            "approval_valid": False,
            "execution_outcome": mapped[0],
            "operations_status": mapped[1],
        }

    async def revalidate_business_action(self, state: AgentState) -> dict[str, Any]:
        """Re-check live DB constraints and eligibility immediately before execution."""
        step_count = state.get("step_count", 0) + 1
        approval_id_raw = state.get("approval_request_id")
        if not approval_id_raw or self._approval_service is None:
            return {
                "current_step": "revalidate_business_action",
                "step_count": step_count,
                "approval_valid": False,
                "execution_outcome": "failed",
                "proposal_error": "Approval context unavailable for revalidation.",
                "operations_status": OperationsStatus.APPROVAL_FAILED.value,
            }

        ok, err = await self._approval_service.revalidate_existing_approval(
            approval_id=uuid.UUID(approval_id_raw)
        )
        if not ok:
            return {
                "current_step": "revalidate_business_action",
                "step_count": step_count,
                "approval_valid": False,
                "execution_outcome": "failed",
                "proposal_error": err or "Pre-execution business revalidation failed.",
                "operations_status": OperationsStatus.APPROVAL_FAILED.value,
            }
        return {
            "current_step": "revalidate_business_action",
            "step_count": step_count,
            "approval_valid": True,
        }

    async def execute_approved_action(self, state: AgentState) -> dict[str, Any]:
        """Execute ONE transactional idempotent DB write for the approved request."""
        step_count = state.get("step_count", 0) + 1
        approval_id_raw = state.get("approval_request_id")
        decision_payload = dict(state.get("approval_decision") or {})
        actor_raw = decision_payload.get("actor_user_id")
        actor_uuid = uuid.UUID(str(actor_raw)) if actor_raw else None

        if not approval_id_raw or self._approval_service is None:
            return {
                "current_step": "execute_approved_action",
                "step_count": step_count,
                "execution_outcome": "failed",
                "proposal_error": "Approval service missing at execution step.",
                "operations_status": OperationsStatus.APPROVAL_FAILED.value,
            }

        ok, msg, _summary, refs = await self._approval_service.execute_approved_action_atomic(
            approval_id=uuid.UUID(approval_id_raw),
            actor_user_id=actor_uuid,
            is_recovery=bool(decision_payload.get("recovery", False)),
        )
        if not ok:
            return {
                "current_step": "execute_approved_action",
                "step_count": step_count,
                "execution_outcome": "failed",
                "proposal_error": msg,
                "operations_status": OperationsStatus.APPROVAL_FAILED.value,
            }

        existing_refs = list(state.get("business_references") or [])
        return {
            "current_step": "execute_approved_action",
            "step_count": step_count,
            "execution_outcome": "executed",
            "final_response": msg,
            "operations_status": OperationsStatus.APPROVED_EXECUTED.value,
            "business_references": existing_refs + refs,
        }

    async def format_action_result(self, state: AgentState) -> dict[str, Any]:
        """Produce deterministic user-visible outcome after HITL approval/rejection/failure."""
        step_count = state.get("step_count", 0) + 1
        outcome = state.get("execution_outcome") or "failed"
        decision_payload = dict(state.get("approval_decision") or {})
        reason = str(decision_payload.get("reason") or "").strip()
        approval_id = state.get("approval_request_id") or "unknown"

        if outcome == "executed":
            text = str(
                state.get("final_response")
                or f"Approved action ({approval_id}) has been executed successfully."
            )
            ops_status = OperationsStatus.APPROVED_EXECUTED.value
        elif outcome == ApprovalStatus.REJECTED.value:
            reason_note = f" Reason: {reason}" if reason else ""
            text = (
                f"Administrator rejected approval request {approval_id}.{reason_note} "
                "No business record was created or modified."
            )
            ops_status = OperationsStatus.REJECTED.value
        elif outcome == ApprovalStatus.CANCELLED.value:
            reason_note = f" Reason: {reason}" if reason else ""
            text = (
                f"Approval request {approval_id} was cancelled by the requester.{reason_note} "
                "No business record was created or modified."
            )
            ops_status = OperationsStatus.CANCELLED.value
        elif outcome == ApprovalStatus.EXPIRED.value:
            text = (
                f"Approval request {approval_id} expired before a decision was made. "
                "No business record was created or modified."
            )
            ops_status = OperationsStatus.EXPIRED.value
        else:
            err = state.get("proposal_error") or "Approved action could not be executed."
            text = (
                f"Approval execution failed ({approval_id}): {err} No business record was created."
            )
            ops_status = OperationsStatus.APPROVAL_FAILED.value

        out_decision = evaluate_output_guardrails(
            text,
            redact_pii=self._settings.guardrails_redact_output_pii if self._settings else False,
        )
        safe_text = out_decision.sanitized_text or text
        return {
            "current_step": "format_action_result",
            "step_count": step_count,
            "final_response": safe_text,
            "operations_status": ops_status,
            "pending_approval": None,
            "output_redacted_count": int(state.get("output_redacted_count") or 0)
            + out_decision.redaction_count,
        }

    async def prepare_knowledge_query(self, state: AgentState) -> dict[str, Any]:
        """Prepare normalized hybrid retrieval query from trusted user input."""
        step_count = state.get("step_count", 0) + 1
        retrieval_mode = self._settings.knowledge_retrieval_mode if self._settings else "hybrid"
        query = normalize_retrieval_query(state["user_input"])
        return {
            "current_step": "prepare_knowledge_query",
            "step_count": step_count,
            "knowledge_query": query,
            "knowledge_rewrites_used": 0,
            "retrieval_mode": retrieval_mode,
        }

    async def retrieve_knowledge_evidence(self, state: AgentState) -> dict[str, Any]:
        """Verify completed docs and run user-isolated hybrid search with bounded rewrite."""
        run_id = state["run_id"]
        step_count = state.get("step_count", 0) + 1
        auth_ok, auth_err, auth_code = await self._check_user_authorized(state.get("user_id"))
        if not auth_ok:
            return {
                "current_step": "retrieve_knowledge_evidence",
                "step_count": step_count,
                "error": auth_err,
                "error_category": auth_code,
                "knowledge_status": "authorization_revoked",
            }
        if self._retriever is None or self._doc_repo is None:
            return {
                "current_step": "retrieve_knowledge_evidence",
                "step_count": step_count,
                "error": "Knowledge retrieval service is unavailable in this workflow context.",
                "error_category": "retrieval_unavailable",
                "knowledge_status": "retrieval_error",
            }

        owner_user_id = uuid.UUID(state["user_id"])
        retrieval_mode = state.get("retrieval_mode") or (
            self._settings.knowledge_retrieval_mode if self._settings else "hybrid"
        )
        mode_lit = cast(
            Literal["hybrid", "vector", "keyword"],
            retrieval_mode if retrieval_mode in ("hybrid", "vector", "keyword") else "hybrid",
        )
        top_k = self._settings.knowledge_retrieval_top_k if self._settings else 5
        max_context_chars = self._settings.knowledge_max_context_chars if self._settings else 16000
        max_rewrites = self._settings.knowledge_max_query_rewrites if self._settings else 1

        try:
            doc_counts = await self._doc_repo.get_knowledge_availability_for_owner(
                owner_user_id=owner_user_id
            )
            completed_docs, processing_docs = doc_counts
            if completed_docs == 0:
                status_key = "documents_processing" if processing_docs > 0 else "no_documents"
                return {
                    "current_step": "retrieve_knowledge_evidence",
                    "step_count": step_count,
                    "has_accessible_documents": False,
                    "documents_processing_count": processing_docs,
                    "evidence_items": [],
                    "evidence_sufficient": False,
                    "retrieved_candidate_count": 0,
                    "retrieval_duration_ms": 0,
                    "retrieval_mode": retrieval_mode,
                    "knowledge_status": status_key,
                }

            query = state.get("knowledge_query") or normalize_retrieval_query(state["user_input"])
            started = time.monotonic()
            search_res = await self._retriever.search(
                owner_user_id=owner_user_id,
                request=RetrievalSearchRequest(
                    query=query,
                    mode=mode_lit,
                    top_k=top_k,
                ),
            )
            rewrites_used = state.get("knowledge_rewrites_used", 0)
            token_usage = dict(state.get("token_usage", {}))

            if not search_res.results and rewrites_used < max_rewrites:
                rewrite_msgs = KNOWLEDGE_QUERY_REWRITE_PROMPT.format_messages(
                    user_question=sanitize_prompt_delimiters(state["user_input"])
                )
                try:
                    rw_res = await self._gateway.ainvoke_structured(
                        rewrite_msgs,
                        schema=KnowledgeQueryRewrite,
                        run_id=run_id,
                        max_repair_attempts=0,
                        max_tokens=128,
                        deadline_monotonic=state.get("deadline_monotonic"),
                        attempt_timeout_seconds=10.0,
                    )
                    token_usage = _merge_token_usage(token_usage, rw_res.token_usage)
                    rewritten = normalize_retrieval_query(
                        KnowledgeQueryRewrite.model_validate(rw_res.parsed).rewritten_query
                    )
                    rewrites_used += 1
                    if rewritten and rewritten.lower() != query.lower():
                        query = rewritten
                        search_res = await self._retriever.search(
                            owner_user_id=owner_user_id,
                            request=RetrievalSearchRequest(
                                query=query,
                                mode=mode_lit,
                                top_k=top_k,
                            ),
                        )
                except (ExternalServiceError, AppError):
                    # Preserve retrieval flow even if optional query rewrite fails.
                    rewrites_used += 1

            retrieval_ms = int((time.monotonic() - started) * 1000)
            evidence_items = build_evidence_items(
                search_res.results,
                max_context_chars=max_context_chars,
            )
            logger.info(
                "Knowledge retrieval completed",
                extra={
                    "run_id": run_id,
                    "node_name": "retrieve_knowledge_evidence",
                    "retrieval_mode": retrieval_mode,
                    "candidate_count": len(search_res.results),
                    "selected_evidence_count": len(evidence_items),
                    "retrieval_duration_ms": retrieval_ms,
                },
            )
            return {
                "current_step": "retrieve_knowledge_evidence",
                "step_count": step_count,
                "knowledge_query": query,
                "knowledge_rewrites_used": rewrites_used,
                "has_accessible_documents": True,
                "documents_processing_count": processing_docs,
                "retrieval_mode": retrieval_mode,
                "retrieval_duration_ms": retrieval_ms,
                "retrieved_candidate_count": len(search_res.results),
                "evidence_items": evidence_items,
                "token_usage": token_usage,
                "knowledge_status": "no_results" if not evidence_items else "evidence_retrieved",
            }
        except (ExternalServiceError, AppError) as exc:
            category = getattr(exc, "error_category", exc.error_code)
            return {
                "current_step": "retrieve_knowledge_evidence",
                "step_count": step_count,
                "error": exc.message,
                "error_category": category,
                "knowledge_status": "retrieval_error",
            }

    async def validate_retrieved_evidence(self, state: AgentState) -> dict[str, Any]:
        """Verify retrieved chunks exist cleanly before grounded generation."""
        step_count = state.get("step_count", 0) + 1
        evidence_items = list(state.get("evidence_items") or [])
        has_docs = bool(state.get("has_accessible_documents"))
        sufficient = has_docs and len(evidence_items) > 0
        return {
            "current_step": "validate_retrieved_evidence",
            "step_count": step_count,
            "evidence_sufficient": sufficient,
            "knowledge_status": (
                state.get("knowledge_status") if not sufficient else "evidence_ready"
            ),
        }

    async def generate_grounded_answer(self, state: AgentState) -> dict[str, Any]:
        """Generate structured grounded answer citing prompt-supplied evidence IDs only."""
        run_id = state["run_id"]
        step_count = state.get("step_count", 0) + 1
        evidence_items = list(state.get("evidence_items") or [])
        available_ids = ", ".join(str(item["evidence_id"]) for item in evidence_items)
        evidence_block = format_evidence_block(evidence_items)
        safe_question = sanitize_prompt_delimiters(state["user_input"])
        max_answer_tokens = self._settings.knowledge_max_answer_tokens if self._settings else 1024

        prompt_msgs = KNOWLEDGE_ANSWER_PROMPT.format_messages(
            available_ids=available_ids,
            user_question=safe_question,
            evidence_block=evidence_block,
        )
        started = time.monotonic()
        try:
            res = await self._gateway.ainvoke_structured(
                prompt_msgs,
                schema=KnowledgeGroundedOutput,
                run_id=run_id,
                max_repair_attempts=1,
                max_tokens=max_answer_tokens,
                deadline_monotonic=state.get("deadline_monotonic"),
            )
            gen_ms = int((time.monotonic() - started) * 1000)
            parsed = KnowledgeGroundedOutput.model_validate(res.parsed)
            return {
                "current_step": "generate_grounded_answer",
                "step_count": step_count,
                "final_response": parsed.answer.strip(),
                "answer_status": parsed.status.value,
                "citation_ids": list(parsed.citations),
                "generation_duration_ms": gen_ms,
                "provider_used": res.provider,
                "model_used": res.model,
                "fallback_used": state.get("fallback_used", False) or res.fallback_used,
                "token_usage": _merge_token_usage(state.get("token_usage", {}), res.token_usage),
            }
        except (ExternalServiceError, AppError) as exc:
            category = getattr(exc, "error_category", exc.error_code)
            return {
                "current_step": "generate_grounded_answer",
                "step_count": step_count,
                "error": exc.message,
                "error_category": category,
                "knowledge_status": "generation_error",
            }

    async def validate_citations(self, state: AgentState) -> dict[str, Any]:
        """Validate citation IDs against evidence and live DB availability with 1 repair turn."""
        run_id = state["run_id"]
        step_count = state.get("step_count", 0) + 1
        owner_user_id = uuid.UUID(state["user_id"])
        evidence_items = list(state.get("evidence_items") or [])
        chunk_uuids = [uuid.UUID(str(item["chunk_id"])) for item in evidence_items]

        available_chunk_ids = (
            await self._doc_repo.verify_available_chunks_for_owner(
                owner_user_id=owner_user_id,
                chunk_ids=chunk_uuids,
            )
            if self._doc_repo is not None
            else set(chunk_uuids)
        )

        status_enum = AnswerStatus(
            state.get("answer_status") or AnswerStatus.INSUFFICIENT_EVIDENCE.value
        )
        cited_ids = list(state.get("citation_ids") or [])
        validation = validate_and_resolve_citations(
            cited_ids=cited_ids,
            answer_status=status_enum,
            evidence_items=evidence_items,
            available_chunk_ids=available_chunk_ids,
        )

        if validation.is_valid:
            return {
                "current_step": "validate_citations",
                "step_count": step_count,
                "citations": [c.model_dump() for c in validation.citations],
                "citation_ids": [c.evidence_id for c in validation.citations],
                "knowledge_status": (
                    "insufficient_evidence"
                    if status_enum == AnswerStatus.INSUFFICIENT_EVIDENCE
                    else "grounded"
                ),
            }

        # Do not run citation correction with stale chunks if cited document vanished.
        if validation.unavailable_chunk_ids:
            return {
                "current_step": "validate_citations",
                "step_count": step_count,
                "citations": [],
                "citation_ids": [],
                "answer_status": AnswerStatus.INSUFFICIENT_EVIDENCE.value,
                "knowledge_status": "citation_validation_failed",
            }

        # Run at most one bounded citation correction attempt for invalid/missing citation IDs.
        if not state.get("citation_correction_used", False) and step_count < state.get(
            "max_steps", 10
        ):
            available_ids = ", ".join(str(item["evidence_id"]) for item in evidence_items)
            correction_msgs = KNOWLEDGE_CITATION_CORRECTION_PROMPT.format_messages(
                validation_error=validation.reason or "Invalid or missing citations",
                available_ids=available_ids,
                user_question=sanitize_prompt_delimiters(state["user_input"]),
                evidence_block=format_evidence_block(evidence_items),
            )
            max_answer_tokens = (
                self._settings.knowledge_max_answer_tokens if self._settings else 1024
            )
            try:
                corr_started = time.monotonic()
                corr_res = await self._gateway.ainvoke_structured(
                    correction_msgs,
                    schema=KnowledgeGroundedOutput,
                    run_id=run_id,
                    max_repair_attempts=0,
                    max_tokens=max_answer_tokens,
                    deadline_monotonic=state.get("deadline_monotonic"),
                    attempt_timeout_seconds=12.0,
                )
                corr_ms = int((time.monotonic() - corr_started) * 1000)
                corr_parsed = KnowledgeGroundedOutput.model_validate(corr_res.parsed)
                updated_tokens = _merge_token_usage(
                    state.get("token_usage", {}),
                    corr_res.token_usage,
                )
                prev_gen_ms = int(state.get("generation_duration_ms") or 0)

                if corr_parsed.status == AnswerStatus.INSUFFICIENT_EVIDENCE:
                    return {
                        "current_step": "validate_citations",
                        "step_count": step_count,
                        "citation_correction_used": True,
                        "answer_status": AnswerStatus.INSUFFICIENT_EVIDENCE.value,
                        "citations": [],
                        "citation_ids": [],
                        "generation_duration_ms": prev_gen_ms + corr_ms,
                        "token_usage": updated_tokens,
                        "knowledge_status": "insufficient_evidence",
                    }

                recheck = validate_and_resolve_citations(
                    cited_ids=list(corr_parsed.citations),
                    answer_status=corr_parsed.status,
                    evidence_items=evidence_items,
                    available_chunk_ids=available_chunk_ids,
                )
                if recheck.is_valid:
                    return {
                        "current_step": "validate_citations",
                        "step_count": step_count,
                        "citation_correction_used": True,
                        "final_response": corr_parsed.answer.strip(),
                        "answer_status": corr_parsed.status.value,
                        "citations": [c.model_dump() for c in recheck.citations],
                        "citation_ids": [c.evidence_id for c in recheck.citations],
                        "generation_duration_ms": prev_gen_ms + corr_ms,
                        "token_usage": updated_tokens,
                        "knowledge_status": "grounded",
                    }
            except (ExternalServiceError, AppError) as exc:
                category = getattr(exc, "error_category", exc.error_code)
                return {
                    "current_step": "validate_citations",
                    "step_count": step_count,
                    "citation_correction_used": True,
                    "error": exc.message,
                    "error_category": category,
                    "knowledge_status": "generation_error",
                }

        return {
            "current_step": "validate_citations",
            "step_count": step_count,
            "citation_correction_used": True,
            "citations": [],
            "citation_ids": [],
            "answer_status": AnswerStatus.INSUFFICIENT_EVIDENCE.value,
            "knowledge_status": "citation_validation_failed",
        }

    # --- Phase 7: Multi-Step Research Agent Nodes ---

    def _remaining_deadline(self, state: AgentState) -> float | None:
        deadline = state.get("deadline_monotonic")
        if deadline is None:
            return None
        return float(deadline) - time.monotonic()

    async def initialize_research(self, state: AgentState) -> dict[str, Any]:
        """Initialize Phase 7 research bounds, provider check, and bounded follow-up context."""
        step_count = state.get("step_count", 0) + 1
        auth_ok, auth_err, auth_code = await self._check_user_authorized(state.get("user_id"))
        if not auth_ok:
            return {
                "current_step": "initialize_research",
                "step_count": step_count,
                "error": auth_err,
                "error_category": auth_code,
                "research_status": ResearchReportStatus.FAILED.value,
            }
        enabled = self._settings.research_enabled if self._settings else True
        provider_ready = (
            enabled and self._search_provider is not None and self._search_provider.is_configured()
        )
        if not provider_ready:
            return {
                "current_step": "initialize_research",
                "step_count": step_count,
                "research_status": ResearchReportStatus.FAILED.value,
                "error_category": "search_not_configured",
                "final_response": (
                    "The External Research Agent is currently unavailable because Tavily web "
                    "search is disabled or not configured. General Assistant, Knowledge Base Q&A, "
                    "and Business Operations remain available."
                ),
            }

        prior_context: str | None = None
        prior_sources: list[dict[str, Any]] = []
        prior_report_id: str | None = None
        conv_raw = state.get("conversation_id")
        if conv_raw and self._research_service is not None:
            try:
                (
                    prior_context,
                    prior_sources,
                    prior_uuid,
                ) = await self._research_service.build_conversation_followup_context(
                    conversation_id=uuid.UUID(conv_raw),
                    owner_user_id=uuid.UUID(state["user_id"]),
                )
                prior_report_id = str(prior_uuid) if prior_uuid else None
            except Exception as exc:
                logger.warning(
                    "Unable to load prior conversation research context",
                    extra={"run_id": state["run_id"], "error_type": type(exc).__name__},
                )

        return {
            "current_step": "initialize_research",
            "step_count": step_count,
            "research_objective": state["user_input"][:500],
            "research_iteration": 0,
            "search_attempt_count": 0,
            "successful_search_count": 0,
            "failed_search_count": 0,
            "search_retried_count": 0,
            "duplicate_source_count": 0,
            "research_sources": [],
            "pending_search_queries": [],
            "pending_search_results_batch": [],
            "executed_search_queries": [],
            "unanswered_questions": [],
            "should_continue_research": False,
            "research_requires_new_search": True,
            "prior_report_context": prior_context,
            "prior_report_sources": prior_sources,
            "prior_research_report_id": prior_report_id,
            "research_citation_correction_used": False,
            "search_duration_ms": 0,
            "estimated_search_credits": 0.0,
            "research_stages_completed": ["Understanding research request"],
        }

    async def plan_research(self, state: AgentState) -> dict[str, Any]:
        """Decompose research objective into structured questions and bounded queries."""
        run_id = state["run_id"]
        step_count = state.get("step_count", 0) + 1
        max_queries = self._settings.research_max_queries_per_iteration if self._settings else 2
        prior_txt = sanitize_research_delimiters(state.get("prior_report_context") or "None")
        msgs = RESEARCH_PLANNER_PROMPT.format_messages(
            max_queries=max_queries,
            current_year=datetime.now(UTC).year,
            prior_report_context=prior_txt,
            user_input=sanitize_research_delimiters(state["user_input"]),
        )
        started = time.monotonic()
        try:
            res = await self._gateway.ainvoke_structured(
                msgs,
                schema=ResearchPlan,
                run_id=run_id,
                deadline_monotonic=state.get("deadline_monotonic"),
                attempt_timeout_seconds=18.0,
            )
            plan = ResearchPlan.model_validate(res.parsed)
            plan_ms = int((time.monotonic() - started) * 1000)
            stages = list(state.get("research_stages_completed") or [])
            stages.append("Planning research")
            return {
                "current_step": "plan_research",
                "step_count": step_count,
                "research_objective": plan.objective[:500],
                "research_plan": plan.model_dump(),
                "research_questions": list(plan.research_questions),
                "pending_search_queries": list(plan.search_queries),
                "research_requires_new_search": plan.requires_new_search
                or not bool(state.get("prior_report_context")),
                "research_planning_duration_ms": plan_ms,
                "research_stages_completed": stages,
                "provider_used": res.provider,
                "model_used": res.model,
                "fallback_used": state.get("fallback_used", False) or res.fallback_used,
                "token_usage": _merge_token_usage(state.get("token_usage", {}), res.token_usage),
            }
        except (ExternalServiceError, AppError) as exc:
            category = getattr(exc, "error_category", exc.error_code)
            return {
                "current_step": "plan_research",
                "step_count": step_count,
                "error": exc.message,
                "error_category": category,
                "research_status": ResearchReportStatus.FAILED.value,
            }

    async def validate_research_plan(self, state: AgentState) -> dict[str, Any]:
        """Filter planned search queries for PII/secrets, deduplicate, and enforce caps."""
        step_count = state.get("step_count", 0) + 1
        if not state.get("research_requires_new_search", True) and state.get(
            "prior_report_context"
        ):
            return {
                "current_step": "validate_research_plan",
                "step_count": step_count,
                "pending_search_queries": [],
            }

        max_queries = self._settings.research_max_queries_per_iteration if self._settings else 2
        max_calls = self._settings.research_max_search_calls if self._settings else 4
        raw_queries = list(state.get("pending_search_queries") or [])
        user_sensitive = detect_sensitive_query(state["user_input"])

        valid_queries: list[str] = []
        seen_norm: set[str] = set()
        sensitive_blocked: str | None = None

        for q in raw_queries:
            cleaned = normalize_search_query(str(q))
            if len(cleaned) < 2:
                continue
            hit = detect_sensitive_query(cleaned)
            if hit is not None:
                sensitive_blocked = hit
                continue
            key = cleaned.lower()
            if key in seen_norm:
                continue
            seen_norm.add(key)
            valid_queries.append(cleaned)
            if len(valid_queries) >= min(max_queries, max_calls):
                break

        if not valid_queries and (sensitive_blocked is not None or user_sensitive is not None):
            return {
                "current_step": "validate_research_plan",
                "step_count": step_count,
                "error": (
                    "Your request includes private identifiers, email addresses, or credentials "
                    "that cannot be sent to external web search providers."
                ),
                "error_category": "sensitive_search_query",
                "research_status": ResearchReportStatus.FAILED.value,
            }

        if not valid_queries:
            fallback_q = normalize_search_query(
                state.get("research_objective") or state["user_input"]
            )
            if detect_sensitive_query(fallback_q) is not None:
                return {
                    "current_step": "validate_research_plan",
                    "step_count": step_count,
                    "error": (
                        "Search query was blocked because it contained sensitive identifiers "
                        "or secrets."
                    ),
                    "error_category": "sensitive_search_query",
                    "research_status": ResearchReportStatus.FAILED.value,
                }
            if len(fallback_q) >= 2:
                valid_queries = [fallback_q]

        return {
            "current_step": "validate_research_plan",
            "step_count": step_count,
            "pending_search_queries": valid_queries,
        }

    async def answer_research_followup(self, state: AgentState) -> dict[str, Any]:
        """Answer contextual follow-up directly from persisted report context without new search."""
        step_count = state.get("step_count", 0) + 1
        prior_sources_raw = list(state.get("prior_report_sources") or [])
        sources = [NormalizedResearchSource.model_validate(s) for s in prior_sources_raw]
        evidence_block = format_research_evidence_block(
            sources,
            max_context_chars=(
                self._settings.research_max_context_chars if self._settings else 24000
            ),
        )
        msgs = RESEARCH_FOLLOWUP_PROMPT.format_messages(
            prior_report_context=sanitize_research_delimiters(
                state.get("prior_report_context") or "None"
            ),
            evidence_block=evidence_block or "No source excerpts attached.",
            user_input=sanitize_research_delimiters(state["user_input"]),
        )
        try:
            res = await self._gateway.ainvoke_chat(
                msgs,
                run_id=state["run_id"],
                deadline_monotonic=state.get("deadline_monotonic"),
            )
            answer_text = _extract_ai_text(res.message)
            out_decision = evaluate_output_guardrails(
                answer_text,
                redact_pii=(
                    self._settings.guardrails_redact_output_pii if self._settings else False
                ),
            )
            safe_answer = out_decision.sanitized_text or answer_text
            stages = list(state.get("research_stages_completed") or [])
            stages.append("Answering from saved report context")
            return {
                "current_step": "answer_research_followup",
                "step_count": step_count,
                "final_response": safe_answer,
                "output_redacted_count": int(state.get("output_redacted_count") or 0)
                + out_decision.redaction_count,
                "research_sources": prior_sources_raw,
                "research_status": ResearchReportStatus.COMPLETED.value,
                "research_report_id": state.get("prior_research_report_id"),
                "research_stages_completed": stages,
                "provider_used": res.provider,
                "model_used": res.model,
                "fallback_used": state.get("fallback_used", False) or res.fallback_used,
                "token_usage": _merge_token_usage(state.get("token_usage", {}), res.token_usage),
            }
        except (ExternalServiceError, AppError) as exc:
            category = getattr(exc, "error_category", exc.error_code)
            return {
                "current_step": "answer_research_followup",
                "step_count": step_count,
                "error": exc.message,
                "error_category": category,
                "research_status": ResearchReportStatus.FAILED.value,
            }

    async def execute_research_searches(self, state: AgentState) -> dict[str, Any]:
        """Run bounded concurrent Tavily web searches within total search and deadline budgets."""
        step_count = state.get("step_count", 0) + 1
        auth_ok, auth_err, auth_code = await self._check_user_authorized(state.get("user_id"))
        if not auth_ok:
            return {
                "current_step": "execute_research_searches",
                "step_count": step_count,
                "error": auth_err,
                "error_category": auth_code,
                "research_status": ResearchReportStatus.FAILED.value,
            }
        max_calls = self._settings.research_max_search_calls if self._settings else 4
        max_concurrent = self._settings.research_max_concurrent_searches if self._settings else 2
        max_results = self._settings.research_max_results_per_search if self._settings else 5
        max_excerpt_chars = (
            self._settings.research_max_source_content_chars if self._settings else 2000
        )

        attempts_so_far = int(state.get("search_attempt_count") or 0)
        remaining_budget = max(0, max_calls - attempts_so_far)
        executed = list(state.get("executed_search_queries") or [])
        executed_lower = {q.lower() for q in executed}

        candidates: list[str] = []
        for raw_q in state.get("pending_search_queries") or []:
            norm_q = normalize_search_query(str(raw_q))
            outbound_decision = inspect_outbound_search_query(norm_q)
            if (
                len(norm_q) >= 2
                and norm_q.lower() not in executed_lower
                and outbound_decision.action != GuardrailAction.BLOCKED
            ):
                executed_lower.add(norm_q.lower())
                candidates.append(norm_q)
            if len(candidates) >= remaining_budget:
                break

        if not candidates or remaining_budget <= 0 or self._search_provider is None:
            return {
                "current_step": "execute_research_searches",
                "step_count": step_count,
                "pending_search_results_batch": [],
            }

        search_limiter: RedisRateLimiter | None = None
        if self._settings is not None and self._redis_manager is not None:
            search_limiter = RedisRateLimiter(
                redis_manager=self._redis_manager,
                settings=self._settings,
            )
            quota_ok, quota_err = await search_limiter.consume_research_search_quota(
                user_id=state["user_id"],
                attempts_requested=len(candidates),
                search_depth=self._settings.research_search_depth,
            )
            if not quota_ok:
                stages = list(state.get("research_stages_completed") or [])
                stages.append("Search quota limit enforced")
                return {
                    "current_step": "execute_research_searches",
                    "step_count": step_count,
                    "pending_search_queries": [],
                    "pending_search_results_batch": [],
                    "should_continue_research": False,
                    "error_category": quota_err or "user_hourly_quota_exceeded",
                    "research_stages_completed": stages,
                }

        # Reserve time cleanly for synthesis + citations + persistence.
        deadline = state.get("deadline_monotonic")
        search_deadline = (deadline - 10.0) if deadline is not None else None
        per_query_cap = max(1, remaining_budget // len(candidates))
        sem = asyncio.Semaphore(max(1, min(max_concurrent, len(candidates))))

        provider = self._search_provider

        async def _run_one(query_str: str) -> tuple[str, SearchProviderResponse | Exception]:
            async with sem:
                try:
                    resp = await provider.search(
                        SearchQueryRequest(
                            query=query_str,
                            max_results=max_results,
                            search_depth="basic",
                        ),
                        max_attempts_allowed=per_query_cap,
                        deadline_monotonic=search_deadline,
                        run_id=state["run_id"],
                    )
                    return query_str, resp
                except Exception as exc:  # noqa: BLE001 - isolated per-query partial resilience
                    return query_str, exc

        t0 = time.monotonic()
        outcomes = await asyncio.gather(*[_run_one(q) for q in candidates])
        batch_duration_ms = int((time.monotonic() - t0) * 1000)

        new_attempts = attempts_so_far
        succ_count = int(state.get("successful_search_count") or 0)
        fail_count = int(state.get("failed_search_count") or 0)
        retried_count = int(state.get("search_retried_count") or 0)
        credits = float(state.get("estimated_search_credits") or 0.0)
        prev_search_ms = int(state.get("search_duration_ms") or 0)

        tool_summaries = list(state.get("tool_summaries") or [])
        tool_call_count = int(state.get("tool_call_count") or 0)
        batch_payloads: list[dict[str, Any]] = []
        last_err_category: str | None = state.get("error_category")
        quota_or_auth_failed = False

        for query_str, outcome in outcomes:
            executed.append(query_str)
            if isinstance(outcome, SearchProviderResponse):
                new_attempts += outcome.attempts_used
                retried_count += outcome.retried_count
                credits += outcome.estimated_credits
                succ_count += 1
                tool_call_count += 1
                tool_summaries.append(
                    {
                        "tool_name": "search_web",
                        "status": "completed",
                        "duration_ms": outcome.duration_ms,
                        "safe_error_category": None,
                    }
                )
                clipped_results = [
                    {
                        "title": r.title,
                        "url": r.url,
                        "content": r.content[:max_excerpt_chars],
                        "score": r.score,
                        "published_date": r.published_date,
                    }
                    for r in outcome.results
                ]
                batch_payloads.append(
                    {
                        "provider": outcome.provider,
                        "query": outcome.query,
                        "search_depth": outcome.search_depth,
                        "results": clipped_results,
                        "attempts_used": outcome.attempts_used,
                        "retried_count": outcome.retried_count,
                        "duration_ms": outcome.duration_ms,
                        "retrieved_at": outcome.retrieved_at.isoformat(),
                        "estimated_credits": outcome.estimated_credits,
                        "provider_usage_credits": outcome.provider_usage_credits,
                    }
                )
            else:
                fail_count += 1
                tool_call_count += 1
                used = int(getattr(outcome, "attempts_used", 1))
                retries = int(getattr(outcome, "retried_count", 0))
                new_attempts += used
                retried_count += retries
                credits += float(used)
                err_cat = str(
                    getattr(outcome, "error_category", None)
                    or getattr(outcome, "error_code", None)
                    or type(outcome).__name__
                )
                last_err_category = err_cat
                if isinstance(
                    outcome, (SearchAuthenticationError, SearchQuotaError, SearchConfigurationError)
                ):
                    quota_or_auth_failed = True
                elif isinstance(outcome, SearchRateLimitError):
                    last_err_category = "search_rate_limited"
                tool_status = "timed_out" if "timeout" in err_cat else "failed"
                tool_summaries.append(
                    {
                        "tool_name": "search_web",
                        "status": tool_status,
                        "duration_ms": batch_duration_ms,
                        "safe_error_category": err_cat,
                    }
                )

        stages = list(state.get("research_stages_completed") or [])
        stages.append("Searching external sources")
        extra_retry_attempts = max(0, (new_attempts - attempts_so_far) - len(candidates))
        if search_limiter is not None and self._settings is not None and extra_retry_attempts > 0:
            await search_limiter.record_research_retry_usage(
                user_id=state["user_id"],
                attempts_used=extra_retry_attempts,
                search_depth=self._settings.research_search_depth,
            )
        return {
            "current_step": "execute_research_searches",
            "step_count": step_count,
            "executed_search_queries": executed,
            "pending_search_queries": [],
            "pending_search_results_batch": batch_payloads,
            "search_attempt_count": new_attempts,
            "successful_search_count": succ_count,
            "failed_search_count": fail_count,
            "search_retried_count": retried_count,
            "search_duration_ms": prev_search_ms + batch_duration_ms,
            "estimated_search_credits": round(credits, 2),
            "tool_summaries": tool_summaries,
            "tool_call_count": tool_call_count,
            "error_category": (
                last_err_category
                if (quota_or_auth_failed or (succ_count == 0 and fail_count > 0))
                else state.get("error_category")
            ),
            "should_continue_research": False
            if quota_or_auth_failed
            else state.get("should_continue_research", False),
            "research_stages_completed": stages,
        }

    async def normalize_research_evidence(self, state: AgentState) -> dict[str, Any]:
        """Validate URLs, canonicalize, deduplicate, and bound external evidence excerpts."""
        step_count = state.get("step_count", 0) + 1
        max_sources = self._settings.research_max_sources if self._settings else 12
        max_excerpt = self._settings.research_max_source_content_chars if self._settings else 2000

        raw_batch = list(state.get("pending_search_results_batch") or [])
        responses = [SearchProviderResponse.model_validate(item) for item in raw_batch]
        normalized_sources, new_dupes = normalize_and_deduplicate_sources(
            responses=responses,
            existing_sources=list(state.get("research_sources") or []),
            max_sources=max_sources,
            max_excerpt_chars=max_excerpt,
        )
        stages = list(state.get("research_stages_completed") or [])
        stages.append("Processing evidence")
        return {
            "current_step": "normalize_research_evidence",
            "step_count": step_count,
            "research_sources": [s.model_dump() for s in normalized_sources],
            "duplicate_source_count": int(state.get("duplicate_source_count") or 0) + new_dupes,
            "pending_search_results_batch": [],
            "research_iteration": int(state.get("research_iteration") or 0) + 1,
            "research_stages_completed": stages,
        }

    async def assess_evidence_coverage(self, state: AgentState) -> dict[str, Any]:
        """Evaluate coverage vs. remaining search/iteration/deadline budgets."""
        step_count = state.get("step_count", 0) + 1
        iteration = int(state.get("research_iteration") or 0)
        max_iterations = self._settings.research_max_iterations if self._settings else 2
        max_calls = self._settings.research_max_search_calls if self._settings else 4
        attempts = int(state.get("search_attempt_count") or 0)
        sources_raw = list(state.get("research_sources") or [])
        err_cat = state.get("error_category") or ""
        remaining_s = self._remaining_deadline(state)
        stages = list(state.get("research_stages_completed") or [])

        # Skip redundant coverage LLM call if no sources or budget cannot sustain another loop.
        if (
            not sources_raw
            or iteration >= max_iterations
            or attempts >= max_calls
            or err_cat in ("search_authentication_failed", "search_quota_exhausted")
            or (remaining_s is not None and remaining_s < 28.0)
        ):
            stages.append("Checking research coverage")
            return {
                "current_step": "assess_evidence_coverage",
                "step_count": step_count,
                "should_continue_research": False,
                "pending_search_queries": [],
                "research_stages_completed": stages,
            }

        sources = [NormalizedResearchSource.model_validate(s) for s in sources_raw]
        max_ctx = min(12000, self._settings.research_max_context_chars if self._settings else 24000)
        evidence_block = format_research_evidence_block(sources, max_context_chars=max_ctx)
        questions = list(state.get("research_questions") or [state["user_input"]])
        executed = list(state.get("executed_search_queries") or [])
        max_additional = min(
            self._settings.research_max_queries_per_iteration if self._settings else 2,
            max(1, max_calls - attempts),
        )

        msgs = RESEARCH_COVERAGE_ASSESSMENT_PROMPT.format_messages(
            max_additional_queries=max_additional,
            objective=sanitize_research_delimiters(
                state.get("research_objective") or state["user_input"]
            ),
            questions_block="\n".join(f"- {sanitize_research_delimiters(q)}" for q in questions),
            executed_queries_block="\n".join(f"- {q}" for q in executed) or "None",
            evidence_block=evidence_block,
        )
        try:
            res = await self._gateway.ainvoke_structured(
                msgs,
                schema=ResearchEvidenceAssessment,
                run_id=state["run_id"],
                deadline_monotonic=state.get("deadline_monotonic"),
                attempt_timeout_seconds=15.0,
            )
            assessment = ResearchEvidenceAssessment.model_validate(res.parsed)
            executed_lower = {q.lower() for q in executed}
            usable_queries = [
                normalize_search_query(q)
                for q in assessment.additional_search_queries
                if len(normalize_search_query(q)) >= 2
                and normalize_search_query(q).lower() not in executed_lower
                and detect_sensitive_query(normalize_search_query(q)) is None
            ][:max_additional]

            can_continue = bool(
                assessment.should_continue
                and usable_queries
                and (iteration < max_iterations)
                and (attempts < max_calls)
            )
            stages.append("Checking research coverage")
            return {
                "current_step": "assess_evidence_coverage",
                "step_count": step_count,
                "evidence_coverage": assessment.model_dump(),
                "unanswered_questions": list(assessment.unanswered_questions),
                "pending_search_queries": usable_queries if can_continue else [],
                "should_continue_research": can_continue,
                "research_stages_completed": stages,
                "provider_used": res.provider,
                "model_used": res.model,
                "fallback_used": state.get("fallback_used", False) or res.fallback_used,
                "token_usage": _merge_token_usage(state.get("token_usage", {}), res.token_usage),
            }
        except (ExternalServiceError, AppError):
            # Proceed cleanly to synthesis using already collected evidence.
            stages.append("Checking research coverage")
            return {
                "current_step": "assess_evidence_coverage",
                "step_count": step_count,
                "should_continue_research": False,
                "pending_search_queries": [],
                "research_stages_completed": stages,
            }

    async def refine_search_queries(self, state: AgentState) -> dict[str, Any]:
        """Prepare iteration-2 targeted queries while strictly enforcing budget & deduplication."""
        step_count = state.get("step_count", 0) + 1
        max_calls = self._settings.research_max_search_calls if self._settings else 4
        max_queries = self._settings.research_max_queries_per_iteration if self._settings else 2
        remaining_calls = max(0, max_calls - int(state.get("search_attempt_count") or 0))
        executed_lower = {q.lower() for q in (state.get("executed_search_queries") or [])}
        refined: list[str] = []
        for q in state.get("pending_search_queries") or []:
            norm_q = normalize_search_query(str(q))
            if (
                len(norm_q) >= 2
                and norm_q.lower() not in executed_lower
                and detect_sensitive_query(norm_q) is None
            ):
                executed_lower.add(norm_q.lower())
                refined.append(norm_q)
            if len(refined) >= min(max_queries, remaining_calls):
                break
        stages = list(state.get("research_stages_completed") or [])
        stages.append("Performing additional research")
        return {
            "current_step": "refine_search_queries",
            "step_count": step_count,
            "pending_search_queries": refined,
            "unanswered_questions": [],
            "should_continue_research": False,
            "research_stages_completed": stages,
        }

    async def generate_research_report(self, state: AgentState) -> dict[str, Any]:
        """Synthesize structured ResearchReportOutput grounded strictly in collected sources."""
        step_count = state.get("step_count", 0) + 1
        sources_raw = list(state.get("research_sources") or [])
        objective = str(state.get("research_objective") or state["user_input"])[:500]
        failed_searches = int(state.get("failed_search_count") or 0)
        unanswered = list(state.get("unanswered_questions") or [])
        stages = list(state.get("research_stages_completed") or [])

        if not sources_raw:
            is_provider_failure = failed_searches > 0
            if state.get("error_category") == "search_authentication_failed":
                reason = "External search authentication failed; no sources could be retrieved."
            elif state.get("error_category") == "search_quota_exhausted":
                reason = (
                    "External search quota or credits are exhausted; "
                    "no sources could be retrieved."
                )
            elif is_provider_failure:
                reason = (
                    "External web search provider was unavailable or timed out "
                    "before returning sources."
                )
            else:
                reason = (
                    "External web searches returned zero verifiable public sources for this query."
                )
            status_val = (
                ResearchReportStatus.FAILED
                if is_provider_failure and (state.get("successful_search_count") or 0) == 0
                else ResearchReportStatus.INSUFFICIENT_EVIDENCE
            )
            fallback_report = ResearchReportOutput(
                title=f"Insufficient Evidence: {objective[:120]}",
                objective=objective,
                executive_summary=reason,
                key_findings=[],
                sections=[],
                comparison=[],
                conclusion=(
                    "No grounded conclusions can be drawn because zero verified external "
                    "search sources were collected."
                ),
                recommendations=[],
                limitations=[reason, "No ungrounded model knowledge was substituted."],
                unanswered_questions=list(state.get("research_questions") or [objective]),
                citations=[],
                status=status_val,
            )
            stages.append("Generating report")
            return {
                "current_step": "generate_research_report",
                "step_count": step_count,
                "research_report": fallback_report.model_dump(mode="json"),
                "research_status": status_val.value,
                "final_response": render_research_report_markdown(fallback_report, []),
                "research_stages_completed": stages,
            }

        sources = [NormalizedResearchSource.model_validate(s) for s in sources_raw]
        evidence_block, supplied_ids = pack_research_evidence_with_ids(
            sources,
            max_context_chars=(
                self._settings.research_max_context_chars if self._settings else 24000
            ),
        )
        available_ids = ", ".join(supplied_ids)
        plan_dict = dict(state.get("research_plan") or {})
        expected_sections = ", ".join(plan_dict.get("expected_report_sections") or []) or (
            "Overview, Detailed Analysis"
        )
        msgs = RESEARCH_REPORT_PROMPT.format_messages(
            available_source_ids=available_ids,
            expected_sections=expected_sections,
            unanswered_questions=", ".join(unanswered) or "None noted",
            failed_search_count=failed_searches,
            user_input=sanitize_research_delimiters(state["user_input"]),
            prior_report_context=sanitize_research_delimiters(
                state.get("prior_report_context") or "None"
            ),
            evidence_block=evidence_block,
        )
        max_report_tokens = self._settings.research_max_report_tokens if self._settings else 4096
        try:
            gen_started = time.monotonic()
            res = await self._gateway.ainvoke_structured(
                msgs,
                schema=ResearchReportOutput,
                run_id=state["run_id"],
                max_tokens=max_report_tokens,
                deadline_monotonic=state.get("deadline_monotonic"),
                attempt_timeout_seconds=25.0,
            )
            gen_ms = int((time.monotonic() - gen_started) * 1000)
            report = ResearchReportOutput.model_validate(res.parsed)
            if (
                failed_searches > 0 or unanswered
            ) and report.status == ResearchReportStatus.COMPLETED:
                report.status = ResearchReportStatus.PARTIAL
            stages.append("Generating report")
            return {
                "current_step": "generate_research_report",
                "step_count": step_count,
                "research_report": report.model_dump(mode="json"),
                "research_status": report.status.value,
                "supplied_source_ids": supplied_ids,
                "generation_duration_ms": gen_ms,
                "research_stages_completed": stages,
                "provider_used": res.provider,
                "model_used": res.model,
                "fallback_used": state.get("fallback_used", False) or res.fallback_used,
                "token_usage": _merge_token_usage(state.get("token_usage", {}), res.token_usage),
            }
        except (ExternalServiceError, AppError) as exc:
            category = getattr(exc, "error_category", exc.error_code)
            return {
                "current_step": "generate_research_report",
                "step_count": step_count,
                "error": exc.message,
                "error_category": category,
                "research_status": ResearchReportStatus.FAILED.value,
            }

    async def validate_research_citations(self, state: AgentState) -> dict[str, Any]:
        """Validate SRC-* provenance and perform at most 1 repair or deterministic cleanup."""
        step_count = state.get("step_count", 0) + 1
        sources_raw = list(state.get("research_sources") or [])
        report_raw = state.get("research_report") or {}
        stages = list(state.get("research_stages_completed") or [])

        if not sources_raw or not report_raw:
            stages.append("Validating citations")
            return {
                "current_step": "validate_research_citations",
                "step_count": step_count,
                "research_stages_completed": stages,
            }

        sources = [NormalizedResearchSource.model_validate(s) for s in sources_raw]
        report = ResearchReportOutput.model_validate(report_raw)
        supplied_raw = list(state.get("supplied_source_ids") or [])
        supplied_set = {s.upper() for s in supplied_raw if s.strip()} if supplied_raw else None
        validation = validate_and_resolve_research_citations(
            report=report,
            sources=sources,
            supplied_source_ids=supplied_set,
        )

        redact_pii = self._settings.guardrails_redact_output_pii if self._settings else False

        if validation.is_valid:
            report.citations = validation.valid_source_ids
            sanitized_report, red_cnt = _sanitize_research_report(report, redact_pii=redact_pii)
            stages.append("Validating citations")
            return {
                "current_step": "validate_research_citations",
                "step_count": step_count,
                "research_report": sanitized_report.model_dump(mode="json"),
                "research_status": sanitized_report.status.value,
                "final_response": render_research_report_markdown(sanitized_report, sources),
                "research_stages_completed": stages,
                "output_redacted_count": int(state.get("output_redacted_count") or 0) + red_cnt,
            }

        remaining_s = self._remaining_deadline(state)
        if not state.get("research_citation_correction_used", False) and (
            remaining_s is None or remaining_s >= 10.0
        ):
            filtered_sources = (
                [s for s in sources if s.source_id.upper() in supplied_set]
                if supplied_set is not None
                else sources
            )
            available_ids = ", ".join(s.source_id for s in filtered_sources)
            evidence_block = format_research_evidence_block(
                filtered_sources,
                max_context_chars=(
                    self._settings.research_max_context_chars if self._settings else 24000
                ),
            )
            corr_msgs = RESEARCH_CITATION_CORRECTION_PROMPT.format_messages(
                validation_error=validation.reason or "Invalid or missing SRC citations",
                available_source_ids=available_ids,
                user_input=sanitize_research_delimiters(state["user_input"]),
                evidence_block=evidence_block,
            )
            try:
                corr_res = await self._gateway.ainvoke_structured(
                    corr_msgs,
                    schema=ResearchReportOutput,
                    run_id=state["run_id"],
                    max_repair_attempts=0,
                    max_tokens=(
                        self._settings.research_max_report_tokens if self._settings else 4096
                    ),
                    deadline_monotonic=state.get("deadline_monotonic"),
                    attempt_timeout_seconds=12.0,
                )
                corr_report = ResearchReportOutput.model_validate(corr_res.parsed)
                recheck = validate_and_resolve_research_citations(
                    report=corr_report,
                    sources=sources,
                    supplied_source_ids=supplied_set,
                )
                if recheck.is_valid:
                    corr_report.citations = recheck.valid_source_ids
                    sanitized_corr, red_cnt = _sanitize_research_report(
                        corr_report, redact_pii=redact_pii
                    )
                    stages.append("Validating citations")
                    return {
                        "current_step": "validate_research_citations",
                        "step_count": step_count,
                        "research_citation_correction_used": True,
                        "research_report": sanitized_corr.model_dump(mode="json"),
                        "research_status": sanitized_corr.status.value,
                        "final_response": render_research_report_markdown(
                            sanitized_corr, sources
                        ),
                        "token_usage": _merge_token_usage(
                            state.get("token_usage", {}), corr_res.token_usage
                        ),
                        "research_stages_completed": stages,
                        "output_redacted_count": int(state.get("output_redacted_count") or 0)
                        + red_cnt,
                    }
                report = corr_report
            except (ExternalServiceError, AppError):
                pass

        cleaned_report = apply_deterministic_citation_cleanup(
            report=report,
            sources=sources,
            supplied_source_ids=supplied_set,
        )
        sanitized_cleaned, red_cnt = _sanitize_research_report(
            cleaned_report, redact_pii=redact_pii
        )
        stages.append("Validating citations")
        return {
            "current_step": "validate_research_citations",
            "step_count": step_count,
            "research_citation_correction_used": True,
            "research_report": sanitized_cleaned.model_dump(mode="json"),
            "research_status": sanitized_cleaned.status.value,
            "final_response": render_research_report_markdown(sanitized_cleaned, sources),
            "research_stages_completed": stages,
            "output_redacted_count": int(state.get("output_redacted_count") or 0) + red_cnt,
        }

    async def persist_research_report(self, state: AgentState) -> dict[str, Any]:
        """Persist ResearchReport and ResearchSource records idempotently for this run."""
        step_count = state.get("step_count", 0) + 1
        auth_ok, auth_err, auth_code = await self._check_user_authorized(state.get("user_id"))
        if not auth_ok:
            return {
                "current_step": "persist_research_report",
                "step_count": step_count,
                "error": auth_err,
                "error_category": auth_code,
                "research_status": ResearchReportStatus.FAILED.value,
            }
        stages = list(state.get("research_stages_completed") or [])
        report_raw = state.get("research_report")
        if self._research_service is None or not report_raw:
            stages.append("Saving report")
            return {
                "current_step": "persist_research_report",
                "step_count": step_count,
                "research_stages_completed": stages,
            }

        sources = [
            NormalizedResearchSource.model_validate(s)
            for s in (state.get("research_sources") or [])
        ]
        report_output = ResearchReportOutput.model_validate(report_raw)
        plan_raw = dict(state.get("research_plan") or {})
        conv_raw = state.get("conversation_id")
        duration_estimate = int(state.get("search_duration_ms") or 0) + int(
            state.get("generation_duration_ms") or 0
        )

        persisted = await self._research_service.persist_report(
            owner_user_id=uuid.UUID(state["user_id"]),
            conversation_id=uuid.UUID(conv_raw) if conv_raw else None,
            agent_run_id=uuid.UUID(state["run_id"]),
            objective=str(state.get("research_objective") or state["user_input"])[:600],
            report_output=report_output,
            research_plan=plan_raw,
            sources=sources,
            search_attempt_count=int(state.get("search_attempt_count") or 0),
            successful_search_count=int(state.get("successful_search_count") or 0),
            failed_search_count=int(state.get("failed_search_count") or 0),
            research_iteration_count=int(state.get("research_iteration") or 0),
            estimated_search_credits=float(state.get("estimated_search_credits") or 0.0),
            duration_ms=duration_estimate,
        )
        stages.append("Saving report")
        return {
            "current_step": "persist_research_report",
            "step_count": step_count,
            "research_report_id": str(persisted.id),
            "research_duration_ms": duration_estimate,
            "research_stages_completed": stages,
        }

    async def handle_insufficient_evidence(self, state: AgentState) -> dict[str, Any]:
        """Return an explicit, honest response without falling back to ungrounded knowledge."""
        status_key = state.get("knowledge_status") or "insufficient_evidence"
        msg = INSUFFICIENT_EVIDENCE_MESSAGES.get(
            status_key,
            INSUFFICIENT_EVIDENCE_MESSAGES["insufficient_evidence"],
        )
        return {
            "current_step": "handle_insufficient_evidence",
            "step_count": state.get("step_count", 0) + 1,
            "answer_status": AnswerStatus.INSUFFICIENT_EVIDENCE.value,
            "citations": [],
            "citation_ids": [],
            "final_response": msg,
        }

    async def handle_unavailable_intent(self, state: AgentState) -> dict[str, Any]:
        """Respond honestly for future-phase intents without invoking unavailable agents."""
        intent = state.get("intent") or IntentType.UNSUPPORTED.value
        message = _UNAVAILABLE_MESSAGES.get(
            intent,
            _UNAVAILABLE_MESSAGES[IntentType.UNSUPPORTED.value],
        )
        return {
            "current_step": "handle_unavailable_intent",
            "step_count": state.get("step_count", 0) + 1,
            "final_response": message,
        }

    async def handle_execution_limit(self, state: AgentState) -> dict[str, Any]:
        """Return an explicit safe terminal message when step or tool budget is exhausted."""
        step_limit_hit = state.get("step_count", 0) >= state.get("max_steps", 10)
        category = state.get("error_category") or (
            "max_steps_exceeded" if step_limit_hit else "max_tool_calls_exceeded"
        )
        msg = (
            "Execution stopped because the workflow reached its maximum configured "
            "tool call or step budget before completing all requested operations. "
            "Please narrow your request and try again."
        )
        logger.warning(
            "Agent workflow reached execution limit",
            extra={
                "run_id": state["run_id"],
                "error_category": category,
                "step_count": state.get("step_count", 0),
                "tool_call_count": state.get("tool_call_count", 0),
            },
        )
        return {
            "current_step": "handle_execution_limit",
            "step_count": state.get("step_count", 0) + 1,
            "limit_reached": True,
            "error_category": category,
            "final_response": msg,
        }

    async def handle_error(self, state: AgentState) -> dict[str, Any]:
        """Produce a safe non-sensitive fallback message when workflow execution fails."""
        raw_msg = state.get("error") or "Unable to complete your request at this time."
        out_decision = evaluate_output_guardrails(
            raw_msg,
            redact_pii=self._settings.guardrails_redact_output_pii if self._settings else False,
        )
        safe_msg = out_decision.sanitized_text or "Unable to complete your request at this time."
        return {
            "current_step": "handle_error",
            "step_count": state.get("step_count", 0) + 1,
            "final_response": safe_msg,
            "output_redacted_count": int(state.get("output_redacted_count") or 0)
            + out_decision.redaction_count,
        }

    async def format_final_response(self, state: AgentState) -> dict[str, Any]:
        """Sanitize final_response against leaks and mirror into persistent conversation."""
        existing = (state.get("final_response") or "").strip()
        final_text = existing
        if not final_text:
            for msg in reversed(state.get("messages", [])):
                if isinstance(msg, AIMessage):
                    candidate = _extract_ai_text(msg)
                    if candidate:
                        final_text = candidate
                        break
        if not final_text:
            final_text = "I completed the tool steps, but no summary text was produced."

        out_decision = evaluate_output_guardrails(
            final_text,
            redact_pii=self._settings.guardrails_redact_output_pii if self._settings else False,
        )
        safe_text = out_decision.sanitized_text or final_text
        total_redacted = int(state.get("output_redacted_count") or 0) + out_decision.redaction_count

        messages_list = list(state.get("messages", []))
        last_msg = messages_list[-1] if messages_list else None
        already_recorded = (
            isinstance(last_msg, AIMessage)
            and not getattr(last_msg, "tool_calls", None)
            and _extract_ai_text(last_msg) == safe_text
        )
        update: dict[str, Any] = {
            "current_step": "format_final_response",
            "final_response": safe_text,
            "output_redacted_count": total_redacted,
        }
        if not already_recorded:
            update["messages"] = [AIMessage(content=safe_text)]
        return update
