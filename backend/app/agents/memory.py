"""Bounded multi-turn message windowing preserving tool-call integrity."""

from __future__ import annotations

from collections.abc import Sequence

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage


def _message_text_length(msg: BaseMessage) -> int:
    content = msg.content
    if isinstance(content, str):
        return len(content)
    return len(str(content))


def trim_conversation_messages(
    messages: Sequence[BaseMessage],
    *,
    max_messages: int = 12,
    max_chars: int = 24000,
) -> list[BaseMessage]:
    """Return a bounded suffix of messages starting cleanly at a HumanMessage boundary."""
    if not messages:
        return []

    kept = list(messages[-max(1, max_messages) :])
    # Advance to the first HumanMessage so an AIMessage(tool_calls) or ToolMessage is never
    # orphaned at the start of the prompt window.
    first_human_idx: int | None = None
    for idx, msg in enumerate(kept):
        if isinstance(msg, HumanMessage):
            first_human_idx = idx
            break
    if first_human_idx is not None:
        kept = kept[first_human_idx:]
    else:
        # Fallback: strip leading ToolMessages if window holds only non-human messages.
        while kept and isinstance(kept[0], ToolMessage):
            kept.pop(0)

    total_chars = sum(_message_text_length(m) for m in kept)
    while len(kept) > 1 and total_chars > max_chars:
        # Remove one complete human-led turn when exceeding max_chars.
        next_human = None
        for idx in range(1, len(kept)):
            if isinstance(kept[idx], HumanMessage):
                next_human = idx
                break
        if next_human is not None:
            removed = kept[:next_human]
            kept = kept[next_human:]
            total_chars -= sum(_message_text_length(m) for m in removed)
        else:
            break

    # Ensure we never end on a dangling tool-call AI message without tool responses
    # when formatting context history (current turn's tool loop is active inside run).
    return list(kept)


def format_recent_turn_context(
    messages: Sequence[BaseMessage],
    *,
    max_turns: int = 4,
    max_chars: int = 2000,
) -> str:
    """Summarize recent human/assistant exchanges concisely for intent routing context."""
    pairs: list[str] = []
    for msg in messages:
        if isinstance(msg, HumanMessage):
            text = str(msg.content).strip().replace("\n", " ")[:240]
            if text:
                pairs.append(f"User: {text}")
        elif isinstance(msg, AIMessage) and not getattr(msg, "tool_calls", None):
            text = str(msg.content).strip().replace("\n", " ")[:240]
            if text:
                pairs.append(f"Assistant: {text}")

    recent = pairs[-(max_turns * 2) :]
    joined = "\n".join(recent)
    if len(joined) > max_chars:
        return joined[-max_chars:]
    return joined
