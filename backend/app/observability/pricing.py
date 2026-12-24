"""Conservative deterministic model cost estimation for LLM usage telemetry."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ModelPricePerMillion:
    """USD price per 1M input/output tokens."""

    input_usd_per_million: float
    output_usd_per_million: float


# Approximate published list rates (USD per 1M tokens). Unknown models always return None.
_MODEL_PRICING: dict[str, ModelPricePerMillion] = {
    "gemini/gemini-2.5-flash": ModelPricePerMillion(0.15, 0.60),
    "gemini/gemini-2.5-flash-lite": ModelPricePerMillion(0.10, 0.40),
    "gemini/gemini-2.5-pro": ModelPricePerMillion(1.25, 10.00),
    "gemini/gemini-2.0-flash": ModelPricePerMillion(0.10, 0.40),
    "gemini/gemini-2.0-flash-lite": ModelPricePerMillion(0.075, 0.30),
    "gemini/gemini-1.5-flash": ModelPricePerMillion(0.075, 0.30),
    "gemini/gemini-1.5-pro": ModelPricePerMillion(1.25, 5.00),
    "groq/llama-3.3-70b-versatile": ModelPricePerMillion(0.59, 0.79),
    "groq/llama-3.1-8b-instant": ModelPricePerMillion(0.05, 0.08),
    "groq/qwen/qwen3-32b": ModelPricePerMillion(0.29, 0.59),
    "groq/mixtral-8x7b-32768": ModelPricePerMillion(0.24, 0.24),
    "openai/gpt-4o-mini": ModelPricePerMillion(0.15, 0.60),
    "openai/gpt-4o": ModelPricePerMillion(2.50, 10.00),
}


def estimate_llm_cost_usd(
    *,
    model: str,
    input_tokens: int | None,
    output_tokens: int | None,
) -> float | None:
    """Return estimated USD cost when model pricing and token counts are both available.

    Never fabricates zero cost when token usage or model rates are unknown.
    """
    if input_tokens is None or output_tokens is None:
        return None
    if input_tokens < 0 or output_tokens < 0:
        return None
    rate = _MODEL_PRICING.get(model.strip().lower())
    if rate is None:
        return None
    raw_cost = (
        input_tokens * rate.input_usd_per_million
        + output_tokens * rate.output_usd_per_million
    ) / 1_000_000.0
    return round(raw_cost, 8)
