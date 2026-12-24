"""Pydantic request and response schemas for Phase 6 persistent conversations."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.approval import PendingApprovalSummary


class ConversationCreateRequest(BaseModel):
    """Create a persistent owner-scoped conversation (thread_id is always server-generated)."""

    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(default=None, min_length=1, max_length=160)


class ConversationUpdateRequest(BaseModel):
    """Rename a user-owned conversation."""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(..., min_length=1, max_length=160)


class ConversationRead(BaseModel):
    """Safe conversation metadata returned to the owner (omits raw internal checkpoint state)."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    title: str
    status: Literal["active", "archived"]
    created_at: datetime
    updated_at: datetime
    last_message_at: datetime | None = None
    archived_at: datetime | None = None
    message_count: int = 0
    has_pending_approval: bool = False


class ConversationListResponse(BaseModel):
    """Paginated list of user-owned conversations."""

    items: list[ConversationRead]
    total: int
    limit: int
    offset: int


class ConversationMessageRead(BaseModel):
    """User-visible persisted message turn without internal chain-of-thought."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    conversation_id: uuid.UUID
    role: Literal["user", "assistant"]
    content: str
    sequence_number: int
    agent_run_id: uuid.UUID | None = None
    display_metadata: dict[str, Any] | None = None
    created_at: datetime


class ConversationDetailResponse(BaseModel):
    """Full conversation metadata, chronological messages, and active pending approval."""

    conversation: ConversationRead
    messages: list[ConversationMessageRead]
    pending_approval: PendingApprovalSummary | None = None
