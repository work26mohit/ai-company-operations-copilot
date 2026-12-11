"""Centralized in-process LiteLLM gateway with retry ownership and capability-aware fallback."""

from __future__ import annotations

import asyncio
import logging
import os
import re
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, TypeVar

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

if TYPE_CHECKING:
    from langchain_litellm import ChatLiteLLM

logger = logging.getLogger(__name__)

_LITELLM_CONFIGURED = False


def _load_litellm() -> Any:
    """Import and configure litellm lazily so FastAPI boots and passes /health quickly."""
    global _LITELLM_CONFIGURED
    os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
    import litellm

    if not _LITELLM_CONFIGURED:
        # LiteLLMGateway owns retries exclusively; disable internal LiteLLM retry multiplication.
        litellm.num_retries = 0
        litellm.suppress_debug_info = True
        # Drop provider-unsupported optional params (e.g., temperature on Gemini 3.5 Flash Lite).
        litellm.drop_params = True
        _LITELLM_CONFIGURED = True
    return litellm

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

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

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

    def _build_chat_model(self, *, model_id: str, api_key: str) -> ChatLiteLLM:
        _load_litellm()
        from langchain_litellm import ChatLiteLLM

        return ChatLiteLLM(
            model=model_id,
            api_key=api_key,
            temperature=self._settings.llm_temperature,
            max_tokens=self._settings.llm_max_output_tokens,
            request_timeout=self._settings.llm_request_timeout_seconds,
            max_retries=0,
        )

    async def ainvoke_chat(
        self,
        messages: list[BaseMessage],
        *,
        tools: list[Any] | None = None,
        run_id: str | None = None,
    ) -> ChatCompletionResult:
        """Execute a single async chat turn (with optional bound tools) and controlled fallback."""
        require_tools = bool(tools)
        primary_model = self._settings.llm_primary_model
        primary_key = resolve_api_key_for_model(primary_model, self._settings)
        if not primary_key:
            raise ExternalServicePermanentError(
                f"Primary LLM provider '{extract_provider_name(primary_model)}' is not configured"
            )

        started = time.monotonic()
        try:
            ai_msg = await self._call_chat_with_retries(
                model_id=primary_model,
                api_key=primary_key,
                messages=messages,
                tools=tools,
                run_id=run_id,
            )
            return ChatCompletionResult(
                message=ai_msg,
                provider=extract_provider_name(primary_model),
                model=primary_model,
                fallback_used=False,
                token_usage=_extract_token_usage(ai_msg),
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
            primary_category = getattr(primary_exc, "error_category", "provider_unavailable")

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
            )
            return ChatCompletionResult(
                message=ai_msg,
                provider=extract_provider_name(fallback_model),
                model=fallback_model,
                fallback_used=True,
                token_usage=_extract_token_usage(ai_msg),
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
    ) -> StructuredCompletionResult:
        """Execute async structured output with validation, bounded repair, and fallback."""
        primary_model = self._settings.llm_primary_model
        primary_key = resolve_api_key_for_model(primary_model, self._settings)
        if not primary_key:
            raise ExternalServicePermanentError(
                f"Primary LLM provider '{extract_provider_name(primary_model)}' is not configured"
            )

        started = time.monotonic()
        try:
            parsed, usage, repaired = await self._call_structured_with_retries_and_repair(
                model_id=primary_model,
                api_key=primary_key,
                messages=messages,
                schema=schema,
                run_id=run_id,
                max_repair_attempts=max_repair_attempts,
            )
            return StructuredCompletionResult(
                parsed=parsed,
                provider=extract_provider_name(primary_model),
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
            primary_category = getattr(primary_exc, "error_category", "provider_unavailable")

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
            )
            return StructuredCompletionResult(
                parsed=parsed,
                provider=extract_provider_name(fallback_model),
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
    ) -> AIMessage:
        llm = self._build_chat_model(model_id=model_id, api_key=api_key)
        runnable: Any = llm.bind_tools(tools) if tools else llm

        raw = await self._invoke_with_retry(
            runnable=runnable,
            messages=messages,
            model_id=model_id,
            run_id=run_id,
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
    ) -> tuple[TModel, TokenUsage, bool]:
        llm = self._build_chat_model(model_id=model_id, api_key=api_key)
        structured_runnable: Any = llm.with_structured_output(
            schema,
            method="json_schema",
            include_raw=True,
        )

        attempt_messages = list(messages)
        repaired = False

        for repair_idx in range(max_repair_attempts + 1):
            result = await self._invoke_with_retry(
                runnable=structured_runnable,
                messages=attempt_messages,
                model_id=model_id,
                run_id=run_id,
            )

            parsed_obj: Any = None
            raw_msg: AIMessage | None = None
            parsing_error: Exception | None = None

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

            usage = _extract_token_usage(raw_msg) if raw_msg else TokenUsage()

            if parsed_obj is not None and parsing_error is None:
                try:
                    validated = (
                        parsed_obj
                        if isinstance(parsed_obj, schema)
                        else schema.model_validate(parsed_obj)
                    )
                    return validated, usage, repaired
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
            err_hint = (
                sanitize_log_text(str(parsing_error))[:200] if parsing_error else "Invalid JSON"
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

    async def _invoke_with_retry(
        self,
        *,
        runnable: Any,
        messages: list[BaseMessage],
        model_id: str,
        run_id: str | None,
    ) -> Any:
        max_attempts = self._settings.llm_max_retries + 1
        provider = extract_provider_name(model_id)
        last_exc: Exception | None = None

        for attempt in range(max_attempts):
            started = time.monotonic()
            try:
                return await runnable.ainvoke(messages)
            except Exception as exc:
                duration_ms = int((time.monotonic() - started) * 1000)
                category, retryable, fallback_eligible = _classify_llm_exception(exc)
                last_exc = exc

                if not retryable:
                    logger.warning(
                        "Non-retryable LLM provider error",
                        extra={
                            "run_id": run_id,
                            "provider": provider,
                            "model": model_id,
                            "error_category": category,
                            "exception_class": type(exc).__name__,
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
                    svc_err = ExternalServiceError("LLM provider is temporarily unavailable")
                    svc_err.error_category = category  # type: ignore[attr-defined]
                    svc_err.fallback_eligible = fallback_eligible  # type: ignore[attr-defined]
                    raise svc_err from exc

                retry_after = _extract_retry_after(exc) if category == "rate_limited" else None
                delay = (
                    min(max(retry_after + 0.5, 1.0), 15.0)
                    if retry_after is not None
                    else float(min(2**attempt, 8))
                )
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
                await asyncio.sleep(delay)

        raise ExternalServiceError("LLM provider invocation failed") from last_exc
