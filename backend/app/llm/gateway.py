"""Centralized in-process LiteLLM gateway with retry ownership and capability-aware fallback."""

from __future__ import annotations

import asyncio
import contextvars
import importlib
import inspect
import logging
import os
import re
import threading
import time
import uuid
from collections.abc import Callable, Sequence
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal, TypeVar

import httpx
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from pydantic import BaseModel, ValidationError

from app.core.config import Settings
from app.core.exceptions import (
    AppError,
    ExternalServiceError,
    ExternalServicePermanentError,
    ExternalServiceRateLimitError,
)
from app.core.logging import sanitize_log_text
from app.observability import (
    LLMInvocationStatus,
    LLMUsageEventRecord,
    ObservabilityTracer,
    SpanKind,
    SpanStatus,
    TelemetryUsageSource,
    estimate_llm_cost_usd,
    get_current_tracer,
)
from app.security.policies import SecurityPolicyEngine

if TYPE_CHECKING:
    from langchain_litellm import ChatLiteLLM

logger = logging.getLogger(__name__)

_LITELLM_LOCK = threading.Lock()
_LITELLM_CONFIGURED = False
_CANCEL_GUARD_CTX: contextvars.ContextVar[dict[str, Any] | None] = contextvars.ContextVar(
    "copilot_llm_cancel_guard",
    default=None,
)


def is_litellm_loaded() -> bool:
    """Return True once litellm has been imported and configured in this process."""
    return _LITELLM_CONFIGURED


def _attach_abandoned_task_drain(
    invoke_task: asyncio.Task[Any],
    *,
    started_monotonic: float | None = None,
    on_settled: Callable[[int, str | None], None] | None = None,
) -> None:
    """Drain exceptions, close unawaited coroutines, and emit abandoned task telemetry."""

    def _drain_abandoned(t: asyncio.Task[Any]) -> None:
        elapsed_ms = (
            max(0, int((time.monotonic() - started_monotonic) * 1000))
            if started_monotonic is not None
            else 0
        )
        error_category: str | None = None
        try:
            res = t.result()
            if inspect.iscoroutine(res):
                res.close()
        except asyncio.CancelledError:
            error_category = "cancelled"
        except BaseException as drain_exc:
            error_category = type(drain_exc).__name__
            logger.debug(
                "Abandoned executor cleanup error",
                extra={"error_type": error_category},
            )
        finally:
            if on_settled is not None:
                try:
                    on_settled(elapsed_ms, error_category)
                except Exception:
                    logger.debug("Abandoned telemetry callback failed")

    invoke_task.add_done_callback(_drain_abandoned)


def _install_cancel_cleanup_wrapper() -> None:
    """Close unawaited LiteLLM async coroutines if an executor call is cancelled mid-flight."""
    litellm_main: Any = importlib.import_module("litellm.main")
    orig_completion = getattr(litellm_main, "completion", None)
    if orig_completion is None or getattr(orig_completion, "_copilot_cancel_guarded", False):
        return

    def _cancel_guarded_completion(*args: Any, **kwargs: Any) -> Any:
        guard = _CANCEL_GUARD_CTX.get()
        result = orig_completion(*args, **kwargs)
        if guard is not None and inspect.iscoroutine(result):
            with guard["lock"]:
                if guard["cancelled"]:
                    result.close()
                    return None
        return result

    _cancel_guarded_completion._copilot_cancel_guarded = True  # type: ignore[attr-defined]
    litellm_main.completion = _cancel_guarded_completion


def _load_litellm() -> Any:
    """Import and configure litellm lazily/thread-safely so FastAPI boots quickly."""
    global _LITELLM_CONFIGURED
    os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
    import litellm

    if not _LITELLM_CONFIGURED:
        with _LITELLM_LOCK:
            if not _LITELLM_CONFIGURED:
                # LiteLLMGateway owns retries; disable LiteLLM retry multiplication.
                litellm.num_retries = 0
                litellm.suppress_debug_info = True
                _install_cancel_cleanup_wrapper()
                _LITELLM_CONFIGURED = True
    return litellm


def prewarm_litellm_runtime(model_ids: Sequence[str] | None = None) -> bool:
    """Pre-import LiteLLM, LangChain adapter, tokenizer, and capability tables off event loop."""
    litellm = _load_litellm()
    from langchain_litellm import ChatLiteLLM  # noqa: F401

    litellm_main: Any = importlib.import_module("litellm.main")
    get_enc = getattr(litellm_main, "_get_encoding", None)
    if callable(get_enc):
        get_enc()
    for model_id in model_ids or ():
        if model_id:
            litellm.get_supported_openai_params(model=model_id)
            litellm.supports_function_calling(model=model_id)
            litellm.supports_response_schema(model=model_id)
    return True


TModel = TypeVar("TModel", bound=BaseModel)
_RETRY_AFTER_RE = re.compile(r"retry\s*(?:in|after)\s*([0-9]+(?:\.[0-9]+)?)s?", re.IGNORECASE)


class StructuredOutputValidationError(AppError):
    """Raised when structured LLM output fails schema validation even after bounded repair."""

    status_code = 502
    error_code = "structured_output_invalid"


@dataclass(frozen=True)
class TokenUsage:
    """Normalized token counts extracted from LangChain/LiteLLM responses."""

    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None


@dataclass(frozen=True)
class ChatCompletionResult:
    """Result returned by LiteLLMGateway.ainvoke_chat."""

    message: AIMessage
    provider: str
    model: str
    fallback_used: bool
    token_usage: TokenUsage
    duration_ms: int
    primary_error_category: str | None = None


@dataclass(frozen=True)
class StructuredCompletionResult:
    """Result returned by LiteLLMGateway.ainvoke_structured."""

    parsed: BaseModel
    provider: str
    model: str
    fallback_used: bool
    token_usage: TokenUsage
    duration_ms: int
    repaired: bool = False
    primary_error_category: str | None = None


def extract_provider_name(model_id: str) -> str:
    """Extract canonical provider prefix from a LiteLLM model identifier."""
    if "/" in model_id:
        return model_id.split("/", 1)[0].strip().lower()
    return "openai"


def resolve_api_key_for_model(model_id: str, settings: Settings) -> str | None:
    """Resolve the configured API key for a LiteLLM model without exposing secret values."""
    provider = extract_provider_name(model_id)
    secret = None
    if provider == "gemini":
        secret = settings.gemini_api_key
    elif provider == "groq":
        secret = settings.groq_api_key
    elif provider == "openai":
        secret = settings.openai_api_key

    if secret is None:
        return None
    raw = secret.get_secret_value().strip()
    if not raw or raw.startswith("YOUR_") or raw.startswith("CHANGE_ME"):
        return None
    return raw


