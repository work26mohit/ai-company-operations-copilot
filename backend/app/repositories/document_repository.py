"""Async repository for user-isolated Document and DocumentChunk operations."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.document import Document, DocumentProcessingStatus
from app.models.document_chunk import DocumentChunk


class DocumentRepository:
    """PostgreSQL data access for user-owned knowledge documents and chunks."""

    def __init__(self, db: AsyncSession) -> None:
        self._db = db

    async def get_by_id_for_owner(
        self,
        *,
        document_id: uuid.UUID,
        owner_user_id: uuid.UUID,
    ) -> Document | None:
        """Fetch a document only if owned by the specified user."""
        stmt = select(Document).where(
            Document.id == document_id,
            Document.owner_user_id == owner_user_id,
        )
        result = await self._db.execute(stmt)
        return result.scalar_one_or_none()

    async def get_by_checksum_for_owner(
        self,
        *,
        owner_user_id: uuid.UUID,
        sha256_checksum: str,
    ) -> Document | None:
        """Fetch an existing user document matching the same SHA-256 checksum."""
        stmt = select(Document).where(
            Document.owner_user_id == owner_user_id,
            Document.sha256_checksum == sha256_checksum,
        )
        result = await self._db.execute(stmt)
        return result.scalar_one_or_none()

    async def list_for_owner(
        self,
        *,
        owner_user_id: uuid.UUID,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[Document], int]:
        """Return paginated documents belonging strictly to owner_user_id."""
        total_stmt = (
            select(func.count())
            .select_from(Document)
            .where(Document.owner_user_id == owner_user_id)
        )
        total = int((await self._db.execute(total_stmt)).scalar_one())

        items_stmt = (
            select(Document)
            .where(Document.owner_user_id == owner_user_id)
            .order_by(Document.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
        items = list((await self._db.execute(items_stmt)).scalars().all())
        return items, total

    async def create(self, document: Document) -> Document:
        """Persist a new Document record."""
        self._db.add(document)
        await self._db.flush()
        await self._db.refresh(document)
        return document

    async def set_status(
        self,
        document: Document,
        *,
        status: DocumentProcessingStatus,
        error_message: str | None = None,
        chunk_count: int | None = None,
        embedding_provider: str | None = None,
        embedding_model: str | None = None,
        embedding_dimension: int | None = None,
    ) -> None:
        """Update document processing lifecycle metadata safely."""
        document.processing_status = status
        document.processing_error = error_message
        if chunk_count is not None:
            document.chunk_count = chunk_count
        if embedding_provider is not None:
            document.embedding_provider = embedding_provider
        if embedding_model is not None:
            document.embedding_model = embedding_model
        if embedding_dimension is not None:
            document.embedding_dimension = embedding_dimension
        if status == DocumentProcessingStatus.COMPLETED:
            document.processed_at = datetime.now(UTC)
        await self._db.flush()

    async def get_chunks_for_document(
        self,
        *,
        document_id: uuid.UUID,
        owner_user_id: uuid.UUID,
    ) -> list[DocumentChunk]:
        """Return all chunks for a document owned by owner_user_id."""
        stmt = (
            select(DocumentChunk)
            .where(
                DocumentChunk.document_id == document_id,
                DocumentChunk.owner_user_id == owner_user_id,
            )
            .order_by(DocumentChunk.chunk_index.asc())
        )
        return list((await self._db.execute(stmt)).scalars().all())

    async def get_chunks_by_ids_for_owner(
        self,
        *,
        owner_user_id: uuid.UUID,
        chunk_ids: Sequence[uuid.UUID],
        document_ids: Sequence[uuid.UUID] | None = None,
    ) -> list[tuple[DocumentChunk, str]]:
        """Hydrate chunks and document filenames filtered strictly by owner_user_id."""
        if not chunk_ids:
            return []
        stmt = (
            select(DocumentChunk, Document.sanitized_filename)
            .join(Document, DocumentChunk.document_id == Document.id)
            .where(
                DocumentChunk.owner_user_id == owner_user_id,
                Document.owner_user_id == owner_user_id,
                Document.processing_status == DocumentProcessingStatus.COMPLETED,
                DocumentChunk.id.in_(list(chunk_ids)),
            )
        )
        if document_ids:
            stmt = stmt.where(DocumentChunk.document_id.in_(list(document_ids)))
        rows = (await self._db.execute(stmt)).all()
        return [(row[0], str(row[1])) for row in rows]

    async def get_chunks_by_faiss_ids_for_owner(
        self,
        *,
        owner_user_id: uuid.UUID,
        faiss_ids: Sequence[int],
        document_ids: Sequence[uuid.UUID] | None = None,
    ) -> list[tuple[DocumentChunk, str]]:
        """Hydrate chunks by FAISS int64 IDs filtered strictly by owner_user_id."""
        if not faiss_ids:
            return []
        stmt = (
            select(DocumentChunk, Document.sanitized_filename)
            .join(Document, DocumentChunk.document_id == Document.id)
            .where(
                DocumentChunk.owner_user_id == owner_user_id,
                Document.owner_user_id == owner_user_id,
                Document.processing_status == DocumentProcessingStatus.COMPLETED,
                DocumentChunk.faiss_vector_id.in_(list(faiss_ids)),
            )
        )
        if document_ids:
            stmt = stmt.where(DocumentChunk.document_id.in_(list(document_ids)))
        rows = (await self._db.execute(stmt)).all()
        return [(row[0], str(row[1])) for row in rows]

    async def list_all_chunks_for_owner(
        self,
        *,
        owner_user_id: uuid.UUID,
    ) -> list[DocumentChunk]:
        """Return all completed chunks belonging to owner_user_id (for index rebuilds)."""
        stmt = (
            select(DocumentChunk)
            .join(Document, DocumentChunk.document_id == Document.id)
            .where(
                DocumentChunk.owner_user_id == owner_user_id,
                Document.owner_user_id == owner_user_id,
                Document.processing_status == DocumentProcessingStatus.COMPLETED,
            )
            .order_by(DocumentChunk.created_at.asc(), DocumentChunk.chunk_index.asc())
        )
        return list((await self._db.execute(stmt)).scalars().all())

    async def replace_chunks_for_document(
        self,
        *,
        document_id: uuid.UUID,
        owner_user_id: uuid.UUID,
        chunks_payload: list[dict[str, Any]],
    ) -> list[DocumentChunk]:
        """Atomically delete prior chunks for a document and insert fresh chunk rows."""
        await self._db.execute(
            delete(DocumentChunk).where(
                DocumentChunk.document_id == document_id,
                DocumentChunk.owner_user_id == owner_user_id,
            )
        )
        created: list[DocumentChunk] = []
        for item in chunks_payload:
            chunk = DocumentChunk(
                document_id=document_id,
                owner_user_id=owner_user_id,
                chunk_index=item["chunk_index"],
                chunk_text=item["chunk_text"],
                page_number=item.get("page_number"),
                section_title=item.get("section_title"),
                token_count=item["token_count"],
                metadata_json=item.get("metadata_json", {}),
            )
            self._db.add(chunk)
            created.append(chunk)
        await self._db.flush()
        for chunk in created:
            await self._db.refresh(chunk)
        return created

    async def get_knowledge_availability_for_owner(
        self,
        *,
        owner_user_id: uuid.UUID,
    ) -> tuple[int, int]:
        """Return (completed_doc_count, active_processing_doc_count) for owner_user_id."""
        completed_stmt = (
            select(func.count())
            .select_from(Document)
            .where(
                Document.owner_user_id == owner_user_id,
                Document.processing_status == DocumentProcessingStatus.COMPLETED,
            )
        )
        processing_stmt = (
            select(func.count())
            .select_from(Document)
            .where(
                Document.owner_user_id == owner_user_id,
                Document.processing_status.in_(
                    [
                        DocumentProcessingStatus.UPLOADED,
                        DocumentProcessingStatus.QUEUED,
                        DocumentProcessingStatus.PROCESSING,
                    ]
                ),
            )
        )
        completed_count = int((await self._db.execute(completed_stmt)).scalar_one())
        processing_count = int((await self._db.execute(processing_stmt)).scalar_one())
        return completed_count, processing_count

    async def verify_available_chunks_for_owner(
        self,
        *,
        owner_user_id: uuid.UUID,
        chunk_ids: Sequence[uuid.UUID],
    ) -> set[uuid.UUID]:
        """Re-verify cited chunk IDs still belong to completed owned documents."""
        if not chunk_ids:
            return set()
        stmt = (
            select(DocumentChunk.id)
            .join(Document, DocumentChunk.document_id == Document.id)
            .where(
                DocumentChunk.owner_user_id == owner_user_id,
                Document.owner_user_id == owner_user_id,
                Document.processing_status == DocumentProcessingStatus.COMPLETED,
                DocumentChunk.id.in_(list(chunk_ids)),
            )
        )
        rows = (await self._db.execute(stmt)).scalars().all()
        return set(rows)

    async def delete_document(self, document: Document) -> None:
        """Delete a document (cascades to DocumentChunk rows)."""
        await self._db.delete(document)
        await self._db.flush()
