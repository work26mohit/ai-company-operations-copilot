"""Compiled Phase 3 LangGraph StateGraph with conditional routing and step bounds."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any, cast

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph

from app.agents.nodes import CopilotGraphNodes
from app.agents.schemas import AnswerStatus, IntentType
from app.agents.state import AgentState
from app.core.config import Settings
from app.llm.gateway import LiteLLMGateway
from app.observability import ObservabilityTracer, SpanKind, SpanStatus, get_current_tracer
from app.repositories.document_repository import DocumentRepository
from app.retrieval.hybrid_retriever import HybridRetrieverService
from app.tools.registry import ToolRegistry

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Coroutine

    from app.db.redis import RedisManager
    from app.integrations.search.base import ExternalSearchProvider
    from app.services.approval_service import ApprovalService
    from app.services.research_service import ResearchService

_APPROVAL_REQUIRED_TOOL_NAMES = frozenset({"request_refund", "create_support_ticket"})


def route_after_validation(state: AgentState) -> str:
    """Route to intent classification or error handler."""
    if state.get("error"):
        return "handle_error"
    return "classify_intent"


def route_by_intent(state: AgentState) -> str:
    """Route general, knowledge, operations, and Phase 7 research workflows."""
    if state.get("error"):
        return "handle_error"
    intent = state.get("intent")
    if intent == IntentType.GENERAL.value:
        return "generate_response"
    if intent == IntentType.KNOWLEDGE.value:
        return "prepare_knowledge_query"
    if intent == IntentType.OPERATIONS.value:
        return "operations_agent"
    if intent == IntentType.RESEARCH.value:
        return "initialize_research"
    return "handle_unavailable_intent"


def route_after_retrieval(state: AgentState) -> str:
    """Route to evidence validation, insufficient-evidence notice, or error handler."""
    if state.get("error"):
        return "handle_error"
    if not state.get("has_accessible_documents") or not state.get("evidence_items"):
        return "handle_insufficient_evidence"
    return "validate_retrieved_evidence"


def route_after_evidence_validation(state: AgentState) -> str:
    """Ensure evidence sufficiency and step budget before grounded answer generation."""
    if state.get("step_count", 0) >= state.get("max_steps", 10):
        return "handle_execution_limit"
    if not state.get("evidence_sufficient"):
        return "handle_insufficient_evidence"
    return "generate_grounded_answer"


def route_after_grounded_generation(state: AgentState) -> str:
    """Route grounded answers through deterministic citation validation."""
    if state.get("error"):
        return "handle_error"
    if state.get("step_count", 0) >= state.get("max_steps", 10):
        return "handle_execution_limit"
    if state.get("answer_status") == AnswerStatus.INSUFFICIENT_EVIDENCE.value:
        return "handle_insufficient_evidence"
    return "validate_citations"


def route_after_citation_validation(state: AgentState) -> str:
    """Accept verified grounded citations or terminate safely on insufficient evidence."""
    if state.get("error"):
        return "handle_error"
    if state.get("knowledge_status") in ("citation_validation_failed", "insufficient_evidence"):
        return "handle_insufficient_evidence"
    return "format_final_response"


def route_after_generation(state: AgentState) -> str:
    """Route to controlled tool execution when requested and within bounds."""
    if state.get("error"):
        return "handle_error"
    tool_calls = state.get("tool_calls") or []
    if tool_calls:
        if state.get("tool_call_count", 0) < state.get("max_tool_calls", 4) and state.get(
            "step_count", 0
        ) < state.get("max_steps", 10):
            return "execute_tools"
        return "handle_execution_limit"
    return "format_final_response"


def route_after_tools(state: AgentState) -> str:
    """Loop back to model generation unless tool, deadline, or step budget is exhausted."""
    if state.get("error"):
        return "handle_error"
    if state.get("limit_reached") or state.get("step_count", 0) >= state.get("max_steps", 14):
        return "handle_execution_limit"
    return "generate_response"


def route_after_operations_agent(state: AgentState) -> str:
    """Route Operations Agent turn to read-only tools, HITL approval proposal, or validation."""
    if state.get("error"):
        return "handle_error"
    tool_calls = state.get("tool_calls") or []
    if tool_calls:
        has_approval_tool = any(
            str(call.get("name") or "") in _APPROVAL_REQUIRED_TOOL_NAMES for call in tool_calls
        )
        if has_approval_tool:
            if state.get("step_count", 0) < state.get("max_steps", 14):
                return "validate_action_proposal"
            return "handle_execution_limit"
        if state.get("tool_call_count", 0) < state.get("max_tool_calls", 6) and state.get(
            "step_count", 0
        ) < state.get("max_steps", 14):
            return "operations_execute_tools"
        return "handle_execution_limit"
    return "validate_operations_response"


def route_after_proposal_validation(state: AgentState) -> str:
    """Route valid proposals to persistence + interrupt, or return clean validation explanation."""
    if state.get("error"):
        return "handle_error"
    if state.get("proposal_error") or not state.get("proposed_action"):
        return "format_final_response"
    return "prepare_approval_request"


def route_after_approval_decision(state: AgentState) -> str:
    """Route approved decisions through live DB revalidation, otherwise format terminal state."""
    if state.get("approval_valid"):
        return "revalidate_business_action"
    return "format_action_result"


def route_after_revalidation(state: AgentState) -> str:
    """Execute approved write action only when live business revalidation passes."""
    if state.get("approval_valid"):
        return "execute_approved_action"
    return "format_action_result"


def route_after_operations_tools(state: AgentState) -> str:
    """Loop Operations Agent back after tool execution unless budget/deadline exhausted."""
    if state.get("error"):
        return "handle_error"
    if state.get("limit_reached") or state.get("step_count", 0) >= state.get("max_steps", 14):
        return "handle_execution_limit"
    return "operations_agent"


def route_after_research_init(state: AgentState) -> str:
    """Proceed to planning when search provider is ready, otherwise return honest notice."""
    if state.get("error"):
        return "handle_error"
    if state.get("research_status") == "failed":
        return "format_final_response"
    return "plan_research"


def route_after_research_plan_llm(state: AgentState) -> str:
    """Validate LLM research plan unless provider failed."""
    if state.get("error"):
        return "handle_error"
    return "validate_research_plan"


def route_after_research_plan_validation(state: AgentState) -> str:
    """Route validated plan either to follow-up synthesis or bounded web searches."""
    if state.get("error"):
        return "handle_error"
    if not state.get("research_requires_new_search", True) and state.get("prior_report_context"):
        return "answer_research_followup"
    return "execute_research_searches"


def route_after_research_followup(state: AgentState) -> str:
    """Format follow-up answer or route error cleanly."""
    if state.get("error"):
        return "handle_error"
    return "format_final_response"


def conditional_research_router(state: AgentState) -> str:
    """Route either to a bounded second research iteration or structured report generation."""
    if state.get("error"):
        return "handle_error"
    if state.get("should_continue_research") and state.get("pending_search_queries"):
        return "refine_search_queries"
    return "generate_research_report"


def route_after_research_generation(state: AgentState) -> str:
    """Validate SRC-* report citations or route provider failure cleanly."""
    if state.get("error"):
        return "handle_error"
    return "validate_research_citations"


def _wrap_node(
    node_name: str,
    fn: Callable[[AgentState], Awaitable[dict[str, Any]]],
    *,
    tracer: ObservabilityTracer | None,
) -> Callable[[AgentState], Coroutine[Any, Any, dict[str, Any]]]:
    """Wrap a LangGraph node callable in a Stage 1 observability child span."""

    async def _wrapped(state: AgentState) -> dict[str, Any]:
        active_tracer = tracer or get_current_tracer()
        if active_tracer is None:
            return await fn(state)
        kind = (
            SpanKind.APPROVAL_EVENT
            if node_name
            in ("prepare_approval_request", "await_human_approval", "validate_approval_decision")
            else SpanKind.WORKFLOW_NODE
        )
        approval_id_val = (
            str(state["approval_request_id"]) if state.get("approval_request_id") else None
        )
        with active_tracer.start_span(
            f"node.{node_name}",
            kind=kind,
            agent_run_id=state.get("run_id"),
            user_id=state.get("user_id"),
            conversation_id=state.get("conversation_id"),
            approval_id=approval_id_val,
            attributes={"node_name": node_name, "intent": state.get("intent")},
        ) as scope:
            try:
                out = await fn(state)
                if isinstance(out, dict):
                    if out.get("approval_request_id"):
                        scope.approval_id = str(out["approval_request_id"])
                    if out.get("error_category"):
                        scope.mark_error(error_category=str(out["error_category"]))
                return out
            except BaseException as exc:
                if type(exc).__name__ == "GraphInterrupt":
                    scope.mark_error(
                        status=SpanStatus.INTERRUPTED,
                        error_category="hitl_interrupt",
                    )
                raise

    return _wrapped


def build_copilot_graph(
    *,
    gateway: LiteLLMGateway,
    tool_registry: ToolRegistry,
    retriever: HybridRetrieverService | None = None,
    doc_repo: DocumentRepository | None = None,
    approval_service: ApprovalService | None = None,
    search_provider: ExternalSearchProvider | None = None,
    research_service: ResearchService | None = None,
    checkpointer: BaseCheckpointSaver[Any] | None = None,
    settings: Settings | None = None,
    redis_manager: RedisManager | None = None,
    on_research_routed: Callable[[float], Awaitable[None]] | None = None,
    authorize_user_fn: Callable[[uuid.UUID], Awaitable[None]] | None = None,
    tracer: ObservabilityTracer | None = None,
) -> Any:
    """Compile the Phase 8 LangGraph StateGraph with optional durable PostgreSQL checkpointer."""
    nodes = CopilotGraphNodes(
        gateway=gateway,
        tool_registry=tool_registry,
        retriever=retriever,
        doc_repo=doc_repo,
        approval_service=approval_service,
        search_provider=search_provider,
        research_service=research_service,
        settings=settings,
        redis_manager=redis_manager,
        on_research_routed=on_research_routed,
        authorize_user_fn=authorize_user_fn,
    )
    workflow = StateGraph(AgentState)

    node_specs: list[tuple[str, Callable[[AgentState], Awaitable[dict[str, Any]]]]] = [
        ("validate_input", nodes.validate_input),
        ("classify_intent", nodes.classify_intent),
        ("generate_response", nodes.generate_response),
        ("execute_tools", nodes.execute_tools),
        ("operations_agent", nodes.operations_agent),
        ("operations_execute_tools", nodes.operations_execute_tools),
        ("validate_operations_response", nodes.validate_operations_response),
        ("validate_action_proposal", nodes.validate_action_proposal),
        ("prepare_approval_request", nodes.prepare_approval_request),
        ("await_human_approval", nodes.await_human_approval),
        ("validate_approval_decision", nodes.validate_approval_decision),
        ("revalidate_business_action", nodes.revalidate_business_action),
        ("execute_approved_action", nodes.execute_approved_action),
        ("format_action_result", nodes.format_action_result),
        ("prepare_knowledge_query", nodes.prepare_knowledge_query),
        ("retrieve_knowledge_evidence", nodes.retrieve_knowledge_evidence),
        ("validate_retrieved_evidence", nodes.validate_retrieved_evidence),
        ("generate_grounded_answer", nodes.generate_grounded_answer),
        ("validate_citations", nodes.validate_citations),
        ("initialize_research", nodes.initialize_research),
        ("plan_research", nodes.plan_research),
        ("validate_research_plan", nodes.validate_research_plan),
        ("answer_research_followup", nodes.answer_research_followup),
        ("execute_research_searches", nodes.execute_research_searches),
        ("normalize_research_evidence", nodes.normalize_research_evidence),
        ("assess_evidence_coverage", nodes.assess_evidence_coverage),
        ("refine_search_queries", nodes.refine_search_queries),
        ("generate_research_report", nodes.generate_research_report),
        ("validate_research_citations", nodes.validate_research_citations),
        ("persist_research_report", nodes.persist_research_report),
        ("handle_insufficient_evidence", nodes.handle_insufficient_evidence),
        ("handle_unavailable_intent", nodes.handle_unavailable_intent),
        ("handle_execution_limit", nodes.handle_execution_limit),
        ("handle_error", nodes.handle_error),
        ("format_final_response", nodes.format_final_response),
    ]
    for node_name, node_fn in node_specs:
        workflow.add_node(
            node_name,
            cast(Any, _wrap_node(node_name, node_fn, tracer=tracer)),
        )

    workflow.add_edge(START, "validate_input")
    workflow.add_conditional_edges(
        "validate_input",
        route_after_validation,
        {
            "classify_intent": "classify_intent",
            "handle_error": "handle_error",
        },
    )
    workflow.add_conditional_edges(
        "classify_intent",
        route_by_intent,
        {
            "generate_response": "generate_response",
            "prepare_knowledge_query": "prepare_knowledge_query",
            "operations_agent": "operations_agent",
            "initialize_research": "initialize_research",
            "handle_unavailable_intent": "handle_unavailable_intent",
            "handle_error": "handle_error",
        },
    )
    workflow.add_conditional_edges(
        "initialize_research",
        route_after_research_init,
        {
            "plan_research": "plan_research",
            "format_final_response": "format_final_response",
            "handle_error": "handle_error",
        },
    )
    workflow.add_conditional_edges(
        "plan_research",
        route_after_research_plan_llm,
        {
            "validate_research_plan": "validate_research_plan",
            "handle_error": "handle_error",
        },
    )
    workflow.add_conditional_edges(
        "validate_research_plan",
        route_after_research_plan_validation,
        {
            "answer_research_followup": "answer_research_followup",
            "execute_research_searches": "execute_research_searches",
            "handle_error": "handle_error",
        },
    )
    workflow.add_conditional_edges(
        "answer_research_followup",
        route_after_research_followup,
        {
            "format_final_response": "format_final_response",
            "handle_error": "handle_error",
        },
    )
    workflow.add_edge("execute_research_searches", "normalize_research_evidence")
    workflow.add_edge("normalize_research_evidence", "assess_evidence_coverage")
    workflow.add_conditional_edges(
        "assess_evidence_coverage",
        conditional_research_router,
        {
            "refine_search_queries": "refine_search_queries",
            "generate_research_report": "generate_research_report",
            "handle_error": "handle_error",
        },
    )
    workflow.add_edge("refine_search_queries", "execute_research_searches")
    workflow.add_conditional_edges(
        "generate_research_report",
        route_after_research_generation,
        {
            "validate_research_citations": "validate_research_citations",
            "handle_error": "handle_error",
        },
    )
    workflow.add_edge("validate_research_citations", "persist_research_report")
    workflow.add_edge("persist_research_report", "format_final_response")
    workflow.add_edge("prepare_knowledge_query", "retrieve_knowledge_evidence")
    workflow.add_conditional_edges(
        "retrieve_knowledge_evidence",
        route_after_retrieval,
        {
            "validate_retrieved_evidence": "validate_retrieved_evidence",
            "handle_insufficient_evidence": "handle_insufficient_evidence",
            "handle_error": "handle_error",
        },
    )
    workflow.add_conditional_edges(
        "validate_retrieved_evidence",
        route_after_evidence_validation,
        {
            "generate_grounded_answer": "generate_grounded_answer",
            "handle_insufficient_evidence": "handle_insufficient_evidence",
            "handle_execution_limit": "handle_execution_limit",
        },
    )
    workflow.add_conditional_edges(
        "generate_grounded_answer",
        route_after_grounded_generation,
        {
            "validate_citations": "validate_citations",
            "handle_insufficient_evidence": "handle_insufficient_evidence",
            "handle_execution_limit": "handle_execution_limit",
            "handle_error": "handle_error",
        },
    )
    workflow.add_conditional_edges(
        "validate_citations",
        route_after_citation_validation,
        {
            "format_final_response": "format_final_response",
            "handle_insufficient_evidence": "handle_insufficient_evidence",
            "handle_error": "handle_error",
        },
    )
    workflow.add_conditional_edges(
        "generate_response",
        route_after_generation,
        {
            "execute_tools": "execute_tools",
            "format_final_response": "format_final_response",
            "handle_execution_limit": "handle_execution_limit",
            "handle_error": "handle_error",
        },
    )
    workflow.add_conditional_edges(
        "execute_tools",
        route_after_tools,
        {
            "generate_response": "generate_response",
            "handle_execution_limit": "handle_execution_limit",
            "handle_error": "handle_error",
        },
    )
    workflow.add_conditional_edges(
        "operations_agent",
        route_after_operations_agent,
        {
            "operations_execute_tools": "operations_execute_tools",
            "validate_action_proposal": "validate_action_proposal",
            "validate_operations_response": "validate_operations_response",
            "handle_execution_limit": "handle_execution_limit",
            "handle_error": "handle_error",
        },
    )
    workflow.add_conditional_edges(
        "operations_execute_tools",
        route_after_operations_tools,
        {
            "operations_agent": "operations_agent",
            "handle_execution_limit": "handle_execution_limit",
            "handle_error": "handle_error",
        },
    )
    workflow.add_conditional_edges(
        "validate_action_proposal",
        route_after_proposal_validation,
        {
            "prepare_approval_request": "prepare_approval_request",
            "format_final_response": "format_final_response",
            "handle_error": "handle_error",
        },
    )
    workflow.add_edge("prepare_approval_request", "await_human_approval")
    workflow.add_edge("await_human_approval", "validate_approval_decision")
    workflow.add_conditional_edges(
        "validate_approval_decision",
        route_after_approval_decision,
        {
            "revalidate_business_action": "revalidate_business_action",
            "format_action_result": "format_action_result",
        },
    )
    workflow.add_conditional_edges(
        "revalidate_business_action",
        route_after_revalidation,
        {
            "execute_approved_action": "execute_approved_action",
            "format_action_result": "format_action_result",
        },
    )
    workflow.add_edge("execute_approved_action", "format_action_result")
    workflow.add_edge("format_action_result", "format_final_response")
    workflow.add_edge("validate_operations_response", "format_final_response")
    workflow.add_edge("handle_insufficient_evidence", "format_final_response")
    workflow.add_edge("handle_unavailable_intent", "format_final_response")
    workflow.add_edge("handle_execution_limit", "format_final_response")
    workflow.add_edge("handle_error", "format_final_response")
    workflow.add_edge("format_final_response", END)

    return workflow.compile(checkpointer=checkpointer)