def check_model_capabilities(
    model_id: str,
    *,
    require_tools: bool = False,
    require_structured: bool = False,
) -> bool:
    """Verify LiteLLM model metadata supports required tool calling or JSON schemas."""
    litellm = _load_litellm()
    if require_tools and not litellm.supports_function_calling(model=model_id):
        return False
    if require_structured and not litellm.supports_response_schema(model=model_id):
        return False
    return True


def _get_supported_openai_params_set(model_id: str) -> frozenset[str]:
    litellm = _load_litellm()
    supported_raw = litellm.get_supported_openai_params(model=model_id)
    if isinstance(supported_raw, (list, tuple, set, frozenset)):
        return frozenset(str(item) for item in supported_raw)
    return frozenset()


def _extract_token_usage(message: AIMessage) -> TokenUsage:
    usage = getattr(message, "usage_metadata", None)
    if isinstance(usage, dict):
        inp = usage.get("input_tokens")
        out = usage.get("output_tokens")
        tot = usage.get("total_tokens")
        if inp is not None or out is not None or tot is not None:
            return TokenUsage(
                input_tokens=int(inp) if inp is not None else None,
                output_tokens=int(out) if out is not None else None,
                total_tokens=int(tot) if tot is not None else None,
            )

    resp_meta = getattr(message, "response_metadata", None)
    if isinstance(resp_meta, dict):
        token_usage = resp_meta.get("token_usage") or resp_meta.get("usage")
        if isinstance(token_usage, dict):
            inp = token_usage.get("prompt_tokens") or token_usage.get("input_tokens")
            out = token_usage.get("completion_tokens") or token_usage.get("output_tokens")
            tot = token_usage.get("total_tokens")
            return TokenUsage(
                input_tokens=int(inp) if inp is not None else None,
                output_tokens=int(out) if out is not None else None,
                total_tokens=int(tot) if tot is not None else None,
            )
    return TokenUsage()


def _add_token_usage(acc: TokenUsage, delta: TokenUsage) -> TokenUsage:
    """Aggregate optional TokenUsage objects without fabricating missing counts."""
    if delta.input_tokens is None and delta.output_tokens is None and delta.total_tokens is None:
        return acc

    def _sum_opt(a: int | None, b: int | None) -> int | None:
        if a is None and b is None:
            return None
        return (a or 0) + (b or 0)

    return TokenUsage(
        input_tokens=_sum_opt(acc.input_tokens, delta.input_tokens),
        output_tokens=_sum_opt(acc.output_tokens, delta.output_tokens),
        total_tokens=_sum_opt(acc.total_tokens, delta.total_tokens),
    )


def _extract_raw_usage_from_result(result: Any) -> TokenUsage:
    """Extract provider-reported token usage from chat or structured wrapper containers."""
    if isinstance(result, AIMessage):
        return _extract_token_usage(result)
    if isinstance(result, dict):
        raw_candidate = result.get("raw")
        if isinstance(raw_candidate, AIMessage):
            return _extract_token_usage(raw_candidate)
    return TokenUsage()


def _extract_retry_after(exc: Exception) -> float | None:
    match = _RETRY_AFTER_RE.search(str(exc))
    if match:
        return float(match.group(1))
    return None


def _classify_llm_exception(exc: Exception) -> tuple[str, bool, bool]:
    """Return (error_category, is_retryable, is_fallback_eligible)."""
    _load_litellm()
    from litellm import exceptions as litellm_exceptions

    if isinstance(
        exc,
        (
            litellm_exceptions.AuthenticationError,
            litellm_exceptions.PermissionDeniedError,
        ),
    ):
        return "auth_error", False, False
    if isinstance(
        exc,
        (
            litellm_exceptions.BadRequestError,
            litellm_exceptions.NotFoundError,
            litellm_exceptions.UnprocessableEntityError,
            litellm_exceptions.ContextWindowExceededError,
        ),
    ):
        return "invalid_request", False, False
    if isinstance(exc, litellm_exceptions.RateLimitError):
        return "rate_limited", True, True
    if isinstance(exc, (litellm_exceptions.Timeout, TimeoutError, httpx.TimeoutException)):
        return "timeout", True, True
    if isinstance(
        exc,
        (
            litellm_exceptions.APIConnectionError,
            litellm_exceptions.ServiceUnavailableError,
            litellm_exceptions.InternalServerError,
            litellm_exceptions.APIError,
            httpx.HTTPError,
            ConnectionError,
        ),
    ):
        return "provider_unavailable", True, True
    return "unexpected_provider_error", False, False


