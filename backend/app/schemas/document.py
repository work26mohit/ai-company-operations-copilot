"""Pydantic schemas for knowledge documents, ingestion status, and hybrid retrieval."""

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.models.document import DocumentProcessingStatus


class DocumentRead(BaseModel):
    """Public representation of a user-owned knowledge document."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    owner_user_id: uuid.UUID
    original_filename: str
    sanitized_filename: str
    file_type: str
    mime_type: str
    file_size: int
    sha256_checksum: str
    processing_status: DocumentProcessingStatus
    processing_error: str | None = None
    chunk_count: int
    embedding_provider: str | None = None
    embedding_model: str | None = None
    embedding_dimension: int | None = None
    created_at: datetime
    updated_at: datetime
    processed_at: datetime | None = None


class DocumentListResponse(BaseModel):
    """Paginated list of documents owned by the authenticated user."""

    items: list[DocumentRead]
    total: int


class DocumentUploadResponse(BaseModel):
    """Response returned when a document is accepted for ingestion."""

    document: DocumentRead
    message: str


class RetrievalSearchRequest(BaseModel):
    """Hybrid retrieval search query parameters."""

    model_config = ConfigDict(extra="forbid")

    query: str = Field(..., min_length=1, max_length=2000)
    mode: Literal["hybrid", "vector", "keyword"] = "hybrid"
    top_k: int = Field(default=5, ge=1, le=20)
    document_ids: list[uuid.UUID] | None = Field(default=None, max_length=50)


class RetrievalResultItem(BaseModel):
    """Normalized chunk returned by semantic, keyword, or hybrid RRF search."""

    chunk_id: uuid.UUID
    document_id: uuid.UUID
    filename: str
    relevant_text: str
    score: float
    retrieval_source: Literal["vector", "keyword", "hybrid"]
    chunk_index: int
    page_number: int | None = None
    section_title: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class RetrievalSearchResponse(BaseModel):
    """Normalized hybrid search response scoped to the authenticated user."""

    query: str
    mode: Literal["hybrid", "vector", "keyword"]
    top_k: int
    results: list[RetrievalResultItem]
