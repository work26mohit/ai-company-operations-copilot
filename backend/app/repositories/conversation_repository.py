"""Async repository for strictly owner-isolated Conversations and ConversationMessages."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.approval import ApprovalRequest, ApprovalStatus
from app.models.conversation import (
    Conversation,
    ConversationMessage,
    ConversationMessageRole,
    ConversationStatus,
)


class ConversationRepository:
    """PostgreSQL access layer enforcing owner_user_id isolation (no admin read bypass)."""

    def __init__(self, db: AsyncSession) -> None:
        self._db = db

    async def create(
        self,
        *,
        owner_user_id: uuid.UUID,
        thread_id: str,
        title: str,
    ) -> Conversation:
        """Create and persist a new active Conversation row."""
        conv = Conversation(
            owner_user_id=owner_user_id,
            thread_id=thread_id,
            title=title,
            status=ConversationStatus.ACTIVE.value,
        )
        self._db.add(conv)
        await self._db.flush()
        await self._db.refresh(conv)
        return conv

    async def get_by_id_for_owner(
        self,
        *,
        conversation_id: uuid.UUID,
        owner_user_id: uuid.UUID,
        for_update: bool = False,
    ) -> Conversation | None:
        """Fetch a single conversation strictly owned by owner_user_id."""
        stmt = select(Conversation).where(
            Conversation.id == conversation_id,
            Conversation.owner_user_id == owner_user_id,
        )
        if for_update:
            stmt = stmt.with_for_update()
        return (await self._db.execute(stmt)).scalar_one_or_none()

    async def list_for_owner(
        self,
        *,
        owner_user_id: uuid.UUID,
        include_archived: bool = False,
        limit: int = 30,
        offset: int = 0,
    ) -> tuple[list[tuple[Conversation, int, bool]], int]:
        """List owner-scoped conversations with message counts and active-approval indicator."""
        base_filter = [Conversation.owner_user_id == owner_user_id]
        if not include_archived:
            base_filter.append(Conversation.status == ConversationStatus.ACTIVE.value)

        total_stmt = select(func.count()).select_from(Conversation).where(*base_filter)
        total = int((await self._db.execute(total_stmt)).scalar_one())

        rows_stmt = (
            select(Conversation)
            .where(*base_filter)
            .order_by(
                func.coalesce(Conversation.last_message_at, Conversation.created_at).desc(),
                Conversation.created_at.desc(),
            )
            .limit(limit)
            .offset(offset)
        )
        conversations = list((await self._db.execute(rows_stmt)).scalars().all())
        if not conversations:
            return [], total

        conv_ids = [c.id for c in conversations]
        counts_stmt = (
            select(ConversationMessage.conversation_id, func.count())
            .where(
                ConversationMessage.conversation_id.in_(conv_ids),
                ConversationMessage.owner_user_id == owner_user_id,
            )
            .group_by(ConversationMessage.conversation_id)
        )
        counts_map: dict[uuid.UUID, int] = {
            cid: int(cnt) for cid, cnt in (await self._db.execute(counts_stmt)).all()
        }

        active_approvals_stmt = (
            select(ApprovalRequest.conversation_id)
            .where(
                ApprovalRequest.conversation_id.in_(conv_ids),
                ApprovalRequest.owner_user_id == owner_user_id,
                ApprovalRequest.status.in_(
                    [
                        ApprovalStatus.PENDING.value,
                        ApprovalStatus.APPROVED.value,
                        ApprovalStatus.EXECUTING.value,
                    ]
                ),
            )
            .distinct()
        )
        pending_conv_ids = {
            cid for (cid,) in (await self._db.execute(active_approvals_stmt)).all() if cid
        }

        enriched = [(c, counts_map.get(c.id, 0), c.id in pending_conv_ids) for c in conversations]
        return enriched, total

    async def count_messages_for_owner(
        self,
        *,
        conversation_id: uuid.UUID,
        owner_user_id: uuid.UUID,
    ) -> int:
        """Return total user-visible messages inside an owned conversation."""
        stmt = (
            select(func.count())
            .select_from(ConversationMessage)
            .where(
                ConversationMessage.conversation_id == conversation_id,
                ConversationMessage.owner_user_id == owner_user_id,
            )
        )
        return int((await self._db.execute(stmt)).scalar_one())

    async def list_messages_for_owner(
        self,
        *,
        conversation_id: uuid.UUID,
        owner_user_id: uuid.UUID,
        limit: int = 100,
        offset: int = 0,
    ) -> list[ConversationMessage]:
        """Return chronological user-visible messages strictly for owner_user_id."""
        stmt = (
            select(ConversationMessage)
            .where(
                ConversationMessage.conversation_id == conversation_id,
                ConversationMessage.owner_user_id == owner_user_id,
            )
            .order_by(ConversationMessage.sequence_number.asc())
            .limit(limit)
            .offset(offset)
            .execution_options(populate_existing=True)
        )
        return list((await self._db.execute(stmt)).scalars().all())

    async def has_approval_resolution_message(
        self,
        *,
        conversation_id: uuid.UUID,
        owner_user_id: uuid.UUID,
        approval_id: uuid.UUID,
        approval_status: str,
    ) -> bool:
        """Check under the caller's transaction/lock whether a resolution message already exists."""
        stmt = select(ConversationMessage.display_metadata).where(
            ConversationMessage.conversation_id == conversation_id,
            ConversationMessage.owner_user_id == owner_user_id,
            ConversationMessage.display_metadata.is_not(None),
        )
        rows = (await self._db.execute(stmt)).scalars().all()
        target_id = str(approval_id)
        return any(
            isinstance(meta, dict)
            and meta.get("approval_resolution_id") == target_id
            and meta.get("approval_status") == approval_status
            for meta in rows
        )

    async def append_message(
        self,
        *,
        conversation: Conversation,
        role: ConversationMessageRole,
        content: str,
        agent_run_id: uuid.UUID | None = None,
        display_metadata: dict[str, Any] | None = None,
    ) -> ConversationMessage:
        """Lock conversation header and append a sequenced user-visible message."""
        locked_conv = await self.get_by_id_for_owner(
            conversation_id=conversation.id,
            owner_user_id=conversation.owner_user_id,
            for_update=True,
        )
        target = locked_conv or conversation

        max_seq_stmt = select(
            func.coalesce(func.max(ConversationMessage.sequence_number), 0)
        ).where(ConversationMessage.conversation_id == target.id)
        next_seq = int((await self._db.execute(max_seq_stmt)).scalar_one()) + 1

        now = datetime.now(UTC)
        msg = ConversationMessage(
            conversation_id=target.id,
            owner_user_id=target.owner_user_id,
            agent_run_id=agent_run_id,
            role=role.value,
            content=content,
            sequence_number=next_seq,
            display_metadata=display_metadata,
        )
        self._db.add(msg)
        target.last_message_at = now
        await self._db.flush()
        await self._db.refresh(msg)
        return msg

    async def get_active_approval_for_conversation(
        self,
        *,
        conversation_id: uuid.UUID,
        owner_user_id: uuid.UUID,
    ) -> ApprovalRequest | None:
        """Return pending/approved/executing approval belonging to an owned conversation."""
        stmt = (
            select(ApprovalRequest)
            .where(
                ApprovalRequest.conversation_id == conversation_id,
                ApprovalRequest.owner_user_id == owner_user_id,
                ApprovalRequest.status.in_(
                    [
                        ApprovalStatus.PENDING.value,
                        ApprovalStatus.APPROVED.value,
                        ApprovalStatus.EXECUTING.value,
                    ]
                ),
            )
            .order_by(ApprovalRequest.created_at.desc())
            .limit(1)
        )
        return (await self._db.execute(stmt)).scalar_one_or_none()

    async def update_title(self, *, conversation: Conversation, title: str) -> Conversation:
        """Update conversation title."""
        conversation.title = title
        await self._db.flush()
        await self._db.refresh(conversation)
        return conversation

    async def archive(self, *, conversation: Conversation) -> Conversation:
        """Mark conversation archived."""
        conversation.status = ConversationStatus.ARCHIVED.value
        conversation.archived_at = datetime.now(UTC)
        await self._db.flush()
        await self._db.refresh(conversation)
        return conversation