class LiteLLMGateway:
    """Centralized async chat gateway over ChatLiteLLM with bounded retries and safe fallback."""

    def __init__(
        self,
        settings: Settings,
        *,
        tracer: ObservabilityTracer | None = None,
    ) -> None:
        self._settings = settings
        self._tracer_instance = tracer

    def _tracer(self) -> ObservabilityTracer | None:
        return self._tracer_instance or get_current_tracer(self._settings)

    def get_provider_status(self) -> dict[str, Any]:
        """Return safe configuration & capability status without exposing secrets."""
        primary = self._settings.llm_primary_model
        fallback = self._settings.llm_fallback_model
        primary_key_ok = resolve_api_key_for_model(primary, self._settings) is not None
        fallback_key_ok = (
            fallback is not None
            and bool(fallback.strip())
            and resolve_api_key_for_model(fallback, self._settings) is not None
        )
        return {
            "primary_model": primary,
            "primary_provider": extract_provider_name(primary),
            "primary_configured": primary_key_ok,
            "fallback_enabled": self._settings.llm_fallback_enabled,
            "fallback_model": fallback,
            "fallback_provider": extract_provider_name(fallback) if fallback else None,
            "fallback_configured": fallback_key_ok,
            "any_provider_configured": primary_key_ok
            or (self._settings.llm_fallback_enabled and fallback_key_ok),
        }

    def _build_chat_model(
        self,
        *,
        model_id: str,
        api_key: str,
        max_tokens: int | None = None,
        request_timeout: float | None = None,
    ) -> ChatLiteLLM:
        _load_litellm()
        from langchain_litellm import ChatLiteLLM

        supported_params = _get_supported_openai_params_set(model_id)
        effective_timeout = (
            max(1.0, float(request_timeout))
            if request_timeout is not None
            else float(self._settings.llm_request_timeout_seconds)
        )

        kwargs: dict[str, Any] = {
            "model": model_id,
            "api_key": api_key,
            "max_tokens": max_tokens or self._settings.llm_max_output_tokens,
            "request_timeout": effective_timeout,
            "max_retries": 0,
        }
        # Omit unsupported optional parameters explicitly (e.g., Gemini 3.5 rejects temperature)
        # instead of enabling global drop_params=True which can mask required parameters.
        if not supported_params or "temperature" in supported_params:
            kwargs["temperature"] = self._settings.llm_temperature
        else:
            logger.debug(
                "Omitting unsupported optional temperature parameter for model",
                extra={"model": model_id},
            )
        return ChatLiteLLM(**kwargs)

    def _plan_call_budgets(
        self,
        *,
        deadline_monotonic: float | None,
        attempt_timeout_seconds: float | None,
        fallback_available: bool,
    ) -> tuple[float | None, float, bool]:
        """Compute (primary_deadline, primary_attempt_cap_s, skip_primary) from workflow budget."""
        configured = float(self._settings.llm_request_timeout_seconds)
        # Keep single primary attempts tight when a healthy fallback exists so stalled requests
        # fail over inside the workflow deadline even if static timeout config is large.
        default_cap = min(configured, 15.0) if fallback_available else configured
        requested_cap = (
            min(configured, float(attempt_timeout_seconds))
            if attempt_timeout_seconds is not None
            else default_cap
        )
        requested_cap = max(1.0, requested_cap)

        if deadline_monotonic is None:
            return None, requested_cap, False

        now = time.monotonic()
        remaining = deadline_monotonic - now
        if remaining <= 0.5:
            err = ExternalServiceError("Agent workflow execution deadline exceeded")
            err.error_category = "execution_timeout"  # type: ignore[attr-defined]
            err.fallback_eligible = False  # type: ignore[attr-defined]
            raise err

        if fallback_available:
            fallback_reserve = min(10.0, max(5.0, remaining * 0.35))
            if remaining <= fallback_reserve + 2.0:
                return now, 1.0, True
            primary_budget = remaining - fallback_reserve
            return now + primary_budget, min(requested_cap, primary_budget), False

        return deadline_monotonic, min(requested_cap, remaining), False

    def _has_capable_fallback(self, *, require_tools: bool, require_structured: bool) -> bool:
        fallback_model = self._settings.llm_fallback_model
        if not self._settings.llm_fallback_enabled or not fallback_model:
            return False
        if resolve_api_key_for_model(fallback_model, self._settings) is None:
            return False
        return check_model_capabilities(
            fallback_model,
            require_tools=require_tools,
            require_structured=require_structured,
        )

    async def ainvoke_chat(
        self,
        messages: list[BaseMessage],
        *,
        tools: list[Any] | None = None,
        run_id: str | None = None,
        deadline_monotonic: float | None = None,
        attempt_timeout_seconds: float | None = None,
    ) -> ChatCompletionResult:
        """Execute a single async chat turn (with optional bound tools) and controlled fallback."""
        messages = SecurityPolicyEngine(self._settings).minimize_external_llm_messages(messages)
        if not is_litellm_loaded():
            await asyncio.to_thread(_load_litellm)
        require_tools = bool(tools)
        primary_model = self._settings.llm_primary_model
        primary_key = resolve_api_key_for_model(primary_model, self._settings)
        if not primary_key:
            raise ExternalServicePermanentError(
                f"Primary LLM provider '{extract_provider_name(primary_model)}' is not configured"
            )
        if require_tools and not check_model_capabilities(primary_model, require_tools=True):
            raise ExternalServicePermanentError(
                f"Configured primary model '{primary_model}' does not support tool calling"
            )

        fallback_available = self._has_capable_fallback(
            require_tools=require_tools,
            require_structured=False,
        )
        primary_deadline, primary_cap, skip_primary = self._plan_call_budgets(
            deadline_monotonic=deadline_monotonic,
            attempt_timeout_seconds=attempt_timeout_seconds,
            fallback_available=fallback_available,
        )

        primary_provider = extract_provider_name(primary_model)
        invocation_id = uuid.uuid4().hex[:16]
        tracer = self._tracer()
        span_ctx = (
            tracer.start_span(
                "llm.chat",
                kind=SpanKind.LLM_INVOCATION,
                agent_run_id=run_id,
                attributes={
                    "invocation_id": invocation_id,
                    "call_kind": "chat",
                    "primary_provider": primary_provider,
                    "primary_model": primary_model,
                },
            )
            if tracer is not None
            else nullcontext()
        )

        with span_ctx as span_scope:
            started = time.monotonic()
            try:
                if skip_primary:
                    skip_err = ExternalServiceError(
                        "Switching to fallback provider due to limited remaining workflow budget"
                    )
                    skip_err.error_category = "budget_reserved_for_fallback"  # type: ignore[attr-defined]
                    skip_err.fallback_eligible = True  # type: ignore[attr-defined]
                    raise skip_err

                ai_msg = await self._call_chat_with_retries(
                    model_id=primary_model,
                    api_key=primary_key,
                    messages=messages,
                    tools=tools,
                    run_id=run_id,
                    phase_deadline=primary_deadline,
                    attempt_timeout_cap=primary_cap,
                    skip_retry_on_timeout=fallback_available,
                    invocation_id=invocation_id,
                    primary_provider=primary_provider,
                    is_fallback=False,
                )
                usage = _extract_token_usage(ai_msg)
                if span_scope is not None:
                    span_scope.set_attribute("actual_provider", primary_provider)
                    span_scope.set_attribute("actual_model", primary_model)
                    span_scope.set_attribute("fallback_used", False)
                    if usage.input_tokens is not None:
                        span_scope.set_attribute("input_tokens", usage.input_tokens)
                    if usage.output_tokens is not None:
                        span_scope.set_attribute("output_tokens", usage.output_tokens)
                    if usage.total_tokens is not None:
                        span_scope.set_attribute("total_tokens", usage.total_tokens)
                return ChatCompletionResult(
                    message=ai_msg,
                    provider=primary_provider,
                    model=primary_model,
                    fallback_used=False,
                    token_usage=usage,
                    duration_ms=int((time.monotonic() - started) * 1000),
                )
            except ExternalServiceError as primary_exc:
                fallback_target = self._resolve_fallback_target(
                    primary_exc=primary_exc,
                    require_tools=require_tools,
                    require_structured=False,
                )
                if fallback_target is None:
                    raise

                fallback_model, fallback_key = fallback_target
                fallback_provider = extract_provider_name(fallback_model)
                primary_category = getattr(primary_exc, "error_category", "provider_unavailable")
                fallback_cap = float(self._settings.llm_request_timeout_seconds)
                if deadline_monotonic is not None:
                    remaining_fb = deadline_monotonic - time.monotonic()
                    if remaining_fb <= 0.5:
                        raise primary_exc
                    fallback_cap = min(fallback_cap, remaining_fb)

                logger.warning(
                    "Falling back to secondary LLM provider",
                    extra={
                        "run_id": run_id,
                        "primary_model": primary_model,
                        "fallback_model": fallback_model,
                        "error_category": primary_category,
                    },
                )
                ai_msg = await self._call_chat_with_retries(
                    model_id=fallback_model,
                    api_key=fallback_key,
                    messages=messages,
                    tools=tools,
                    run_id=run_id,
                    phase_deadline=deadline_monotonic,
                    attempt_timeout_cap=max(1.0, fallback_cap),
                    skip_retry_on_timeout=False,
                    invocation_id=invocation_id,
                    primary_provider=primary_provider,
                    is_fallback=True,
                )
                usage = _extract_token_usage(ai_msg)
                if span_scope is not None:
                    span_scope.set_attribute("actual_provider", fallback_provider)
                    span_scope.set_attribute("actual_model", fallback_model)
                    span_scope.set_attribute("fallback_used", True)
                    span_scope.set_attribute("primary_error_category", primary_category)
                    if usage.input_tokens is not None:
                        span_scope.set_attribute("input_tokens", usage.input_tokens)
                    if usage.output_tokens is not None:
                        span_scope.set_attribute("output_tokens", usage.output_tokens)
                    if usage.total_tokens is not None:
                        span_scope.set_attribute("total_tokens", usage.total_tokens)
                return ChatCompletionResult(
                    message=ai_msg,
                    provider=fallback_provider,
                    model=fallback_model,
                    fallback_used=True,
                    token_usage=usage,
                    duration_ms=int((time.monotonic() - started) * 1000),
                    primary_error_category=primary_category,
                )

    async def ainvoke_structured(
        self,
        messages: list[BaseMessage],
        *,
        schema: type[TModel],
        run_id: str | None = None,
        max_repair_attempts: int = 1,
        max_tokens: int | None = None,
        deadline_monotonic: float | None = None,
        attempt_timeout_seconds: float | None = None,
    ) -> StructuredCompletionResult:
        """Execute async structured output with validation, bounded repair, and fallback."""
        messages = SecurityPolicyEngine(self._settings).minimize_external_llm_messages(messages)
        if not is_litellm_loaded():
            await asyncio.to_thread(_load_litellm)
        primary_model = self._settings.llm_primary_model
        primary_key = resolve_api_key_for_model(primary_model, self._settings)
        if not primary_key:
            raise ExternalServicePermanentError(
                f"Primary LLM provider '{extract_provider_name(primary_model)}' is not configured"
            )
        if not check_model_capabilities(primary_model, require_structured=True):
            raise ExternalServicePermanentError(
                f"Configured primary model '{primary_model}' does not support structured outputs"
            )

        fallback_available = self._has_capable_fallback(
            require_tools=False,
            require_structured=True,
        )
        primary_deadline, primary_cap, skip_primary = self._plan_call_budgets(
            deadline_monotonic=deadline_monotonic,
            attempt_timeout_seconds=attempt_timeout_seconds,
            fallback_available=fallback_available,
        )

        primary_provider = extract_provider_name(primary_model)
        invocation_id = uuid.uuid4().hex[:16]
        tracer = self._tracer()
        span_ctx = (
            tracer.start_span(
                "llm.structured",
                kind=SpanKind.LLM_INVOCATION,
                agent_run_id=run_id,
                attributes={
                    "invocation_id": invocation_id,
                    "call_kind": "structured",
                    "schema_name": schema.__name__,
                    "primary_provider": primary_provider,
                    "primary_model": primary_model,
                },
            )
            if tracer is not None
            else nullcontext()
        )

        with span_ctx as span_scope:
            started = time.monotonic()
            try:
                if skip_primary:
                    skip_err = ExternalServiceError(
                        "Switching to fallback provider due to limited remaining workflow budget"
                    )
                    skip_err.error_category = "budget_reserved_for_fallback"  # type: ignore[attr-defined]
                    skip_err.fallback_eligible = True  # type: ignore[attr-defined]
                    raise skip_err

                parsed, usage, repaired = await self._call_structured_with_retries_and_repair(
                    model_id=primary_model,
                    api_key=primary_key,
                    messages=messages,
                    schema=schema,
                    run_id=run_id,
                    max_repair_attempts=max_repair_attempts,
                    max_tokens=max_tokens,
                    phase_deadline=primary_deadline,
                    attempt_timeout_cap=primary_cap,
                    skip_retry_on_timeout=fallback_available,
                    invocation_id=invocation_id,
                    primary_provider=primary_provider,
                    is_fallback=False,
                )
                if span_scope is not None:
                    span_scope.set_attribute("actual_provider", primary_provider)
                    span_scope.set_attribute("actual_model", primary_model)
                    span_scope.set_attribute("fallback_used", False)
                    span_scope.set_attribute("repaired", repaired)
                    if usage.input_tokens is not None:
                        span_scope.set_attribute("input_tokens", usage.input_tokens)
                    if usage.output_tokens is not None:
                        span_scope.set_attribute("output_tokens", usage.output_tokens)
                    if usage.total_tokens is not None:
                        span_scope.set_attribute("total_tokens", usage.total_tokens)
                return StructuredCompletionResult(
                    parsed=parsed,
                    provider=primary_provider,
                    model=primary_model,
                    fallback_used=False,
                    token_usage=usage,
                    duration_ms=int((time.monotonic() - started) * 1000),
                    repaired=repaired,
                )
            except ExternalServiceError as primary_exc:
                fallback_target = self._resolve_fallback_target(
                    primary_exc=primary_exc,
                    require_tools=False,
                    require_structured=True,
                )
                if fallback_target is None:
                    raise

                fallback_model, fallback_key = fallback_target
                fallback_provider = extract_provider_name(fallback_model)
                primary_category = getattr(primary_exc, "error_category", "provider_unavailable")
                fallback_cap = float(self._settings.llm_request_timeout_seconds)
                if deadline_monotonic is not None:
                    remaining_fb = deadline_monotonic - time.monotonic()
                    if remaining_fb <= 0.5:
                        raise primary_exc
                    fallback_cap = min(fallback_cap, remaining_fb)

                logger.warning(
                    "Falling back to secondary LLM provider for structured output",
                    extra={
                        "run_id": run_id,
                        "primary_model": primary_model,
                        "fallback_model": fallback_model,
                        "error_category": primary_category,
                    },
                )
                parsed, usage, repaired = await self._call_structured_with_retries_and_repair(
                    model_id=fallback_model,
                    api_key=fallback_key,
                    messages=messages,
                    schema=schema,
                    run_id=run_id,
                    max_repair_attempts=max_repair_attempts,
                    max_tokens=max_tokens,
                    phase_deadline=deadline_monotonic,
                    attempt_timeout_cap=max(1.0, fallback_cap),
                    skip_retry_on_timeout=False,
                    invocation_id=invocation_id,
                    primary_provider=primary_provider,
                    is_fallback=True,
                )
                if span_scope is not None:
                    span_scope.set_attribute("actual_provider", fallback_provider)
                    span_scope.set_attribute("actual_model", fallback_model)
                    span_scope.set_attribute("fallback_used", True)
                    span_scope.set_attribute("primary_error_category", primary_category)
                    span_scope.set_attribute("repaired", repaired)
                    if usage.input_tokens is not None:
                        span_scope.set_attribute("input_tokens", usage.input_tokens)
                    if usage.output_tokens is not None:
                        span_scope.set_attribute("output_tokens", usage.output_tokens)
                    if usage.total_tokens is not None:
                        span_scope.set_attribute("total_tokens", usage.total_tokens)
                return StructuredCompletionResult(
                    parsed=parsed,
                    provider=fallback_provider,
                    model=fallback_model,
                    fallback_used=True,
                    token_usage=usage,
                    duration_ms=int((time.monotonic() - started) * 1000),
                    repaired=repaired,
                    primary_error_category=primary_category,
                )

    def _resolve_fallback_target(
        self,
        *,
        primary_exc: ExternalServiceError,
        require_tools: bool,
        require_structured: bool,
    ) -> tuple[str, str] | None:
        fallback_model = self._settings.llm_fallback_model
        if not self._settings.llm_fallback_enabled or not fallback_model:
            return None
        if isinstance(primary_exc, ExternalServicePermanentError):
            return None
        if not getattr(primary_exc, "fallback_eligible", True):
            return None
        fallback_key = resolve_api_key_for_model(fallback_model, self._settings)
        if not fallback_key:
            return None
        if not check_model_capabilities(
            fallback_model,
            require_tools=require_tools,
            require_structured=require_structured,
        ):
            logger.warning(
                "Fallback model lacks required capabilities; skipping fallback",
                extra={
                    "fallback_model": fallback_model,
                    "require_tools": require_tools,
                    "require_structured": require_structured,
                },
            )
            return None
        return fallback_model, fallback_key

    async def _call_chat_with_retries(
        self,
        *,
        model_id: str,
        api_key: str,
        messages: list[BaseMessage],
        tools: list[Any] | None,
        run_id: str | None,
        phase_deadline: float | None = None,
        attempt_timeout_cap: float | None = None,
        skip_retry_on_timeout: bool = False,
        invocation_id: str | None = None,
        primary_provider: str | None = None,
        is_fallback: bool = False,
    ) -> AIMessage:
        def _make_runnable(attempt_timeout: float) -> Any:
            llm = self._build_chat_model(
                model_id=model_id,
                api_key=api_key,
                request_timeout=attempt_timeout,
            )
            return llm.bind_tools(tools) if tools else llm

        raw = await self._invoke_with_retry(
            make_runnable=_make_runnable,
            messages=messages,
            model_id=model_id,
            run_id=run_id,
            phase_deadline=phase_deadline,
            attempt_timeout_cap=attempt_timeout_cap
            or float(self._settings.llm_request_timeout_seconds),
            skip_retry_on_timeout=skip_retry_on_timeout,
            call_kind="chat",
            operation_name="litellm.ainvoke_chat",
            invocation_id=invocation_id,
            primary_provider=primary_provider,
            is_fallback=is_fallback,
        )
        if not isinstance(raw, AIMessage):
            raise ExternalServicePermanentError("LLM provider returned unexpected message format")
        return raw

    async def _call_structured_with_retries_and_repair(
        self,
        *,
        model_id: str,
        api_key: str,
        messages: list[BaseMessage],
        schema: type[TModel],
        run_id: str | None,
        max_repair_attempts: int,
        max_tokens: int | None = None,
        phase_deadline: float | None = None,
        attempt_timeout_cap: float | None = None,
        skip_retry_on_timeout: bool = False,
        invocation_id: str | None = None,
        primary_provider: str | None = None,
        is_fallback: bool = False,
    ) -> tuple[TModel, TokenUsage, bool]:
        def _make_runnable(attempt_timeout: float) -> Any:
            llm = self._build_chat_model(
                model_id=model_id,
                api_key=api_key,
                max_tokens=max_tokens,
                request_timeout=attempt_timeout,
            )
            return llm.with_structured_output(
                schema,
                method="json_schema",
                include_raw=True,
            )

        attempt_messages = list(messages)
        repaired = False
        cumulative_usage = TokenUsage()

        for repair_idx in range(max_repair_attempts + 1):
            parsing_error: Exception | None = None
            result: Any = None
            try:
                result = await self._invoke_with_retry(
                    make_runnable=_make_runnable,
                    messages=attempt_messages,
                    model_id=model_id,
                    run_id=run_id,
                    phase_deadline=phase_deadline,
                    attempt_timeout_cap=attempt_timeout_cap
                    or float(self._settings.llm_request_timeout_seconds),
                    skip_retry_on_timeout=skip_retry_on_timeout,
                    call_kind="structured",
                    operation_name=f"litellm.ainvoke_structured.{schema.__name__}",
                    invocation_id=invocation_id,
                    primary_provider=primary_provider,
                    is_fallback=is_fallback,
                    repair_attempt=repair_idx,
                )
            except ExternalServicePermanentError as perm_exc:
                cause_txt = str(perm_exc.__cause__ or perm_exc).lower()
                if "json_validate_failed" in cause_txt and repair_idx < max_repair_attempts:
                    parsing_error = perm_exc
                else:
                    raise

            parsed_obj: Any = None
            raw_msg: AIMessage | None = None

            if parsing_error is None:
                if isinstance(result, BaseModel):
                    parsed_obj = result
                elif isinstance(result, dict):
                    raw_candidate = result.get("raw")
                    if isinstance(raw_candidate, AIMessage):
                        raw_msg = raw_candidate
                    parsed_obj = result.get("parsed")
                    err_candidate = result.get("parsing_error")
                    if isinstance(err_candidate, Exception):
                        parsing_error = err_candidate
                else:
                    parsing_error = ValueError("Unexpected structured response container")

            attempt_usage = _extract_token_usage(raw_msg) if raw_msg else TokenUsage()
            cumulative_usage = _add_token_usage(cumulative_usage, attempt_usage)

            if parsed_obj is not None and parsing_error is None:
                try:
                    validated = (
                        parsed_obj
                        if isinstance(parsed_obj, schema)
                        else schema.model_validate(parsed_obj)
                    )
                    return validated, cumulative_usage, repaired
                except ValidationError as val_exc:
                    parsing_error = val_exc

            if repair_idx >= max_repair_attempts:
                logger.warning(
                    "Structured output validation failed after repair budget",
                    extra={
                        "run_id": run_id,
                        "model": model_id,
                        "error_category": "structured_output_invalid",
                        "exception_class": type(parsing_error).__name__ if parsing_error else None,
                    },
                )
                raise StructuredOutputValidationError(
                    "Model returned an invalid structured response"
                ) from parsing_error

            repaired = True
            safe_hint = (
                sanitize_log_text(str(parsing_error))[:200] if parsing_error else "Invalid JSON"
            )
            err_hint = (
                SecurityPolicyEngine(self._settings).sanitize_output(safe_hint).sanitized_text
                or safe_hint
            )
            attempt_messages = [
                *messages,
                HumanMessage(
                    content=(
                        "Your previous response did not match the required JSON schema. "
                        f"Validation issue: {err_hint}. Return ONLY valid JSON matching the schema."
                    )
                ),
            ]

        raise StructuredOutputValidationError("Structured output validation failed")

    def _emit_llm_attempt_event(
        self,
        *,
        invocation_id: str,
        call_kind: Literal["chat", "structured"],
        operation_name: str,
        primary_provider: str,
        provider: str,
        model_id: str,
        run_id: str | None,
        attempt_number: int,
        repair_attempt: int,
        is_retry: bool,
        is_fallback: bool,
        status: LLMInvocationStatus,
        started_at: str,
        latency_ms: int,
        usage: TokenUsage | None = None,
        error_category: str | None = None,
        abandoned_executor_thread: bool = False,
        counts_toward_totals: bool = True,
        trace_id: str | None = None,
        span_id: str | None = None,
        parent_span_id: str | None = None,
    ) -> None:
        tracer = self._tracer()
        if tracer is None:
            return
        tok = usage or TokenUsage()
        has_tokens = (
            tok.input_tokens is not None
            or tok.output_tokens is not None
            or tok.total_tokens is not None
        )
        usage_source = (
            TelemetryUsageSource.PROVIDER_REPORTED
            if (status == LLMInvocationStatus.SUCCEEDED and has_tokens)
            else TelemetryUsageSource.UNAVAILABLE
        )
        cost_usd = (
            estimate_llm_cost_usd(
                model=model_id,
                input_tokens=tok.input_tokens,
                output_tokens=tok.output_tokens,
            )
            if status == LLMInvocationStatus.SUCCEEDED
            else None
        )
        tracer.record_llm_usage(
            LLMUsageEventRecord(
                event_id=uuid.uuid4().hex[:16],
                invocation_id=invocation_id,
                trace_id=trace_id,
                span_id=span_id,
                parent_span_id=parent_span_id,
                agent_run_id=run_id,
                call_kind=call_kind,
                operation_name=operation_name,
                primary_provider=primary_provider,
                provider=provider,
                model=model_id,
                attempt_number=attempt_number,
                repair_attempt=repair_attempt,
                is_retry=is_retry,
                is_fallback=is_fallback,
                status=status,
                started_at=started_at,
                ended_at=datetime.now(UTC).isoformat(),
                latency_ms=max(0, latency_ms),
                input_tokens=tok.input_tokens if counts_toward_totals else None,
                output_tokens=tok.output_tokens if counts_toward_totals else None,
                total_tokens=tok.total_tokens if counts_toward_totals else None,
                usage_source=usage_source,
                estimated_cost_usd=cost_usd if counts_toward_totals else None,
                error_category=error_category,
                abandoned_executor_thread=abandoned_executor_thread,
                counts_toward_totals=counts_toward_totals,
            )
        )

    async def _invoke_with_retry(
        self,
        *,
        make_runnable: Callable[[float], Any],
        messages: list[BaseMessage],
        model_id: str,
        run_id: str | None,
        phase_deadline: float | None,
        attempt_timeout_cap: float,
        skip_retry_on_timeout: bool,
        call_kind: Literal["chat", "structured"] = "chat",
        operation_name: str = "litellm.invoke",
        invocation_id: str | None = None,
        primary_provider: str | None = None,
        is_fallback: bool = False,
        repair_attempt: int = 0,
    ) -> Any:
        max_attempts = self._settings.llm_max_retries + 1
        provider = extract_provider_name(model_id)
        resolved_primary_provider = primary_provider or provider
        resolved_invocation_id = invocation_id or uuid.uuid4().hex[:16]
        tracer = self._tracer()
        last_exc: Exception | None = None

        for attempt in range(max_attempts):
            remaining = (phase_deadline - time.monotonic()) if phase_deadline is not None else None
            if remaining is not None and remaining <= 0.5:
                budget_err = ExternalServiceError("LLM execution deadline exceeded")
                budget_err.error_category = "execution_timeout"  # type: ignore[attr-defined]
                budget_err.fallback_eligible = True  # type: ignore[attr-defined]
                raise budget_err from last_exc

            attempt_timeout = (
                max(1.0, min(attempt_timeout_cap, remaining))
                if remaining is not None
                else max(1.0, attempt_timeout_cap)
            )
            runnable = make_runnable(attempt_timeout)
            attempt_number = attempt + 1
            is_retry = attempt > 0

            started_wall = datetime.now(UTC).isoformat()
            started = time.monotonic()
            guard: dict[str, Any] = {"lock": threading.Lock(), "cancelled": False}
            ctx_token = _CANCEL_GUARD_CTX.set(guard)
            invoke_task: asyncio.Task[Any] | None = None
            attempt_recorded = False

            attempt_span_ctx = (
                tracer.start_span(
                    "llm.attempt",
                    kind=SpanKind.LLM_ATTEMPT,
                    agent_run_id=run_id,
                    attributes={
                        "invocation_id": resolved_invocation_id,
                        "call_kind": call_kind,
                        "provider": provider,
                        "model": model_id,
                        "attempt_number": attempt_number,
                        "repair_attempt": repair_attempt,
                        "is_retry": is_retry,
                        "is_fallback": is_fallback,
                    },
                )
                if tracer is not None
                else nullcontext()
            )

            retry_delay: float | None = None
            try:
                with attempt_span_ctx as attempt_scope:
                    span_trace_id = attempt_scope.snapshot.trace_id if attempt_scope else None
                    span_id_val = attempt_scope.snapshot.span_id if attempt_scope else None
                    parent_span_val = (
                        attempt_scope.snapshot.parent_span_id if attempt_scope else None
                    )

                    def _make_abandoned_cb(
                        *,
                        t_id: str | None = span_trace_id,
                        s_id: str | None = span_id_val,
                        p_id: str | None = parent_span_val,
                        s_wall: str = started_wall,
                        att_num: int = attempt_number,
                        ret_flag: bool = is_retry,
                    ) -> Callable[[int, str | None], None]:
                        def _on_settled(settled_ms: int, err_cat: str | None) -> None:
                            self._emit_llm_attempt_event(
                                invocation_id=resolved_invocation_id,
                                call_kind=call_kind,
                                operation_name=operation_name,
                                primary_provider=resolved_primary_provider,
                                provider=provider,
                                model_id=model_id,
                                run_id=run_id,
                                attempt_number=att_num,
                                repair_attempt=repair_attempt,
                                is_retry=ret_flag,
                                is_fallback=is_fallback,
                                status=LLMInvocationStatus.ABANDONED,
                                started_at=s_wall,
                                latency_ms=settled_ms,
                                usage=None,
                                error_category=err_cat,
                                abandoned_executor_thread=True,
                                counts_toward_totals=False,
                                trace_id=t_id,
                                span_id=s_id,
                                parent_span_id=p_id,
                            )

                        return _on_settled

                    try:
                        # Bounded asyncio.wait + short grace window avoids 60s stalls when
                        # run_in_executor inside litellm.acompletion ignores cancellation.
                        invoke_task = asyncio.create_task(runnable.ainvoke(messages))
                        done, _ = await asyncio.wait(
                            {invoke_task}, timeout=attempt_timeout + 3.0
                        )
                        if not done:
                            with guard["lock"]:
                                guard["cancelled"] = True
                            cleanup_started = time.monotonic()
                            invoke_task.cancel()
                            done_after_cancel, _ = await asyncio.wait({invoke_task}, timeout=0.5)
                            cancel_cleanup_ms = int((time.monotonic() - cleanup_started) * 1000)
                            abandoned = not bool(done_after_cancel)
                            elapsed_ms = int((time.monotonic() - started) * 1000)
                            if abandoned:
                                _attach_abandoned_task_drain(
                                    invoke_task,
                                    started_monotonic=started,
                                    on_settled=_make_abandoned_cb(),
                                )
                            if attempt_scope is not None:
                                attempt_scope.mark_error(
                                    status=SpanStatus.TIMEOUT,
                                    error_category="timeout",
                                )
                            attempt_recorded = True
                            self._emit_llm_attempt_event(
                                invocation_id=resolved_invocation_id,
                                call_kind=call_kind,
                                operation_name=operation_name,
                                primary_provider=resolved_primary_provider,
                                provider=provider,
                                model_id=model_id,
                                run_id=run_id,
                                attempt_number=attempt_number,
                                repair_attempt=repair_attempt,
                                is_retry=is_retry,
                                is_fallback=is_fallback,
                                status=LLMInvocationStatus.TIMEOUT,
                                started_at=started_wall,
                                latency_ms=elapsed_ms,
                                usage=None,
                                error_category="timeout",
                                abandoned_executor_thread=abandoned,
                                counts_toward_totals=False,
                                trace_id=span_trace_id,
                                span_id=span_id_val,
                                parent_span_id=parent_span_val,
                            )
                            logger.warning(
                                "LLM provider invocation exceeded bounded wait",
                                extra={
                                    "run_id": run_id,
                                    "provider": provider,
                                    "model": model_id,
                                    "attempt_timeout_s": round(attempt_timeout, 2),
                                    "provider_wait_ms": elapsed_ms,
                                    "cancel_cleanup_ms": cancel_cleanup_ms,
                                    "abandoned_executor_thread": abandoned,
                                },
                            )
                            raise TimeoutError(
                                f"LLM attempt exceeded bounded {attempt_timeout + 3.0:.1f}s wait"
                            )

                        raw_result = invoke_task.result()
                        elapsed_ms = int((time.monotonic() - started) * 1000)
                        extracted_usage = _extract_raw_usage_from_result(raw_result)
                        attempt_recorded = True
                        if attempt_scope is not None:
                            if extracted_usage.input_tokens is not None:
                                attempt_scope.set_attribute(
                                    "input_tokens", extracted_usage.input_tokens
                                )
                            if extracted_usage.output_tokens is not None:
                                attempt_scope.set_attribute(
                                    "output_tokens", extracted_usage.output_tokens
                                )
                            if extracted_usage.total_tokens is not None:
                                attempt_scope.set_attribute(
                                    "total_tokens", extracted_usage.total_tokens
                                )
                        self._emit_llm_attempt_event(
                            invocation_id=resolved_invocation_id,
                            call_kind=call_kind,
                            operation_name=operation_name,
                            primary_provider=resolved_primary_provider,
                            provider=provider,
                            model_id=model_id,
                            run_id=run_id,
                            attempt_number=attempt_number,
                            repair_attempt=repair_attempt,
                            is_retry=is_retry,
                            is_fallback=is_fallback,
                            status=LLMInvocationStatus.SUCCEEDED,
                            started_at=started_wall,
                            latency_ms=elapsed_ms,
                            usage=extracted_usage,
                            counts_toward_totals=True,
                            trace_id=span_trace_id,
                            span_id=span_id_val,
                            parent_span_id=parent_span_val,
                        )
                        return raw_result
                    except asyncio.CancelledError:
                        with guard["lock"]:
                            guard["cancelled"] = True
                        abandoned = False
                        if invoke_task is not None and not invoke_task.done():
                            invoke_task.cancel()
                            done_after_cancel, _ = await asyncio.wait({invoke_task}, timeout=0.2)
                            abandoned = not bool(done_after_cancel)
                            if abandoned:
                                _attach_abandoned_task_drain(
                                    invoke_task,
                                    started_monotonic=started,
                                    on_settled=_make_abandoned_cb(),
                                )
                        elapsed_ms = int((time.monotonic() - started) * 1000)
                        if attempt_scope is not None:
                            attempt_scope.mark_error(
                                status=SpanStatus.CANCELLED,
                                error_category="cancelled",
                            )
                        self._emit_llm_attempt_event(
                            invocation_id=resolved_invocation_id,
                            call_kind=call_kind,
                            operation_name=operation_name,
                            primary_provider=resolved_primary_provider,
                            provider=provider,
                            model_id=model_id,
                            run_id=run_id,
                            attempt_number=attempt_number,
                            repair_attempt=repair_attempt,
                            is_retry=is_retry,
                            is_fallback=is_fallback,
                            status=LLMInvocationStatus.CANCELLED,
                            started_at=started_wall,
                            latency_ms=elapsed_ms,
                            usage=None,
                            error_category="cancelled",
                            abandoned_executor_thread=abandoned,
                            counts_toward_totals=False,
                            trace_id=span_trace_id,
                            span_id=span_id_val,
                            parent_span_id=parent_span_val,
                        )
                        raise
                    except Exception as exc:
                        with guard["lock"]:
                            guard["cancelled"] = True
                        duration_ms = int((time.monotonic() - started) * 1000)
                        category, retryable, fallback_eligible = _classify_llm_exception(exc)
                        last_exc = exc

                        if not attempt_recorded:
                            status_enum = (
                                LLMInvocationStatus.RATE_LIMITED
                                if category == "rate_limited"
                                else (
                                    LLMInvocationStatus.TIMEOUT
                                    if category == "timeout"
                                    else LLMInvocationStatus.PROVIDER_ERROR
                                )
                            )
                            if attempt_scope is not None:
                                span_err_status = (
                                    SpanStatus.RATE_LIMITED
                                    if category == "rate_limited"
                                    else (
                                        SpanStatus.TIMEOUT
                                        if category == "timeout"
                                        else SpanStatus.ERROR
                                    )
                                )
                                attempt_scope.mark_error(
                                    status=span_err_status,
                                    error_category=category,
                                )
                            self._emit_llm_attempt_event(
                                invocation_id=resolved_invocation_id,
                                call_kind=call_kind,
                                operation_name=operation_name,
                                primary_provider=resolved_primary_provider,
                                provider=provider,
                                model_id=model_id,
                                run_id=run_id,
                                attempt_number=attempt_number,
                                repair_attempt=repair_attempt,
                                is_retry=is_retry,
                                is_fallback=is_fallback,
                                status=status_enum,
                                started_at=started_wall,
                                latency_ms=duration_ms,
                                usage=None,
                                error_category=category,
                                counts_toward_totals=False,
                                trace_id=span_trace_id,
                                span_id=span_id_val,
                                parent_span_id=parent_span_val,
                            )

                        if not retryable:
                            logger.warning(
                                "Non-retryable LLM provider error",
                                extra={
                                    "run_id": run_id,
                                    "provider": provider,
                                    "model": model_id,
                                    "error_category": category,
                                    "exception_class": type(exc).__name__,
                                    "error_detail": sanitize_log_text(str(exc))[:250],
                                    "duration_ms": duration_ms,
                                },
                            )
                            if category in ("auth_error", "invalid_request"):
                                err = ExternalServicePermanentError(
                                    "LLM provider rejected the request configuration"
                                )
                                err.error_category = category  # type: ignore[attr-defined]
                                raise err from exc
                            raise

                        if category == "timeout" and skip_retry_on_timeout:
                            logger.warning(
                                "Primary LLM timed out; skipping retries for fallback",
                                extra={
                                    "run_id": run_id,
                                    "provider": provider,
                                    "model": model_id,
                                    "error_category": category,
                                    "duration_ms": duration_ms,
                                    "attempt_timeout_s": round(attempt_timeout, 2),
                                },
                            )
                            timeout_err = ExternalServiceError("LLM provider request timed out")
                            timeout_err.error_category = "timeout"  # type: ignore[attr-defined]
                            timeout_err.fallback_eligible = fallback_eligible  # type: ignore[attr-defined]
                            raise timeout_err from exc

                        if attempt == max_attempts - 1:
                            logger.error(
                                "LLM provider retries exhausted",
                                extra={
                                    "run_id": run_id,
                                    "provider": provider,
                                    "model": model_id,
                                    "error_category": category,
                                    "exception_class": type(exc).__name__,
                                    "retry_attempt": attempt,
                                    "duration_ms": duration_ms,
                                },
                            )
                            if category == "rate_limited":
                                rate_err = ExternalServiceRateLimitError(
                                    "LLM provider rate limit exceeded",
                                    retry_after_seconds=_extract_retry_after(exc),
                                )
                                rate_err.error_category = category  # type: ignore[attr-defined]
                                rate_err.fallback_eligible = fallback_eligible  # type: ignore[attr-defined]
                                raise rate_err from exc
                            svc_err = ExternalServiceError(
                                "LLM provider is temporarily unavailable"
                            )
                            svc_err.error_category = category  # type: ignore[attr-defined]
                            svc_err.fallback_eligible = fallback_eligible  # type: ignore[attr-defined]
                            raise svc_err from exc

                        retry_after = (
                            _extract_retry_after(exc) if category == "rate_limited" else None
                        )
                        delay = (
                            min(max(retry_after + 0.5, 1.0), 10.0)
                            if retry_after is not None
                            else float(min(2**attempt, 4))
                        )
                        if phase_deadline is not None:
                            rem_after_sleep = phase_deadline - (time.monotonic() + delay)
                            if rem_after_sleep < 3.0:
                                logger.warning(
                                    "Skipping LLM retry due to low remaining workflow budget",
                                    extra={
                                        "run_id": run_id,
                                        "provider": provider,
                                        "model": model_id,
                                        "error_category": category,
                                        "retry_delay_s": delay,
                                        "remaining_after_sleep_s": round(rem_after_sleep, 2),
                                    },
                                )
                                budget_err = ExternalServiceError(
                                    "LLM provider is temporarily unavailable"
                                )
                                budget_err.error_category = category  # type: ignore[attr-defined]
                                budget_err.fallback_eligible = fallback_eligible  # type: ignore[attr-defined]
                                raise budget_err from exc

                        logger.warning(
                            "Transient LLM error; retrying",
                            extra={
                                "run_id": run_id,
                                "provider": provider,
                                "model": model_id,
                                "error_category": category,
                                "retry_attempt": attempt + 1,
                                "retry_delay_s": delay,
                                "duration_ms": duration_ms,
                            },
                        )
                        retry_delay = delay
            finally:
                _CANCEL_GUARD_CTX.reset(ctx_token)

            if retry_delay is not None:
                await asyncio.sleep(retry_delay)

        raise ExternalServiceError("LLM provider invocation failed") from last_exc
