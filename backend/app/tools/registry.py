"""Controlled tool registry enforcing schemas, RBAC permissions, and timeouts."""

from __future__ import annotations

import asyncio
import inspect
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from langchain_core.tools import StructuredTool
from pydantic import BaseModel, ValidationError

from app.models.user import UserRole

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ToolDefinition:
    """Metadata and execution contract for an explicitly registered tool."""

    name: str
    description: str
    input_schema: type[BaseModel]
    output_schema: type[BaseModel]
    required_permission: str
    allowed_roles: frozenset[UserRole]
    handler: Callable[[BaseModel], Awaitable[BaseModel] | BaseModel]
    timeout_seconds: float = 5.0
    read_only: bool = True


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

    def list_tools_for_role(self, role: UserRole) -> list[ToolDefinition]:
        """Return metadata for tools permitted to the authenticated user role."""
        return [t for t in self._tools.values() if role in t.allowed_roles]

    def get_langchain_tools(self, role: UserRole) -> list[StructuredTool]:
        """Build LangChain StructuredTool bindings strictly for permitted tools."""
        lc_tools: list[StructuredTool] = []
        for tool_def in self.list_tools_for_role(role):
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
    ) -> ToolCallOutcome:
        """Validate existence, RBAC permission, Pydantic schema, and execute with timeout."""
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
            maybe_coro = tool_def.handler(validated_args)
            if inspect.isawaitable(maybe_coro):
                raw_output = await asyncio.wait_for(maybe_coro, timeout=tool_def.timeout_seconds)
            else:
                raw_output = await asyncio.wait_for(
                    asyncio.to_thread(lambda: maybe_coro),
                    timeout=tool_def.timeout_seconds,
                )
            validated_output = tool_def.output_schema.model_validate(raw_output)
            duration_ms = int((time.monotonic() - started) * 1000)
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
                output_json=validated_output.model_dump_json(),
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
