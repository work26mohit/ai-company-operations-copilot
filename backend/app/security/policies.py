"""Unified security policy engine coordinating input, outbound, LLM, and output boundaries."""

from __future__ import annotations

from langchain_core.messages import BaseMessage, HumanMessage, SystemMessage, ToolMessage

from app.core.config import Settings
from app.security.input_guardrails import evaluate_input_guardrails
from app.security.outbound_guardrails import inspect_outbound_search_query
from app.security.output_guardrails import evaluate_output_guardrails
from app.security.pii import redact_for_boundary
from app.security.prompt_injection import sanitize_untrusted_content
from app.security.schemas import (
    DataBoundary,
    GuardrailAction,
    GuardrailDecision,
)


class SecurityPolicyEngine:
    """Single source of truth for deterministic input, LLM, outbound, and output policies."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def check_user_input(self, raw_input: str) -> GuardrailDecision:
        """Apply normalization, size bounds, secret blocking, and direct injection checks."""
        return evaluate_input_guardrails(
            raw_input,
            max_input_chars=self._settings.agent_max_input_chars,
            block_injection=self._settings.guardrails_block_prompt_injection,
            block_secrets=self._settings.guardrails_block_input_secrets,
        )

    def check_outbound_search(self, raw_query: str) -> GuardrailDecision:
        """Enforce strict pre-transmission filtering before external Tavily web searches."""
        return inspect_outbound_search_query(raw_query)

    def minimize_external_llm_messages(self, messages: list[BaseMessage]) -> list[BaseMessage]:
        """Minimize unnecessary secrets/PII in user/tool messages sent to external LLM gateways."""
        if not self._settings.guardrails_minimize_external_llm_context:
            return messages
        minimized: list[BaseMessage] = []
        redact_pii = self._settings.enable_pii_redaction
        for msg in messages:
            if isinstance(msg, SystemMessage):
                minimized.append(msg)
                continue
            content = msg.content
            if isinstance(content, str):
                cleaned, _, _ = redact_for_boundary(
                    content,
                    boundary=DataBoundary.EXTERNAL_LLM,
                    redact_pii=redact_pii,
                    allow_business_identifiers=True,
                )
                if isinstance(msg, HumanMessage):
                    minimized.append(HumanMessage(content=cleaned, id=msg.id))
                elif isinstance(msg, ToolMessage):
                    minimized.append(
                        ToolMessage(
                            content=cleaned,
                            tool_call_id=msg.tool_call_id,
                            name=msg.name,
                            id=msg.id,
                        )
                    )
                else:
                    minimized.append(msg.model_copy(update={"content": cleaned}))
            else:
                minimized.append(msg)
        return minimized

    def sanitize_output(
        self,
        text: str,
        *,
        redact_pii: bool | None = None,
    ) -> GuardrailDecision:
        """Apply final output redaction without mutating committed business transaction IDs."""
        effective_pii = (
            self._settings.guardrails_redact_output_pii if redact_pii is None else redact_pii
        )
        return evaluate_output_guardrails(
            text,
            boundary=DataBoundary.USER_OUTPUT,
            redact_pii=effective_pii,
        )

    @staticmethod
    def sanitize_untrusted_text(text: str) -> str:
        """Strip XML role/evidence delimiter breakouts from untrusted documents, web, or tickets."""
        return sanitize_untrusted_content(text)

    @staticmethod
    def should_halt_execution(decision: GuardrailDecision) -> bool:
        """Both BLOCKED and REQUIRES_REVIEW halt execution cleanly unless explicitly reviewed."""
        return decision.action in (GuardrailAction.BLOCKED, GuardrailAction.REQUIRES_REVIEW)
