"""Trace and span correlation helpers backed by async-safe ContextVars."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar, Token
from dataclasses import dataclass

from app.core.logging import (
    agent_run_id_ctx,
    parent_span_id_ctx,
    span_id_ctx,
    trace_id_ctx,
)

__all__ = [
    "TraceSnapshot",
    "agent_run_id_ctx",
    "bind_span_context",
    "conversation_id_ctx",
    "generate_span_id",
    "generate_trace_id",
    "get_current_trace_snapshot",
    "parent_span_id_ctx",
    "span_id_ctx",
    "thread_id_ctx",
    "trace_id_ctx",
    "user_id_ctx",
]

user_id_ctx: ContextVar[str | None] = ContextVar("obs_user_id", default=None)
conversation_id_ctx: ContextVar[str | None] = ContextVar("obs_conversation_id", default=None)
thread_id_ctx: ContextVar[str | None] = ContextVar("obs_thread_id", default=None)


def generate_span_id() -> str:
    """Return a compact random hex span identifier."""
    return uuid.uuid4().hex[:16]


def generate_trace_id() -> str:
    """Return a standard UUID4 string trace identifier when no upstream ID exists."""
    return str(uuid.uuid4())


@dataclass(frozen=True, slots=True)
class TraceSnapshot:
    """Immutable view of current trace correlation identifiers."""

    trace_id: str | None
    span_id: str | None
    parent_span_id: str | None
    agent_run_id: str | None
    user_id: str | None
    conversation_id: str | None
    thread_id: str | None


def get_current_trace_snapshot() -> TraceSnapshot:
    """Capture the active ContextVar correlation identifiers."""
    return TraceSnapshot(
        trace_id=trace_id_ctx.get(),
        span_id=span_id_ctx.get(),
        parent_span_id=parent_span_id_ctx.get(),
        agent_run_id=agent_run_id_ctx.get(),
        user_id=user_id_ctx.get(),
        conversation_id=conversation_id_ctx.get(),
        thread_id=thread_id_ctx.get(),
    )


@dataclass(slots=True)
class _BoundTokens:
    trace_id: Token[str | None]
    span_id: Token[str | None]
    parent_span_id: Token[str | None]
    agent_run_id: Token[str | None]
    user_id: Token[str | None]
    conversation_id: Token[str | None]
    thread_id: Token[str | None]


def _reset_tokens(tokens: _BoundTokens) -> None:
    thread_id_ctx.reset(tokens.thread_id)
    conversation_id_ctx.reset(tokens.conversation_id)
    user_id_ctx.reset(tokens.user_id)
    agent_run_id_ctx.reset(tokens.agent_run_id)
    parent_span_id_ctx.reset(tokens.parent_span_id)
    span_id_ctx.reset(tokens.span_id)
    trace_id_ctx.reset(tokens.trace_id)


@contextmanager
def bind_span_context(
    *,
    trace_id: str | None = None,
    span_id: str | None = None,
    agent_run_id: str | None = None,
    user_id: str | None = None,
    conversation_id: str | None = None,
    thread_id: str | None = None,
) -> Iterator[TraceSnapshot]:
    """Bind a child span in ContextVars while preserving parent correlation cleanly."""
    existing_trace = trace_id_ctx.get()
    existing_span = span_id_ctx.get()

    resolved_trace = existing_trace or trace_id or agent_run_id or generate_trace_id()
    resolved_span = span_id or generate_span_id()
    resolved_parent = existing_span

    tokens = _BoundTokens(
        trace_id=trace_id_ctx.set(resolved_trace),
        span_id=span_id_ctx.set(resolved_span),
        parent_span_id=parent_span_id_ctx.set(resolved_parent),
        agent_run_id=agent_run_id_ctx.set(
            agent_run_id if agent_run_id is not None else agent_run_id_ctx.get()
        ),
        user_id=user_id_ctx.set(user_id if user_id is not None else user_id_ctx.get()),
        conversation_id=conversation_id_ctx.set(
            conversation_id if conversation_id is not None else conversation_id_ctx.get()
        ),
        thread_id=thread_id_ctx.set(thread_id if thread_id is not None else thread_id_ctx.get()),
    )
    try:
        yield get_current_trace_snapshot()
    finally:
        _reset_tokens(tokens)
