"""Service layer enforcing strict per-user conversation isolation and lifecycle rules."""

from __future__ import annotations

import uuid
from typing import Literal, cast

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ConflictError, NotFoundError, ValidationAppError
from app.models.conversation import Conversation, ConversationStatus
from app.repositories.conversation_repository import ConversationRepository
from app.schemas.approval import PendingApprovalSummary
from app.schemas.conversation import (
    ConversationCreateRequest,
    ConversationDetailResponse,
    ConversationListResponse,
    ConversationMessageRead,
    ConversationRead,
    ConversationUpdateRequest,
)


def derive_conversation_title(message: str) -> str:
    """Create a concise human-readable title from the first user message."""
    normalized = " ".join(message.strip().split())
    if not normalized:
        return "New Conversation"
    if len(normalized) <= 64:
        return normalized
    return normalized[:61].rstrip() + "..."


class ConversationService:
    """Owner-isolated conversation CRUD service (admin cannot inspect another user's chats)."""

    def __init__(self, *, db: AsyncSession) -> None:
        self._db = db
        self._repo = ConversationRepository(db)

    @staticmethod
    def _to_read(
        conv: Conversation,
        *,
        message_count: int = 0,
        has_pending_approval: bool = False,
    ) -> ConversationRead:
        return ConversationRead(
            id=conv.id,
            title=conv.title,
            status=cast(Literal["active", "archived"], conv.status),
            created_at=conv.created_at,
            updated_at=conv.updated_at,
            last_message_at=conv.last_message_at,
            archived_at=conv.archived_at,
            message_count=message_count,
            has_pending_approval=has_pending_approval,
        )

    async def create_conversation(
        self,
        *,
        owner_user_id: uuid.UUID,
        payload: ConversationCreateRequest | None = None,
    ) -> ConversationRead:
        """Create a new server-assigned thread_id conversation owned by the caller."""
        raw_title = payload.title.strip() if payload and payload.title else ""
        title = raw_title or "New Conversation"
        if len(title) > 160:
            raise ValidationAppError("Conversation title cannot exceed 160 characters")

        thread_id = f"conv-{uuid.uuid4()}"
        conv = await self._repo.create(
            owner_user_id=owner_user_id,
            thread_id=thread_id,
            title=title,
        )
        await self._db.commit()
        return self._to_read(conv, message_count=0, has_pending_approval=False)

    async def list_conversations(
        self,
        *,
        owner_user_id: uuid.UUID,
        include_archived: bool = False,
        limit: int = 30,
        offset: int = 0,
    ) -> ConversationListResponse:
        """List conversations strictly owned by owner_user_id."""
        enriched, total = await self._repo.list_for_owner(
            owner_user_id=owner_user_id,
            include_archived=include_archived,
            limit=limit,
            offset=offset,
        )
        items = [
            self._to_read(
                conv,
                message_count=msg_count,
                has_pending_approval=has_pending,
            )
            for conv, msg_count, has_pending in enriched
        ]
        return ConversationListResponse(
            items=items,
            total=total,
            limit=limit,
            offset=offset,
        )

    async def get_conversation_detail(
        self,
        *,
        owner_user_id: uuid.UUID,
        conversation_id: uuid.UUID,
        limit: int = 100,
        offset: int = 0,
    ) -> ConversationDetailResponse:
        """Return an owned conversation, its visible messages, and active pending approval."""
        conv = await self._repo.get_by_id_for_owner(
            conversation_id=conversation_id,
            owner_user_id=owner_user_id,
        )
        if conv is None:
            raise NotFoundError("Conversation not found")

        total_count = await self._repo.count_messages_for_owner(
            conversation_id=conv.id,
            owner_user_id=owner_user_id,
        )
        msgs = await self._repo.list_messages_for_owner(
            conversation_id=conv.id,
            owner_user_id=owner_user_id,
            limit=limit,
            offset=offset,
        )
        active_approval = await self._repo.get_active_approval_for_conversation(
            conversation_id=conv.id,
            owner_user_id=owner_user_id,
        )
        return ConversationDetailResponse(
            conversation=self._to_read(
                conv,
                message_count=total_count,
                has_pending_approval=active_approval is not None,
            ),
            messages=[ConversationMessageRead.model_validate(m) for m in msgs],
            pending_approval=(
                PendingApprovalSummary.model_validate(active_approval)
                if active_approval is not None
                else None
            ),
        )

    async def rename_conversation(
        self,
        *,
        owner_user_id: uuid.UUID,
        conversation_id: uuid.UUID,
        payload: ConversationUpdateRequest,
    ) -> ConversationRead:
        """Rename a user-owned conversation."""
        cleaned = payload.title.strip()
        if not cleaned:
            raise ValidationAppError("Conversation title cannot be empty")
        conv = await self._repo.get_by_id_for_owner(
            conversation_id=conversation_id,
            owner_user_id=owner_user_id,
        )
        if conv is None:
            raise NotFoundError("Conversation not found")

        updated = await self._repo.update_title(conversation=conv, title=cleaned)
        msg_count = await self._repo.count_messages_for_owner(
            conversation_id=conv.id,
            owner_user_id=owner_user_id,
        )
        active_approval = await self._repo.get_active_approval_for_conversation(
            conversation_id=conv.id,
            owner_user_id=owner_user_id,
        )
        await self._db.commit()
        return self._to_read(
            updated,
            message_count=msg_count,
            has_pending_approval=active_approval is not None,
        )

    async def archive_conversation(
        self,
        *,
        owner_user_id: uuid.UUID,
        conversation_id: uuid.UUID,
    ) -> ConversationRead:
        """Archive an owned conversation unless an approval workflow is still active."""
        conv = await self._repo.get_by_id_for_owner(
            conversation_id=conversation_id,
            owner_user_id=owner_user_id,
        )
        if conv is None:
            raise NotFoundError("Conversation not found")

        if conv.status == ConversationStatus.ARCHIVED.value:
            msg_count = await self._repo.count_messages_for_owner(
                conversation_id=conv.id,
                owner_user_id=owner_user_id,
            )
            return self._to_read(conv, message_count=msg_count, has_pending_approval=False)

        active_approval = await self._repo.get_active_approval_for_conversation(
            conversation_id=conv.id,
            owner_user_id=owner_user_id,
        )
        if active_approval is not None:
            raise ConflictError(
                "Cannot archive a conversation with an active approval request. "
                "Cancel or resolve the pending approval first."
            )

        archived = await self._repo.archive(conversation=conv)
        msg_count = await self._repo.count_messages_for_owner(
            conversation_id=conv.id,
            owner_user_id=owner_user_id,
        )
        await self._db.commit()
        return self._to_read(archived, message_count=msg_count, has_pending_approval=False)
