"""Synchronous, transaction-safe document ingestion & reindexing pipeline for worker and tests."""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, or_, select, update
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.core.exceptions import ConflictError, ExternalServiceError, ValidationAppError
from app.models.document import Document, DocumentProcessingStatus
from app.models.document_chunk import DocumentChunk
from app.models.user import User
from app.retrieval.bm25_store import Bm25IndexStore
from app.retrieval.embeddings import EmbeddingProvider, get_embedding_provider
from app.retrieval.faiss_store import FaissIndexStore, IndexCompatibilityError
from app.retrieval.locking import user_write_lock
from app.services.chunking_service import ChunkingService
from app.services.document_parser import DocumentParser
from app.services.storage_service import LocalStorageService, StorageBackend

logger = logging.getLogger(__name__)


def sanitize_processing_error(exc: Exception) -> str:
    """Map exceptions to safe user-visible messages without leaking paths or secrets."""
    if isinstance(exc, (ValidationAppError, IndexCompatibilityError, ExternalServiceError)):
        return exc.message
    return f"Document processing failed ({type(exc).__name__})"


class IngestionPipelineService:
    """Executes document parsing, chunking, embedding, and atomic index updates."""

    def __init__(
        self,
        *,
        session_factory: sessionmaker[Session],
        settings: Settings,
        storage: StorageBackend | None = None,
        parser: DocumentParser | None = None,
        chunker: ChunkingService | None = None,
        embedding_provider: EmbeddingProvider | None = None,
        faiss_store: FaissIndexStore | None = None,
        bm25_store: Bm25IndexStore | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._settings = settings
        self._storage = storage or LocalStorageService(settings.data_dir)
        self._parser = parser or DocumentParser()
        self._chunker = chunker or ChunkingService(
            chunk_size_chars=settings.chunk_size_chars,
            chunk_overlap_chars=settings.chunk_overlap_chars,
        )
        self._embedding_provider = embedding_provider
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

    def _get_embedder(self) -> EmbeddingProvider:
        if self._embedding_provider is None:
            self._embedding_provider = get_embedding_provider(self._settings)
        return self._embedding_provider

    def _claim_document(
        self,
        *,
        document_id: uuid.UUID,
        force_reprocess: bool,
    ) -> tuple[uuid.UUID, str, str] | DocumentProcessingStatus | None:
        """Atomically claim a document for processing across concurrent workers."""
        now = datetime.now(UTC)
        stale_cutoff = now - timedelta(minutes=self._settings.stale_processing_timeout_minutes)

        allowed_statuses: tuple[DocumentProcessingStatus, ...]
        if force_reprocess:
            allowed_statuses = (
                DocumentProcessingStatus.UPLOADED,
                DocumentProcessingStatus.QUEUED,
                DocumentProcessingStatus.COMPLETED,
                DocumentProcessingStatus.FAILED,
            )
        else:
            allowed_statuses = (
                DocumentProcessingStatus.UPLOADED,
                DocumentProcessingStatus.QUEUED,
            )

        with self._session_factory() as db:
            stmt = (
                update(Document)
                .where(
                    Document.id == document_id,
                    or_(
                        Document.processing_status.in_(allowed_statuses),
                        (
                            (Document.processing_status == DocumentProcessingStatus.PROCESSING)
                            & (Document.updated_at < stale_cutoff)
                        ),
                    ),
                )
                .values(
                    processing_status=DocumentProcessingStatus.PROCESSING,
                    processing_error=None,
                    updated_at=now,
                )
                .returning(Document.owner_user_id, Document.storage_key, Document.file_type)
            )
            claimed = db.execute(stmt).first()
            if claimed is not None:
                owner_id = uuid.UUID(str(claimed[0]))
                owner = db.get(User, owner_id)
                if owner is None or not owner.is_active:
                    db.execute(
                        update(Document)
                        .where(Document.id == document_id)
                        .values(
                            processing_status=DocumentProcessingStatus.FAILED,
                            processing_error="Owner account is inactive.",
                            updated_at=now,
                        )
                    )
                    db.commit()
                    return DocumentProcessingStatus.FAILED
                db.commit()
                return owner_id, str(claimed[1]), str(claimed[2])

            existing = db.get(Document, document_id)
            if existing is None:
                return None
            return existing.processing_status

    def process_document(
        self,
        *,
        document_id: uuid.UUID,
        force_reprocess: bool = False,
    ) -> DocumentProcessingStatus | None:
        """Process a single document without holding DB transactions during embedding API calls."""
        # Phase A: Atomic claim preventing concurrent workers from double-processing.
        claim_result = self._claim_document(
            document_id=document_id,
            force_reprocess=force_reprocess,
        )
        if claim_result is None:
            logger.info(
                "Document deleted before processing started",
                extra={"document_id": str(document_id)},
            )
            return None
        if isinstance(claim_result, DocumentProcessingStatus):
            logger.info(
                "Skipping document claim; already handled or actively processing",
                extra={"document_id": str(document_id), "status": claim_result.value},
            )
            return claim_result

        owner_user_id, storage_key, file_type = claim_result

        # Phase B: File I/O, parsing, chunking, and external embedding API calls (NO DB lock held).
        try:
            raw_bytes = self._storage.read_bytes(storage_key)
            segments = self._parser.parse(file_type=file_type, content=raw_bytes)
            chunk_candidates = self._chunker.chunk_segments(segments)

            embedder = self._get_embedder()
            texts = [c.chunk_text for c in chunk_candidates]
            try:
                vectors = embedder.embed_documents(texts, document_id=document_id)
            except TypeError:
                # Support test doubles implementing the 1-arg signature embed_documents(texts).
                vectors = embedder.embed_documents(texts)
        except ExternalServiceError:
            raise
        except Exception as exc:
            self.mark_failed(document_id=document_id, error_message=sanitize_processing_error(exc))
            return DocumentProcessingStatus.FAILED

        # Phase C: Serialize per-user DB + FAISS + BM25 updates under a unified user lock.
        with user_write_lock(
            namespace="user_index",
            owner_user_id=owner_user_id,
            redis_url=self._settings.redis_url,
            key_prefix=self._settings.redis_key_prefix,
        ):
            with self._session_factory() as db:
                doc = db.get(Document, document_id)
                if doc is None:
                    logger.info(
                        "Document deleted while embeddings were generating; skipping index write",
                        extra={"document_id": str(document_id)},
                    )
                    return None

                new_faiss_ids: list[int] = []
                faiss_written = False
                try:
                    old_faiss_ids = list(
                        db.scalars(
                            select(DocumentChunk.faiss_vector_id).where(
                                DocumentChunk.document_id == document_id,
                                DocumentChunk.owner_user_id == owner_user_id,
                            )
                        ).all()
                    )
                    db.execute(
                        delete(DocumentChunk).where(
                            DocumentChunk.document_id == document_id,
                            DocumentChunk.owner_user_id == owner_user_id,
                        )
                    )

                    new_chunks: list[DocumentChunk] = []
                    for cand in chunk_candidates:
                        chunk = DocumentChunk(
                            document_id=document_id,
                            owner_user_id=owner_user_id,
                            chunk_index=cand.chunk_index,
                            chunk_text=cand.chunk_text,
                            page_number=cand.page_number,
                            section_title=cand.section_title,
                            token_count=cand.token_count,
                            metadata_json=cand.metadata_json,
                        )
                        db.add(chunk)
                        new_chunks.append(chunk)
                    db.flush()
                    new_faiss_ids = [c.faiss_vector_id for c in new_chunks]

                    if old_faiss_ids:
                        self._faiss.remove_vectors(
                            owner_user_id=owner_user_id,
                            faiss_ids=old_faiss_ids,
                        )

                    self._faiss.add_vectors(
                        owner_user_id=owner_user_id,
                        faiss_ids=new_faiss_ids,
                        vectors=vectors,
                        provider=embedder.provider_name,
                        model=embedder.model_name,
                        dimension=embedder.dimension,
                    )
                    faiss_written = True

                    doc.processing_status = DocumentProcessingStatus.COMPLETED
                    doc.processing_error = None
                    doc.chunk_count = len(new_chunks)
                    doc.embedding_provider = embedder.provider_name
                    doc.embedding_model = embedder.model_name
                    doc.embedding_dimension = embedder.dimension
                    doc.processed_at = datetime.now(UTC)
                    db.flush()

                    all_owner_chunks = db.execute(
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
                        chunk_records=[(row[0], row[1]) for row in all_owner_chunks],
                    )

                    db.commit()
                    logger.info(
                        "Completed document ingestion",
                        extra={
                            "document_id": str(document_id),
                            "owner_user_id": str(owner_user_id),
                            "chunk_count": len(new_chunks),
                            "embedding_model": embedder.model_name,
                            "embedding_dimension": embedder.dimension,
                        },
                    )
                    return DocumentProcessingStatus.COMPLETED
                except Exception as exc:
                    db.rollback()
                    if faiss_written and new_faiss_ids:
                        self._compensate_after_db_rollback(
                            owner_user_id=owner_user_id,
                            added_faiss_ids=new_faiss_ids,
                        )
                    self.mark_failed(
                        document_id=document_id,
                        error_message=sanitize_processing_error(exc),
                    )
                    return DocumentProcessingStatus.FAILED

    def _compensate_after_db_rollback(
        self,
        *,
        owner_user_id: uuid.UUID,
        added_faiss_ids: list[int],
    ) -> None:
        """Best-effort cleanup of FAISS/BM25 files when DB commit fails after index writes."""
        try:
            self._faiss.remove_vectors(
                owner_user_id=owner_user_id,
                faiss_ids=added_faiss_ids,
            )
            with self._session_factory() as db:
                committed_chunks = db.execute(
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
                chunk_records=[(row[0], row[1]) for row in committed_chunks],
            )
        except Exception as exc:
            logger.warning(
                "Failed compensating index files after DB rollback",
                extra={"owner_user_id": str(owner_user_id), "error_type": type(exc).__name__},
            )

    def rebuild_user_indexes(self, *, owner_user_id: uuid.UUID) -> int:
        """Safely rebuild a user's FAISS and BM25 indexes under the unified user index lock."""
        with user_write_lock(
            namespace="user_index",
            owner_user_id=owner_user_id,
            redis_url=self._settings.redis_url,
            key_prefix=self._settings.redis_key_prefix,
        ):
            with self._session_factory() as db:
                active_processing = db.scalar(
                    select(Document.id).where(
                        Document.owner_user_id == owner_user_id,
                        Document.processing_status == DocumentProcessingStatus.PROCESSING,
                    )
                )
                if active_processing is not None:
                    raise ConflictError(
                        "Wait for active document processing to complete before reindexing"
                    )

                rows = db.execute(
                    select(
                        DocumentChunk.id,
                        DocumentChunk.faiss_vector_id,
                        DocumentChunk.chunk_text,
                        DocumentChunk.document_id,
                    )
                    .join(Document, DocumentChunk.document_id == Document.id)
                    .where(
                        DocumentChunk.owner_user_id == owner_user_id,
                        Document.owner_user_id == owner_user_id,
                        Document.processing_status == DocumentProcessingStatus.COMPLETED,
                    )
                    .order_by(DocumentChunk.created_at.asc(), DocumentChunk.chunk_index.asc())
                ).all()

            chunk_ids = [row[0] for row in rows]
            faiss_ids = [int(row[1]) for row in rows]
            texts = [str(row[2]) for row in rows]
            doc_ids = {row[3] for row in rows}

            embedder = self._get_embedder()
            vectors = embedder.embed_documents(texts) if texts else []

            self._faiss.rebuild_index(
                owner_user_id=owner_user_id,
                faiss_ids=faiss_ids,
                vectors=vectors,
                provider=embedder.provider_name,
                model=embedder.model_name,
                dimension=embedder.dimension,
            )
            self._bm25.rebuild_for_user(
                owner_user_id=owner_user_id,
                chunk_records=list(zip(chunk_ids, texts, strict=True)),
            )

            if doc_ids:
                with self._session_factory() as db:
                    docs = db.scalars(
                        select(Document).where(
                            Document.owner_user_id == owner_user_id,
                            Document.id.in_(list(doc_ids)),
                        )
                    ).all()
                    for doc in docs:
                        doc.embedding_provider = embedder.provider_name
                        doc.embedding_model = embedder.model_name
                        doc.embedding_dimension = embedder.dimension
                        doc.processed_at = datetime.now(UTC)
                    db.commit()

            logger.info(
                "Rebuilt user retrieval indexes",
                extra={"owner_user_id": str(owner_user_id), "chunk_count": len(chunk_ids)},
            )
            return len(chunk_ids)

    def mark_failed(self, *, document_id: uuid.UUID, error_message: str) -> None:
        """Persist a safe failure status without leaving documents stuck in processing."""
        with self._session_factory() as db:
            doc = db.get(Document, document_id)
            if doc is not None:
                doc.processing_status = DocumentProcessingStatus.FAILED
                doc.processing_error = error_message[:500]
                db.commit()
