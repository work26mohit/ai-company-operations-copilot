"""Controlled tool registry enforcing schemas, RBAC permissions, and timeouts."""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Literal

from langchain_core.tools import StructuredTool
from pydantic import BaseModel, ValidationError

from app.models.user import UserRole
from app.observability import SpanKind, SpanStatus, get_current_tracer

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ToolExecutionContext:
    """Trusted server-side identity context injected from verified JWT session."""

    user_id: uuid.UUID
    user_role: UserRole
    run_id: str | None = None


@dataclass(frozen=True)
class ToolDefinition:
    """Metadata and execution contract for an explicitly registered tool."""

    name: str
    description: str
    input_schema: type[BaseModel]
    output_schema: type[BaseModel]
    required_permission: str
    allowed_roles: frozenset[UserRole]
    handler: Callable[..., Awaitable[BaseModel] | BaseModel]
    timeout_seconds: float = 5.0
    read_only: bool = True
    action_classification: Literal["read_only", "approval_required"] = "read_only"
    tool_category: Literal["general", "operations", "research"] = "general"
    allowed_workflows: frozenset[str] | None = None
    data_sensitivity: Literal["public", "internal", "restricted"] = "public"
    requires_context: bool = False
    max_result_chars: int = 8000

    def effective_allowed_workflows(self) -> frozenset[str]:
        """Return explicit workflow allowlist or derive safe default from tool_category."""
        if self.allowed_workflows is not None:
            return self.allowed_workflows
        if self.tool_category == "operations":
            return frozenset({"operations"})
        if self.tool_category == "research":
            return frozenset({"research"})
        return frozenset({"general", "operations"})


@dataclass(frozen=True)
class ToolCallOutcome:
    """Structured result of validating and running a controlled tool call."""

    tool_name: str
    status: str  # completed | denied | failed | timed_out
    duration_ms: int
    output_json: str
    safe_error_category: str | None = None


