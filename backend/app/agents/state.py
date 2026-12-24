"""Typed LangGraph workflow state definition without secrets or auth credentials."""

from __future__ import annotations

from typing import Annotated, Any, NotRequired, TypedDict

from langchain_core.messages import AnyMessage
from langgraph.graph.message import add_messages


class AgentState(TypedDict):
    """Typed state passed across Phase 3 LangGraph workflow nodes."""

    messages: Annotated[list[AnyMessage], add_messages]
    request_id: str | None
    run_id: str
    user_id: str
    user_role: str
    user_input: str

    intent: str | None
    intent_confidence: float | None
    intent_reason: str | None

    current_step: str
    tool_calls: list[dict[str, Any]]
    tool_results: list[dict[str, Any]]
    tool_summaries: list[dict[str, Any]]
    final_response: str | None

    provider_used: str | None
    model_used: str | None
    fallback_used: bool
    limit_reached: bool
    error: str | None
    error_category: str | None

    step_count: int
    tool_call_count: int
    token_usage: dict[str, int | None]

    max_steps: int
    max_tool_calls: int
    max_tool_result_chars: NotRequired[int]
    max_input_chars: int
    deadline_monotonic: NotRequired[float | None]

    # Phase 4: Knowledge Assistant workflow state (server-controlled metadata)
    knowledge_query: str | None
    knowledge_rewrites_used: int
    retrieval_mode: str | None
    retrieval_duration_ms: int | None
    retrieved_candidate_count: int | None
    evidence_items: list[dict[str, Any]]
    has_accessible_documents: bool | None
    documents_processing_count: int
    evidence_sufficient: bool
    answer_status: str | None
    citation_ids: list[str]
    citations: list[dict[str, Any]]
    generation_duration_ms: int | None
    citation_correction_used: bool
    knowledge_status: str | None

    # Phase 5: Business Operations Agent workflow state
    operations_status: NotRequired[str | None]
    business_references: NotRequired[list[dict[str, Any]]]

    # Phase 6: Persistent Conversations & HITL Approval workflow state
    conversation_id: NotRequired[str | None]
    thread_id: NotRequired[str | None]
    context_max_messages: NotRequired[int]
    context_max_chars: NotRequired[int]
    proposed_action: NotRequired[dict[str, Any] | None]
    proposal_error: NotRequired[str | None]
    approval_request_id: NotRequired[str | None]
    approval_decision: NotRequired[dict[str, Any] | None]
    approval_valid: NotRequired[bool]
    execution_outcome: NotRequired[str | None]
    pending_approval: NotRequired[dict[str, Any] | None]

    # Phase 7: Multi-Step Research Agent workflow state (reset per turn)
    research_objective: NotRequired[str | None]
    research_plan: NotRequired[dict[str, Any] | None]
    research_questions: NotRequired[list[str]]
    pending_search_queries: NotRequired[list[str]]
    pending_search_results_batch: NotRequired[list[dict[str, Any]]]
    executed_search_queries: NotRequired[list[str]]
    research_iteration: NotRequired[int]
    search_attempt_count: NotRequired[int]
    successful_search_count: NotRequired[int]
    failed_search_count: NotRequired[int]
    search_retried_count: NotRequired[int]
    duplicate_source_count: NotRequired[int]
    research_sources: NotRequired[list[dict[str, Any]]]
    evidence_coverage: NotRequired[dict[str, Any] | None]
    unanswered_questions: NotRequired[list[str]]
    should_continue_research: NotRequired[bool]
    research_requires_new_search: NotRequired[bool]
    prior_report_context: NotRequired[str | None]
    prior_report_sources: NotRequired[list[dict[str, Any]]]
    prior_research_report_id: NotRequired[str | None]
    research_status: NotRequired[str | None]
    research_report_id: NotRequired[str | None]
    research_report: NotRequired[dict[str, Any] | None]
    research_citation_correction_used: NotRequired[bool]
    research_planning_duration_ms: NotRequired[int | None]
    research_duration_ms: NotRequired[int | None]
    search_duration_ms: NotRequired[int | None]
    estimated_search_credits: NotRequired[float]
    research_stages_completed: NotRequired[list[str]]
    supplied_source_ids: NotRequired[list[str]]
    workflow_started_monotonic: NotRequired[float | None]
    allow_research_deadline_extension: NotRequired[bool]
    guardrail_action: NotRequired[str | None]
    guardrail_reason_code: NotRequired[str | None]
    guardrail_policy_id: NotRequired[str | None]
    output_redacted_count: NotRequired[int]
