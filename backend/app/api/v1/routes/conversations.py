"""Authenticated API routes for Phase 6 persistent owner-isolated conversations."""

import uuid

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_db
from app.dependencies.auth import require_employee_or_admin, verify_csrf_if_cookie_present
from app.models.user import User
from app.schemas.conversation import (
    ConversationCreateRequest,
    ConversationDetailResponse,
    ConversationListResponse,
    ConversationRead,
    ConversationUpdateRequest,
)
from app.services.conversation_service import ConversationService

router = APIRouter(prefix="/conversations", tags=["conversations"])


@router.get(
    "",
    response_model=ConversationListResponse,
    summary="List conversations owned by the authenticated user",
)
async def list_conversations(
    include_archived: bool = Query(default=False),
    limit: int = Query(default=30, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    current_user: User = Depends(require_employee_or_admin),
    db: AsyncSession = Depends(get_db),
) -> ConversationListResponse:
    """List persistent conversations strictly isolated to current_user."""
    service = ConversationService(db=db)
    return await service.list_conversations(
        owner_user_id=current_user.id,
        include_archived=include_archived,
        limit=limit,
        offset=offset,
    )


@router.post(
    "",
    response_model=ConversationRead,
    status_code=status.HTTP_201_CREATED,
    summary="Create a new persistent conversation thread",
    dependencies=[Depends(verify_csrf_if_cookie_present)],
)
async def create_conversation(
    payload: ConversationCreateRequest | None = None,
    current_user: User = Depends(require_employee_or_admin),
    db: AsyncSession = Depends(get_db),
) -> ConversationRead:
    """Create a conversation with a server-generated thread identifier."""
    service = ConversationService(db=db)
    return await service.create_conversation(owner_user_id=current_user.id, payload=payload)


@router.get(
    "/{conversation_id}",
    response_model=ConversationDetailResponse,
    summary="Fetch conversation messages and active pending approval state",
)
async def get_conversation(
    conversation_id: uuid.UUID,
    limit: int = Query(default=100, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    current_user: User = Depends(require_employee_or_admin),
    db: AsyncSession = Depends(get_db),
) -> ConversationDetailResponse:
    """Return conversation history strictly for the owning user."""
    service = ConversationService(db=db)
    return await service.get_conversation_detail(
        owner_user_id=current_user.id,
        conversation_id=conversation_id,
        limit=limit,
        offset=offset,
    )


@router.patch(
    "/{conversation_id}",
    response_model=ConversationRead,
    summary="Rename a conversation owned by the authenticated user",
    dependencies=[Depends(verify_csrf_if_cookie_present)],
)
async def rename_conversation(
    conversation_id: uuid.UUID,
    payload: ConversationUpdateRequest,
    current_user: User = Depends(require_employee_or_admin),
    db: AsyncSession = Depends(get_db),
) -> ConversationRead:
    """Update a user-owned conversation title."""
    service = ConversationService(db=db)
    return await service.rename_conversation(
        owner_user_id=current_user.id,
        conversation_id=conversation_id,
        payload=payload,
    )


@router.post(
    "/{conversation_id}/archive",
    response_model=ConversationRead,
    summary="Archive a conversation owned by the authenticated user",
    dependencies=[Depends(verify_csrf_if_cookie_present)],
)
async def archive_conversation(
    conversation_id: uuid.UUID,
    current_user: User = Depends(require_employee_or_admin),
    db: AsyncSession = Depends(get_db),
) -> ConversationRead:
    """Archive a conversation unless an active approval is pending."""
    service = ConversationService(db=db)
    return await service.archive_conversation(
        owner_user_id=current_user.id,
        conversation_id=conversation_id,
    )
