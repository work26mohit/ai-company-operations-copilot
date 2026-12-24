"""Async FastAPI service for user-isolated document upload, listing, reprocessing, and deletion."""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from functools import lru_cache

from fastapi import UploadFile
from sqlalchemy import create_engine, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.core.exceptions import ConflictError, ExternalServiceError, NotFoundError
from app.models.document import Document, DocumentProcessingStatus
from app.models.document_chunk import DocumentChunk
from app.repositories.document_repository import DocumentRepository
from app.retrieval.bm25_store import Bm25IndexStore
from app.retrieval.faiss_store import FaissIndexStore
from app.retrieval.locking import user_write_lock
from app.schemas.document import DocumentListResponse, DocumentRead, DocumentUploadResponse
from app.services.file_validation_service import FileValidationService
from app.services.storage_service import LocalStorageService, StorageBackend
from app.workers.celery_app import celery_app

logger = logging.getLogger(__name__)


@lru_cache(maxsize=4)
def _get_sync_reader_factory(sync_db_url: str) -> sessionmaker[Session]:
    engine = create_engine(sync_db_url, pool_pre_ping=True, pool_size=2)
    return sessionmaker(bind=engine, class_=Session, expire_on_commit=False)


def default_enqueue_ingestion(document_id: uuid.UUID, force_reprocess: bool = False) -> None:
    """Enqueue durable document ingestion on Celery worker."""
    celery_app.send_task(
        "app.workers.ingestion_tasks.ingest_document_task",
        args=[str(document_id), force_reprocess],
    )


def default_enqueue_reindex(owner_user_id: uuid.UUID) -> None:
    """Enqueue user-wide index rebuild on Celery worker."""
    celery_app.send_task(
        "app.workers.ingestion_tasks.reindex_user_documents_task",
        args=[str(owner_user_id)],
    )