class ToolRegistry:
    """Explicitly allowlisted registry of controlled tools."""

    def __init__(self) -> None:
        self._tools: dict[str, ToolDefinition] = {}

    def register(self, definition: ToolDefinition) -> None:
        """Register a tool explicitly; duplicate names are rejected."""
        if definition.name in self._tools:
            raise ValueError(f"Tool '{definition.name}' is already registered")
        self._tools[definition.name] = definition

    def get(self, name: str) -> ToolDefinition | None:
        """Return tool definition if registered."""
        return self._tools.get(name)

    def list_tools_for_role(
        self,
        role: UserRole,
        *,
        category: Literal["general", "operations", "research"] | None = None,
        include_approval_required: bool = True,
    ) -> list[ToolDefinition]:
        """Return metadata for tools permitted to the authenticated user role."""
        return [
            t
            for t in self._tools.values()
            if role in t.allowed_roles
            and (category is None or t.tool_category == category)
            and (include_approval_required or t.action_classification == "read_only")
        ]

    def get_langchain_tools(
        self,
        role: UserRole,
        *,
        category: Literal["general", "operations"] | None = None,
        include_approval_required: bool = False,
    ) -> list[StructuredTool]:
        """Build LangChain StructuredTool bindings strictly for permitted tools."""
        lc_tools: list[StructuredTool] = []
        for tool_def in self.list_tools_for_role(
            role,
            category=category,
            include_approval_required=include_approval_required,
        ):

            def _placeholder_not_direct(**_kwargs: Any) -> str:
                raise RuntimeError("Tools must execute through ToolRegistry.execute_tool")

            lc_tools.append(
                StructuredTool.from_function(
                    func=_placeholder_not_direct,
                    name=tool_def.name,
                    description=tool_def.description,
                    args_schema=tool_def.input_schema,
                )
            )
        return lc_tools

    async def execute_tool(
        self,
        *,
        tool_name: str,
        raw_arguments: dict[str, Any],
        user_role: UserRole,
        run_id: str | None = None,
        context: ToolExecutionContext | None = None,
        max_result_chars: int | None = None,
        workflow_name: str | None = None,
    ) -> ToolCallOutcome:
        """Validate existence, RBAC permission, Pydantic schema, and execute with timeout."""
        from contextlib import nullcontext

        tracer = get_current_tracer()
        tool_execution_id = uuid.uuid4().hex[:16]
        span_ctx = (
            tracer.start_span(
                f"tool.{tool_name}",
                kind=SpanKind.TOOL_EXECUTION,
                agent_run_id=run_id,
                user_id=str(context.user_id) if context is not None else None,
                tool_execution_id=tool_execution_id,
                attributes={
                    "tool_name": tool_name,
                    "workflow_name": workflow_name,
                    "user_role": user_role.value,
                    "arg_keys": sorted(str(k) for k in raw_arguments.keys())
                    if isinstance(raw_arguments, dict)
                    else [],
                },
            )
            if tracer is not None
            else nullcontext()
        )
        with span_ctx as span_scope:
            outcome = await self._execute_tool_impl(
                tool_name=tool_name,
                raw_arguments=raw_arguments,
                user_role=user_role,
                run_id=run_id,
                context=context,
                max_result_chars=max_result_chars,
                workflow_name=workflow_name,
            )
            if span_scope is not None:
                span_scope.set_attribute("tool_status", outcome.status)
                if outcome.status == "timed_out":
                    span_scope.mark_error(
                        status=SpanStatus.TIMEOUT,
                        error_category=outcome.safe_error_category or "tool_timeout",
                    )
                elif outcome.status in ("denied", "failed"):
                    span_scope.mark_error(
                        status=SpanStatus.ERROR,
                        error_category=outcome.safe_error_category or outcome.status,
                    )
            return outcome

    async def _execute_tool_impl(
        self,
        *,
        tool_name: str,
        raw_arguments: dict[str, Any],
        user_role: UserRole,
        run_id: str | None = None,
        context: ToolExecutionContext | None = None,
        max_result_chars: int | None = None,
        workflow_name: str | None = None,
    ) -> ToolCallOutcome:
        started = time.monotonic()
        tool_def = self._tools.get(tool_name)
        if tool_def is None:
            logger.warning(
                "Rejected unknown tool request",
                extra={"run_id": run_id, "tool_name": tool_name},
            )
            return ToolCallOutcome(
                tool_name=tool_name,
                status="denied",
                duration_ms=int((time.monotonic() - started) * 1000),
                output_json='{"error": "Requested tool is not registered"}',
                safe_error_category="unknown_tool",
            )

        if user_role not in tool_def.allowed_roles:
            logger.warning(
                "Rejected unauthorized tool request",
                extra={
                    "run_id": run_id,
                    "tool_name": tool_name,
                    "user_role": user_role.value,
                },
            )
            return ToolCallOutcome(
                tool_name=tool_name,
                status="denied",
                duration_ms=int((time.monotonic() - started) * 1000),
                output_json='{"error": "Permission denied for requested tool"}',
                safe_error_category="permission_denied",
            )

        if (
            workflow_name is not None
            and workflow_name not in tool_def.effective_allowed_workflows()
        ):
            logger.warning(
                "Rejected tool execution outside permitted workflow",
                extra={
                    "run_id": run_id,
                    "tool_name": tool_name,
                    "workflow_name": workflow_name,
                },
            )
            return ToolCallOutcome(
                tool_name=tool_name,
                status="denied",
                duration_ms=int((time.monotonic() - started) * 1000),
                output_json='{"error": "Tool is not permitted in this workflow"}',
                safe_error_category="workflow_permission_denied",
            )

        forbidden_identity_keys = {
            "user_id",
            "owner_user_id",
            "role",
            "is_admin",
            "approval_status",
        }
        if isinstance(raw_arguments, dict) and any(
            k in forbidden_identity_keys for k in raw_arguments
        ):
            logger.warning(
                "Blocked forged identity/authorization field in tool arguments",
                extra={"run_id": run_id, "tool_name": tool_name},
            )
            return ToolCallOutcome(
                tool_name=tool_name,
                status="denied",
                duration_ms=int((time.monotonic() - started) * 1000),
                output_json='{"error": "Forbidden identity or authorization argument"}',
                safe_error_category="forged_identity_argument",
            )

        if tool_def.action_classification == "approval_required" or not tool_def.read_only:
            logger.warning(
                "Blocked direct execution of approval-required write tool",
                extra={"run_id": run_id, "tool_name": tool_name},
            )
            return ToolCallOutcome(
                tool_name=tool_name,
                status="denied",
                duration_ms=int((time.monotonic() - started) * 1000),
                output_json=(
                    '{"error": "Approval-gated action cannot execute directly without human '
                    'administrator approval"}'
                ),
                safe_error_category="approval_required_direct_blocked",
            )

        try:
            validated_args = tool_def.input_schema.model_validate(raw_arguments)
        except ValidationError:
            return ToolCallOutcome(
                tool_name=tool_name,
                status="failed",
                duration_ms=int((time.monotonic() - started) * 1000),
                output_json='{"error": "Invalid tool arguments"}',
                safe_error_category="invalid_tool_arguments",
            )

        try:
            if tool_def.requires_context:
                if context is None:
                    raise RuntimeError("Trusted ToolExecutionContext is required for this tool")
                maybe_coro = tool_def.handler(validated_args, context)
            else:
                maybe_coro = tool_def.handler(validated_args)
            if inspect.isawaitable(maybe_coro):
                raw_output = await asyncio.wait_for(
                    maybe_coro,
                    timeout=tool_def.timeout_seconds,
                )
            else:
                sync_result = maybe_coro
                raw_output = await asyncio.wait_for(
                    asyncio.to_thread(lambda: sync_result),
                    timeout=tool_def.timeout_seconds,
                )
            validated_output = tool_def.output_schema.model_validate(raw_output)
            duration_ms = int((time.monotonic() - started) * 1000)
            output_json = validated_output.model_dump_json()
            effective_limit = (
                min(tool_def.max_result_chars, max_result_chars)
                if max_result_chars is not None
                else tool_def.max_result_chars
            )
            if len(output_json) > effective_limit:
                logger.warning(
                    "Controlled tool result exceeded maximum size",
                    extra={
                        "run_id": run_id,
                        "tool_name": tool_name,
                        "output_chars": len(output_json),
                        "limit_chars": effective_limit,
                    },
                )
                return ToolCallOutcome(
                    tool_name=tool_name,
                    status="failed",
                    duration_ms=duration_ms,
                    output_json=json.dumps(
                        {
                            "error": "Tool result exceeded maximum allowed size",
                            "truncated": True,
                            "max_result_chars": effective_limit,
                        }
                    ),
                    safe_error_category="tool_result_too_large",
                )
            logger.info(
                "Executed controlled tool",
                extra={
                    "run_id": run_id,
                    "tool_name": tool_name,
                    "execution_status": "completed",
                    "duration_ms": duration_ms,
                },
            )
            return ToolCallOutcome(
                tool_name=tool_name,
                status="completed",
                duration_ms=duration_ms,
                output_json=output_json,
            )
        except TimeoutError:
            duration_ms = int((time.monotonic() - started) * 1000)
            logger.warning(
                "Controlled tool timed out",
                extra={
                    "run_id": run_id,
                    "tool_name": tool_name,
                    "execution_status": "timed_out",
                    "duration_ms": duration_ms,
                },
            )
            return ToolCallOutcome(
                tool_name=tool_name,
                status="timed_out",
                duration_ms=duration_ms,
                output_json='{"error": "Tool execution timed out"}',
                safe_error_category="tool_timeout",
            )
        except ValueError:
            return ToolCallOutcome(
                tool_name=tool_name,
                status="failed",
                duration_ms=int((time.monotonic() - started) * 1000),
                output_json='{"error": "Tool rejected input values"}',
                safe_error_category="tool_domain_error",
            )
        except Exception as exc:
            logger.exception(
                "Controlled tool execution failed",
                extra={"run_id": run_id, "tool_name": tool_name, "error_type": type(exc).__name__},
            )
            return ToolCallOutcome(
                tool_name=tool_name,
                status="failed",
                duration_ms=int((time.monotonic() - started) * 1000),
                output_json='{"error": "Tool execution failed"}',
                safe_error_category="tool_execution_error",
            )
