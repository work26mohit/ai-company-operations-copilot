"""User-isolated knowledge document routes (upload, status, reprocess, reindex, delete)."""

import uuid

from fastapi import APIRouter, Depends, File, Query, UploadFile, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.db.session import get_db
from app.dependencies.auth import require_employee_or_admin
from app.dependencies.security import enforce_user_rate_limit
from app.models.user import User
from app.schemas.common import MessageResponse
from app.schemas.document import DocumentListResponse, DocumentRead, DocumentUploadResponse
from app.services.document_service import DocumentService

router = APIRouter(prefix="/documents", tags=["documents"])


@router.post(
    "/upload",
    response_model=DocumentUploadResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Upload a PDF, DOCX, CSV, or TXT document for knowledge indexing",
)
async def upload_document(
    file: UploadFile = File(...),
    current_user: User = Depends(
        enforce_user_rate_limit("document_upload", lambda s: s.rate_limit_upload_per_window)
    ),
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> DocumentUploadResponse:
    """Validate and queue an uploaded document owned by the authenticated user."""
    service = DocumentService(db=db, settings=settings)
    return await service.upload_document(owner_user_id=current_user.id, upload_file=file)


@router.get(
    "",
    response_model=DocumentListResponse,
    summary="List documents owned by the authenticated user",
)
async def list_documents(
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    current_user: User = Depends(require_employee_or_admin),
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> DocumentListResponse:
    """Return paginated knowledge documents scoped strictly to current_user."""
    service = DocumentService(db=db, settings=settings)
    return await service.list_documents(owner_user_id=current_user.id, limit=limit, offset=offset)


@router.post(
    "/reindex",
    response_model=MessageResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Queue a full FAISS & BM25 index rebuild for the current user's documents",
)
async def reindex_library(
    current_user: User = Depends(require_employee_or_admin),
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> MessageResponse:
    """Safely rebuild per-user indexes when embedding configuration changes."""
    service = DocumentService(db=db, settings=settings)
    await service.trigger_user_reindex(owner_user_id=current_user.id)
    return MessageResponse(message="Library reindexing queued")


@router.get(
    "/{document_id}",
    response_model=DocumentRead,
    summary="Get metadata and processing status for an owned document",
)
async def get_document(
    document_id: uuid.UUID,
    current_user: User = Depends(require_employee_or_admin),
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> DocumentRead:
    """Return document metadata strictly if owned by current_user."""
    service = DocumentService(db=db, settings=settings)
    return await service.get_document(document_id=document_id, owner_user_id=current_user.id)


@router.post(
    "/{document_id}/reprocess",
    response_model=DocumentRead,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Re-queue an owned document for parsing and indexing",
)
async def reprocess_document(
    document_id: uuid.UUID,
    current_user: User = Depends(require_employee_or_admin),
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> DocumentRead:
    """Re-run ingestion pipeline for an owned document."""
    service = DocumentService(db=db, settings=settings)
    return await service.reprocess_document(
        document_id=document_id,
        owner_user_id=current_user.id,
    )


@router.delete(
    "/{document_id}",
    response_model=MessageResponse,
    summary="Delete an owned document, chunks, stored file, and index vectors",
)
async def delete_document(
    document_id: uuid.UUID,
    current_user: User = Depends(require_employee_or_admin),
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> MessageResponse:
    """Remove document and clean up PostgreSQL, FAISS, BM25, and local storage."""
    service = DocumentService(db=db, settings=settings)
    await service.delete_document(document_id=document_id, owner_user_id=current_user.id)
    return MessageResponse(message="Document deleted successfully")
