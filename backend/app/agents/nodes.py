"""Independently testable LangGraph workflow nodes for Phase 3 orchestration."""

from __future__ import annotations

import logging
from typing import Any

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage

from app.agents.prompts import GENERAL_ASSISTANT_SYSTEM_PROMPT, INTENT_CLASSIFIER_PROMPT
from app.agents.schemas import IntentClassification, IntentType
from app.agents.state import AgentState
from app.core.exceptions import AppError, ExternalServiceError
from app.llm.gateway import LiteLLMGateway, TokenUsage
from app.models.user import UserRole
from app.tools.registry import ToolRegistry

logger = logging.getLogger(__name__)

_UNAVAILABLE_MESSAGES: dict[str, str] = {
    IntentType.KNOWLEDGE.value: (
        "The Knowledge Assistant Q&A agent is planned for Phase 4 and is not enabled yet. "
        "You can already upload and search your documents directly on the Knowledge Base page."
    ),
    IntentType.OPERATIONS.value: (
        "The Operations Agent and business action tools are planned for Phase 5–6 "
        "(with human approval checkpoints) and are not enabled yet in Phase 3."
    ),
    IntentType.RESEARCH.value: (
        "The multi-step Research Agent is planned for Phase 7 and is not enabled yet in Phase 3."
    ),
    IntentType.UNSUPPORTED.value: (
        "This request asks for an unsupported or restricted operation. "
        "In Phase 3, I can help with general questions and safe read-only tools "
        "(calculator, current time, and platform capabilities)."
    ),
}


def _merge_token_usage(existing: dict[str, int], delta: TokenUsage) -> dict[str, int]:
    in_tok = existing.get("input_tokens", 0) + (delta.input_tokens or 0)
    out_tok = existing.get("output_tokens", 0) + (delta.output_tokens or 0)
    tot_tok = existing.get("total_tokens", 0) + (
        delta.total_tokens
        if delta.total_tokens is not None
        else ((delta.input_tokens or 0) + (delta.output_tokens or 0))
    )
    return {
        "input_tokens": in_tok,
        "output_tokens": out_tok,
        "total_tokens": tot_tok,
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


class CopilotGraphNodes:
    """Collection of modular LangGraph node callables bound to gateway and tool registry."""

    def __init__(self, *, gateway: LiteLLMGateway, tool_registry: ToolRegistry) -> None:
        self._gateway = gateway
        self._tool_registry = tool_registry

    async def validate_input(self, state: AgentState) -> dict[str, Any]:
        """Validate user input boundaries and initialize conversation messages."""
        raw_input = (state.get("user_input") or "").strip()
        max_chars = state.get("max_input_chars", 4000)

        if not raw_input:
            return {
                "current_step": "validate_input",
                "step_count": state.get("step_count", 0) + 1,
                "error": "Message cannot be empty",
                "error_category": "validation_error",
            }
        if len(raw_input) > max_chars:
            return {
                "current_step": "validate_input",
                "step_count": state.get("step_count", 0) + 1,
                "error": f"Message exceeds maximum allowed length of {max_chars} characters",
                "error_category": "input_too_long",
            }

        return {
            "current_step": "validate_input",
            "step_count": state.get("step_count", 0) + 1,
            "user_input": raw_input,
            "messages": [HumanMessage(content=raw_input)],
        }

    async def classify_intent(self, state: AgentState) -> dict[str, Any]:
        """Classify user intent using structured Pydantic output via LiteLLMGateway."""
        run_id = state["run_id"]
        step_count = state.get("step_count", 0) + 1

        prompt_msgs = INTENT_CLASSIFIER_PROMPT.format_messages(user_input=state["user_input"])
        try:
            res = await self._gateway.ainvoke_structured(
                prompt_msgs,
                schema=IntentClassification,
                run_id=run_id,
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
            return {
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
        user_role = UserRole(state["user_role"])

        remaining_tools = state.get("max_tool_calls", 4) - state.get("tool_call_count", 0)
        lc_tools = (
            self._tool_registry.get_langchain_tools(user_role)
            if remaining_tools > 0
            else []
        )

        llm_messages: list[BaseMessage] = [
            SystemMessage(content=GENERAL_ASSISTANT_SYSTEM_PROMPT),
            *list(state.get("messages", [])),
        ]
        try:
            res = await self._gateway.ainvoke_chat(
                llm_messages,
                tools=lc_tools or None,
                run_id=run_id,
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

    async def execute_tools(self, state: AgentState) -> dict[str, Any]:
        """Validate and execute requested tools through ToolRegistry with strict bounds."""
        run_id = state["run_id"]
        user_role = UserRole(state["user_role"])
        step_count = state.get("step_count", 0) + 1
        max_tool_calls = state.get("max_tool_calls", 4)
        used_calls = state.get("tool_call_count", 0)

        requested = list(state.get("tool_calls", []))
        tool_messages: list[ToolMessage] = []
        new_results = list(state.get("tool_results", []))
        new_summaries = list(state.get("tool_summaries", []))

        for call in requested:
            call_id = str(call.get("id") or f"call_{used_calls}")
            tool_name = str(call.get("name") or "")
            args_candidate = call.get("args")
            raw_args: dict[str, Any] = (
                dict(args_candidate) if isinstance(args_candidate, dict) else {}
            )

            if used_calls >= max_tool_calls:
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
            )
            used_calls += 1
            tool_messages.append(
                ToolMessage(
                    content=outcome.output_json,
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

        return {
            "current_step": "execute_tools",
            "step_count": step_count,
            "tool_call_count": used_calls,
            "tool_calls": [],
            "messages": tool_messages,
            "tool_results": new_results,
            "tool_summaries": new_summaries,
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

    async def handle_error(self, state: AgentState) -> dict[str, Any]:
        """Produce a safe non-sensitive fallback message when workflow execution fails."""
        safe_msg = state.get("error") or "Unable to complete your request at this time."
        return {
            "current_step": "handle_error",
            "step_count": state.get("step_count", 0) + 1,
            "final_response": safe_msg,
        }

    async def format_final_response(self, state: AgentState) -> dict[str, Any]:
        """Ensure final_response is populated cleanly without exposing raw internal state."""
        existing = state.get("final_response")
        if existing and existing.strip():
            return {"current_step": "format_final_response", "final_response": existing.strip()}

        for msg in reversed(state.get("messages", [])):
            if isinstance(msg, AIMessage):
                text = _extract_ai_text(msg)
                if text:
                    return {"current_step": "format_final_response", "final_response": text}

        return {
            "current_step": "format_final_response",
            "final_response": "I completed the tool steps, but no summary text was produced.",
        }
