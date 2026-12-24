"""Phase 3 read-only demonstration tools registered into ToolRegistry."""

from __future__ import annotations

import math
from datetime import datetime
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.config import Settings
from app.models.user import UserRole
from app.services.business_service import BusinessOperationsService
from app.tools.business_tools import register_business_tools
from app.tools.registry import ToolDefinition, ToolRegistry
from app.tools.research_tools import ResearchSearchToolAdapter, register_research_tools


class CalculateInput(BaseModel):
    """Strict numeric input schema for safe arithmetic (no eval/expressions)."""

    model_config = ConfigDict(extra="forbid")

    operation: Literal["add", "subtract", "multiply", "divide"]
    a: float = Field(..., description="First numeric operand")
    b: float = Field(..., description="Second numeric operand")

    @field_validator("a", "b")
    @classmethod
    def check_finite(cls, value: float) -> float:
        """Reject NaN and Inf operands."""
        if not math.isfinite(value):
            raise ValueError("Operands must be finite numbers")
        return value


class CalculateOutput(BaseModel):
    """Structured arithmetic tool output."""

    operation: str
    a: float
    b: float
    result: float


class DateTimeInput(BaseModel):
    """Validated timezone input for current server timestamp."""

    model_config = ConfigDict(extra="forbid")

    timezone_name: str = Field(
        default="UTC",
        min_length=1,
        max_length=64,
        description="IANA timezone identifier such as UTC or Asia/Kolkata",
    )


class DateTimeOutput(BaseModel):
    """Structured current time output."""

    timezone: str
    iso_timestamp: str


class PlatformCapabilitiesInput(BaseModel):
    """Input schema for querying active Phase 3 platform capabilities."""

    model_config = ConfigDict(extra="forbid")

    include_planned: bool = Field(
        default=False,
        description="Whether to include upcoming roadmap phases that are not active yet",
    )


class PlatformCapabilitiesOutput(BaseModel):
    """Authoritative list of currently active and unavailable capabilities."""

    active_phase: str
    active_capabilities: list[str]
    unavailable_future_capabilities: list[str]


def _run_calculate(args: BaseModel) -> CalculateOutput:
    parsed = CalculateInput.model_validate(args)
    if parsed.operation == "add":
        res = parsed.a + parsed.b
    elif parsed.operation == "subtract":
        res = parsed.a - parsed.b
    elif parsed.operation == "multiply":
        res = parsed.a * parsed.b
    else:
        if parsed.b == 0.0:
            raise ValueError("Division by zero is not allowed")
        res = parsed.a / parsed.b
    return CalculateOutput(operation=parsed.operation, a=parsed.a, b=parsed.b, result=res)


def _run_get_current_datetime(args: BaseModel) -> DateTimeOutput:
    parsed = DateTimeInput.model_validate(args)
    try:
        tz = ZoneInfo(parsed.timezone_name)
    except ZoneInfoNotFoundError as exc:
        raise ValueError(f"Unknown timezone: {parsed.timezone_name}") from exc
    now = datetime.now(tz)
    return DateTimeOutput(timezone=parsed.timezone_name, iso_timestamp=now.isoformat())


def _run_get_platform_capabilities(args: BaseModel) -> PlatformCapabilitiesOutput:
    parsed = PlatformCapabilitiesInput.model_validate(args)
    active = [
        "JWT authentication and RBAC (admin, employee)",
        "Knowledge Base upload (PDF, DOCX, CSV, TXT) and hybrid retrieval (FAISS + BM25 + RRF)",
        "AI Assistant foundation (intent routing, safe read-only demo tools)",
        "Phase 4 Knowledge Assistant (agentic RAG with grounded citations & insufficiency checks)",
        "Phase 5 Business Operations Agent "
        "(8 read-only business tools & deterministic refund policy)",
        "Phase 6 Persistent Conversations, LangGraph Checkpointing & HITL Approvals "
        "(request_refund, create_support_ticket)",
        "Phase 7 Multi-Step Research Agent with Tavily web search, bounded iterations, "
        "validated citations, and persisted reports",
    ]
    planned = (
        [
            "Phase 8: Security hardening & guardrails expansion",
            "Phase 9: Ragas / DeepEval quality evaluation & Langfuse observability",
        ]
        if parsed.include_planned
        else [
            "Evaluation Suite (Phase 9)",
        ]
    )
    return PlatformCapabilitiesOutput(
        active_phase="Phase 7",
        active_capabilities=active,
        unavailable_future_capabilities=planned,
    )


def build_phase3_tool_registry(
    business_service: BusinessOperationsService | None = None,
    research_adapter: ResearchSearchToolAdapter | None = None,
    settings: Settings | None = None,
) -> ToolRegistry:
    """Create and populate the explicit allowlisted Phase 3-5 read-only tool registry."""
    registry = ToolRegistry()
    all_roles = frozenset({UserRole.EMPLOYEE, UserRole.ADMIN})

    registry.register(
        ToolDefinition(
            name="calculate",
            description=(
                "Perform basic arithmetic (add, subtract, multiply, divide) on two finite numbers."
            ),
            input_schema=CalculateInput,
            output_schema=CalculateOutput,
            required_permission="tools:read_demo",
            allowed_roles=all_roles,
            handler=_run_calculate,
            timeout_seconds=3.0,
            read_only=True,
            tool_category="general",
        )
    )
    registry.register(
        ToolDefinition(
            name="get_current_datetime",
            description="Return the current server date and time in the specified IANA timezone.",
            input_schema=DateTimeInput,
            output_schema=DateTimeOutput,
            required_permission="tools:read_demo",
            allowed_roles=all_roles,
            handler=_run_get_current_datetime,
            timeout_seconds=3.0,
            read_only=True,
            tool_category="general",
        )
    )
    registry.register(
        ToolDefinition(
            name="get_platform_capabilities",
            description=(
                "Return the actual currently implemented platform capabilities and upcoming phases."
            ),
            input_schema=PlatformCapabilitiesInput,
            output_schema=PlatformCapabilitiesOutput,
            required_permission="tools:read_demo",
            allowed_roles=all_roles,
            handler=_run_get_platform_capabilities,
            timeout_seconds=3.0,
            read_only=True,
            tool_category="general",
        )
    )
    if business_service is not None:
        register_business_tools(registry, business_service)
    if research_adapter is not None:
        register_research_tools(registry, research_adapter, settings=settings)
    return registry
