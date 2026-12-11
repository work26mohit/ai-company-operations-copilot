"""Typed LangGraph workflow state definition without secrets or auth credentials."""

from __future__ import annotations

from typing import Annotated, Any, TypedDict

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
    error: str | None
    error_category: str | None

    step_count: int
    tool_call_count: int
    token_usage: dict[str, int]

    max_steps: int
    max_tool_calls: int
    max_input_chars: int
