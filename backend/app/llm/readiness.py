"""Lightweight AI runtime readiness state tracker decoupled from ASGI liveness."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum

from app.core.config import Settings
from app.llm.gateway import LiteLLMGateway


class AIRuntimeState(StrEnum):
    """Lifecycle readiness states for the AI inference subsystem."""

    INITIALIZING = "initializing"
    READY = "ready"
    DEGRADED = "degraded"
    UNAVAILABLE = "unavailable"


@dataclass
class AIRuntimeSnapshot:
    """Safe, non-secret AI runtime readiness summary exposed by /readiness & capabilities."""

    status: str
    litellm_loaded: bool
    primary_configured: bool
    fallback_configured: bool
    research_configured: bool
    last_error_category: str | None = None
    updated_at: str | None = None


class AIRuntimeReadinessManager:
    """Tracks asynchronous LiteLLM warmup cleanly without blocking health/auth routes."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        gateway = LiteLLMGateway(settings)
        provider_status = gateway.get_provider_status()
        self._primary_configured = bool(provider_status["primary_configured"])
        self._fallback_configured = bool(provider_status["fallback_configured"])
        self._research_configured = bool(
            settings.research_enabled
            and settings.tavily_api_key is not None
            and bool(settings.tavily_api_key.get_secret_value().strip())
            and not settings.tavily_api_key.get_secret_value().strip().startswith("YOUR_")
        )
        self._last_error_category: str | None = None
        self._updated_at: str = datetime.now(UTC).isoformat()

        if not self._primary_configured and not (
            settings.llm_fallback_enabled and self._fallback_configured
        ):
            self._status = AIRuntimeState.UNAVAILABLE
        elif settings.app_env == "test" or not settings.llm_prewarm_on_startup:
            self._status = (
                AIRuntimeState.READY if self._primary_configured else AIRuntimeState.DEGRADED
            )
        else:
            self._status = AIRuntimeState.INITIALIZING
        self._ready_event = asyncio.Event()
        if self._status != AIRuntimeState.INITIALIZING:
            self._ready_event.set()

    def mark_ready(self, *, litellm_loaded: bool = True) -> None:
        """Transition subsystem state once LiteLLM prewarm completes."""
        self._updated_at = datetime.now(UTC).isoformat()
        if not self._primary_configured and not (
            self._settings.llm_fallback_enabled and self._fallback_configured
        ):
            self._status = AIRuntimeState.UNAVAILABLE
        elif not self._primary_configured:
            self._status = AIRuntimeState.DEGRADED
        elif litellm_loaded:
            self._status = AIRuntimeState.READY
            self._last_error_category = None
        if hasattr(self, "_ready_event"):
            self._ready_event.set()

    def mark_degraded(self, *, reason_category: str) -> None:
        """Mark AI runtime degraded without breaking unrelated auth or health routes."""
        self._updated_at = datetime.now(UTC).isoformat()
        self._last_error_category = reason_category
        if self._primary_configured or (
            self._settings.llm_fallback_enabled and self._fallback_configured
        ):
            self._status = AIRuntimeState.DEGRADED
        else:
            self._status = AIRuntimeState.UNAVAILABLE
        if hasattr(self, "_ready_event"):
            self._ready_event.set()

    def set_status_for_test(self, status: AIRuntimeState) -> None:
        """Allow explicit deterministic readiness transition testing."""
        self._status = status
        self._updated_at = datetime.now(UTC).isoformat()
        if hasattr(self, "_ready_event"):
            if status == AIRuntimeState.INITIALIZING:
                self._ready_event.clear()
            else:
                self._ready_event.set()

    @property
    def status(self) -> AIRuntimeState:
        """Return current AI runtime state."""
        return self._status

    def snapshot(self, *, litellm_loaded: bool) -> AIRuntimeSnapshot:
        """Return safe status payload without credentials or host details."""
        return AIRuntimeSnapshot(
            status=self._status.value,
            litellm_loaded=litellm_loaded,
            primary_configured=self._primary_configured,
            fallback_configured=self._fallback_configured,
            research_configured=self._research_configured,
            last_error_category=self._last_error_category,
            updated_at=self._updated_at,
        )

    async def wait_briefly_if_initializing(self, max_wait_seconds: float) -> AIRuntimeState:
        """Wait briefly for startup prewarm without blocking HTTP handlers indefinitely."""
        if self._status != AIRuntimeState.INITIALIZING or max_wait_seconds <= 0:
            return self._status
        try:
            await asyncio.wait_for(self._ready_event.wait(), timeout=max_wait_seconds)
        except TimeoutError:
            pass
        return self._status
