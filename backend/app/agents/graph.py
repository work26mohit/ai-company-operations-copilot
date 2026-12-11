"""Compiled Phase 3 LangGraph StateGraph with conditional routing and step bounds."""

from __future__ import annotations

from typing import Any

from langgraph.graph import END, START, StateGraph

from app.agents.nodes import CopilotGraphNodes
from app.agents.schemas import IntentType
from app.agents.state import AgentState
from app.llm.gateway import LiteLLMGateway
from app.tools.registry import ToolRegistry


def route_after_validation(state: AgentState) -> str:
    """Route to intent classification or error handler."""
    if state.get("error"):
        return "handle_error"
    return "classify_intent"


def route_by_intent(state: AgentState) -> str:
    """Route general requests to response/tool loop and future intents to honest notices."""
    if state.get("error"):
        return "handle_error"
    intent = state.get("intent")
    if intent == IntentType.GENERAL.value:
        return "generate_response"
    return "handle_unavailable_intent"


def route_after_generation(state: AgentState) -> str:
    """Route to controlled tool execution when requested and within bounds."""
    if state.get("error"):
        return "handle_error"
    tool_calls = state.get("tool_calls") or []
    if (
        tool_calls
        and state.get("tool_call_count", 0) < state.get("max_tool_calls", 4)
        and state.get("step_count", 0) < state.get("max_steps", 10)
    ):
        return "execute_tools"
    return "format_final_response"


def route_after_tools(state: AgentState) -> str:
    """Loop back to model generation unless step budget is exhausted."""
    if state.get("step_count", 0) >= state.get("max_steps", 10):
        return "format_final_response"
    return "generate_response"


def build_copilot_graph(
    *,
    gateway: LiteLLMGateway,
    tool_registry: ToolRegistry,
) -> Any:
    """Compile the Phase 3 LangGraph StateGraph workflow (stateless; no Phase 6 checkpoints)."""
    nodes = CopilotGraphNodes(gateway=gateway, tool_registry=tool_registry)
    workflow = StateGraph(AgentState)

    workflow.add_node("validate_input", nodes.validate_input)
    workflow.add_node("classify_intent", nodes.classify_intent)
    workflow.add_node("generate_response", nodes.generate_response)
    workflow.add_node("execute_tools", nodes.execute_tools)
    workflow.add_node("handle_unavailable_intent", nodes.handle_unavailable_intent)
    workflow.add_node("handle_error", nodes.handle_error)
    workflow.add_node("format_final_response", nodes.format_final_response)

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
            "handle_unavailable_intent": "handle_unavailable_intent",
            "handle_error": "handle_error",
        },
    )
    workflow.add_conditional_edges(
        "generate_response",
        route_after_generation,
        {
            "execute_tools": "execute_tools",
            "format_final_response": "format_final_response",
            "handle_error": "handle_error",
        },
    )
    workflow.add_conditional_edges(
        "execute_tools",
        route_after_tools,
        {
            "generate_response": "generate_response",
            "format_final_response": "format_final_response",
        },
    )
    workflow.add_edge("handle_unavailable_intent", "format_final_response")
    workflow.add_edge("handle_error", "format_final_response")
    workflow.add_edge("format_final_response", END)

    return workflow.compile()