class DocumentService:
    """Manages knowledge document lifecycle strictly isolated per authenticated user."""

    def __init__(
        self,
        *,
        db: AsyncSession,
        settings: Settings,
        storage: StorageBackend | None = None,
        faiss_store: FaissIndexStore | None = None,
        bm25_store: Bm25IndexStore | None = None,
        enqueue_ingestion: Callable[[uuid.UUID, bool], None] | None = None,
        enqueue_reindex: Callable[[uuid.UUID], None] | None = None,
    ) -> None:
        self._db = db
        self._settings = settings
        self._repo = DocumentRepository(db)
        self._validator = FileValidationService(max_upload_size_mb=settings.max_upload_size_mb)
        self._storage = storage or LocalStorageService(settings.data_dir)
        self._faiss = faiss_store or FaissIndexStore(
            base_dir=settings.data_dir,
            redis_url=settings.redis_url,
            redis_key_prefix=settings.redis_key_prefix,
        )
        self._bm25 = bm25_store or Bm25IndexStore(
            base_dir=settings.data_dir,
            redis_url=settings.redis_url,
            redis_key_prefix=settings.redis_key_prefix,
        )
        self._enqueue_ingestion = enqueue_ingestion or default_enqueue_ingestion
        self._enqueue_reindex = enqueue_reindex or default_enqueue_reindex

    async def upload_document(
        self,
        *,
        owner_user_id: uuid.UUID,
        upload_file: UploadFile,
    ) -> DocumentUploadResponse:
        """Validate, store, register, and enqueue a document for ingestion."""
        validated = await self._validator.validate_upload(upload_file)

        existing = await self._repo.get_by_checksum_for_owner(
            owner_user_id=owner_user_id,
            sha256_checksum=validated.sha256_checksum,
        )
        if existing is not None:
            raise ConflictError(
                "A document with identical content already exists in your knowledge base"
            )

        document_id = uuid.uuid4()
        storage_key = f"users/{owner_user_id}/{document_id}.{validated.file_type}"
        await asyncio.to_thread(self._storage.save_bytes, storage_key, validated.content)

        document = Document(
            id=document_id,
            owner_user_id=owner_user_id,
            original_filename=validated.original_filename,
            sanitized_filename=validated.sanitized_filename,
            file_type=validated.file_type,
            mime_type=validated.mime_type,
            file_size=validated.file_size,
            sha256_checksum=validated.sha256_checksum,
            storage_key=storage_key,
            processing_status=DocumentProcessingStatus.QUEUED,
        )

        try:
            await self._repo.create(document)
            await self._db.commit()
        except IntegrityError as exc:
            await self._db.rollback()
            await asyncio.to_thread(self._storage.delete, storage_key)
            raise ConflictError(
                "A document with identical content already exists in your knowledge base"
            ) from exc
        except Exception:
            await self._db.rollback()
            await asyncio.to_thread(self._storage.delete, storage_key)
            raise

        try:
            await asyncio.to_thread(self._enqueue_ingestion, document.id, False)
        except Exception as exc:
            logger.exception(
                "Failed to enqueue document ingestion task",
                extra={"document_id": str(document.id)},
            )
            await self._repo.set_status(
                document,
                status=DocumentProcessingStatus.FAILED,
                error_message="Background ingestion queue is currently unavailable",
            )
            await self._db.commit()
            raise ExternalServiceError("Unable to queue document for processing") from exc

        logger.info(
            "Accepted document upload for ingestion",
            extra={
                "document_id": str(document.id),
                "owner_user_id": str(owner_user_id),
                "file_type": document.file_type,
                "file_size": document.file_size,
            },
        )
        return DocumentUploadResponse(
            document=DocumentRead.model_validate(document),
            message="Document uploaded and queued for processing",
        )

    async def list_documents(
        self,
        *,
        owner_user_id: uuid.UUID,
        limit: int = 50,
        offset: int = 0,
    ) -> DocumentListResponse:
        """List documents owned strictly by owner_user_id."""
        items, total = await self._repo.list_for_owner(
            owner_user_id=owner_user_id,
            limit=limit,
            offset=offset,
        )
        return DocumentListResponse(
            items=[DocumentRead.model_validate(doc) for doc in items],
            total=total,
        )

    async def get_document(
        self,
        *,
        document_id: uuid.UUID,
        owner_user_id: uuid.UUID,
    ) -> DocumentRead:
        """Return document metadata only if owned by owner_user_id."""
        doc = await self._repo.get_by_id_for_owner(
            document_id=document_id,
            owner_user_id=owner_user_id,
        )
        if doc is None:
            raise NotFoundError("Document not found")
        return DocumentRead.model_validate(doc)

    async def reprocess_document(
        self,
        *,
        document_id: uuid.UUID,
        owner_user_id: uuid.UUID,
    ) -> DocumentRead:
        """Queue reprocessing for an existing owned document."""
        doc = await self._repo.get_by_id_for_owner(
            document_id=document_id,
            owner_user_id=owner_user_id,
        )
        if doc is None:
            raise NotFoundError("Document not found")
        if doc.processing_status in (
            DocumentProcessingStatus.QUEUED,
            DocumentProcessingStatus.PROCESSING,
        ):
            updated_at = doc.updated_at
            if updated_at.tzinfo is None:
                updated_at = updated_at.replace(tzinfo=UTC)
            stale_cutoff = datetime.now(UTC) - timedelta(
                minutes=self._settings.stale_processing_timeout_minutes
            )
            if updated_at >= stale_cutoff:
                if doc.processing_status == DocumentProcessingStatus.QUEUED:
                    raise ConflictError("Document is already queued for processing")
                raise ConflictError("Document is currently processing")

        await self._repo.set_status(
            doc,
            status=DocumentProcessingStatus.QUEUED,
            error_message=None,
        )
        await self._db.commit()
        await self._db.refresh(doc)

        try:
            await asyncio.to_thread(self._enqueue_ingestion, doc.id, True)
        except Exception as exc:
            await self._repo.set_status(
                doc,
                status=DocumentProcessingStatus.FAILED,
                error_message="Background ingestion queue is currently unavailable",
            )
            await self._db.commit()
            raise ExternalServiceError("Unable to queue document for reprocessing") from exc

        logger.info(
            "Queued document for reprocessing",
            extra={
                "document_id": str(doc.id),
                "owner_user_id": str(owner_user_id),
            },
        )
        return DocumentRead.model_validate(doc)

    async def trigger_user_reindex(self, *, owner_user_id: uuid.UUID) -> None:
        """Queue full index rebuild for the authenticated user's completed documents."""
        await asyncio.to_thread(self._enqueue_reindex, owner_user_id)

    async def delete_document(
        self,
        *,
        document_id: uuid.UUID,
        owner_user_id: uuid.UUID,
    ) -> None:
        """Delete document metadata, chunks, FAISS vectors, BM25 entries, and raw file."""
        doc = await self._repo.get_by_id_for_owner(
            document_id=document_id,
            owner_user_id=owner_user_id,
        )
        if doc is None:
            raise NotFoundError("Document not found")

        storage_key = doc.storage_key

        def _delete_user_indexes(removed_faiss_ids: list[int]) -> None:
            with user_write_lock(
                namespace="user_index",
                owner_user_id=owner_user_id,
                redis_url=self._settings.redis_url,
                key_prefix=self._settings.redis_key_prefix,
            ):
                if removed_faiss_ids:
                    self._faiss.remove_vectors(
                        owner_user_id=owner_user_id,
                        faiss_ids=removed_faiss_ids,
                    )
                sync_factory = _get_sync_reader_factory(self._settings.sync_database_url)
                with sync_factory() as sync_db:
                    rows = sync_db.execute(
                        select(DocumentChunk.id, DocumentChunk.chunk_text)
                        .join(Document, DocumentChunk.document_id == Document.id)
                        .where(
                            DocumentChunk.owner_user_id == owner_user_id,
                            Document.owner_user_id == owner_user_id,
                            Document.processing_status == DocumentProcessingStatus.COMPLETED,
                        )
                        .order_by(DocumentChunk.created_at.asc(), DocumentChunk.chunk_index.asc())
                    ).all()
                self._bm25.rebuild_for_user(
                    owner_user_id=owner_user_id,
                    chunk_records=[(row[0], str(row[1])) for row in rows],
                )

        chunks = await self._repo.get_chunks_for_document(
            document_id=document_id,
            owner_user_id=owner_user_id,
        )
        faiss_ids = [chunk.faiss_vector_id for chunk in chunks]

        await self._repo.delete_document(doc)
        await self._db.commit()

        await asyncio.to_thread(_delete_user_indexes, faiss_ids)
        await asyncio.to_thread(self._storage.delete, storage_key)
        logger.info(
            "Deleted document and cleaned indexes",
            extra={"document_id": str(document_id), "owner_user_id": str(owner_user_id)},
        )
