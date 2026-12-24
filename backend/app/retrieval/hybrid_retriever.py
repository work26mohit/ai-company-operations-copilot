"""Hybrid retrieval combining FAISS semantic search, BM25 keyword search, and RRF."""

from __future__ import annotations

import asyncio
import uuid
from collections import defaultdict
from dataclasses import dataclass
from typing import Literal

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.models.document_chunk import DocumentChunk
from app.observability import SpanKind, get_current_tracer
from app.repositories.document_repository import DocumentRepository
from app.retrieval.bm25_store import Bm25IndexStore
from app.retrieval.embeddings import EmbeddingProvider, get_embedding_provider
from app.retrieval.faiss_store import FaissIndexStore
from app.schemas.document import (
    RetrievalResultItem,
    RetrievalSearchRequest,
    RetrievalSearchResponse,
)


@dataclass
class _FusedCandidate:
    chunk_id: uuid.UUID
    score: float
    from_vector: bool = False
    from_keyword: bool = False


def compute_rrf_fusion(
    *,
    vector_ranked_chunk_ids: list[uuid.UUID],
    keyword_ranked_chunk_ids: list[uuid.UUID],
    rrf_k: int = 60,
) -> list[tuple[uuid.UUID, float, Literal["vector", "keyword", "hybrid"]]]:
    """Combine vector and keyword ranked chunk IDs using Reciprocal Rank Fusion."""
    accum: dict[uuid.UUID, _FusedCandidate] = {}

    for rank, chunk_id in enumerate(vector_ranked_chunk_ids, start=1):
        entry = accum.get(chunk_id)
        if entry is None:
            entry = _FusedCandidate(chunk_id=chunk_id, score=0.0)
            accum[chunk_id] = entry
        entry.score += 1.0 / (rrf_k + rank)
        entry.from_vector = True

    for rank, chunk_id in enumerate(keyword_ranked_chunk_ids, start=1):
        entry = accum.get(chunk_id)
        if entry is None:
            entry = _FusedCandidate(chunk_id=chunk_id, score=0.0)
            accum[chunk_id] = entry
        entry.score += 1.0 / (rrf_k + rank)
        entry.from_keyword = True

    ordered = sorted(accum.values(), key=lambda item: item.score, reverse=True)
    fused: list[tuple[uuid.UUID, float, Literal["vector", "keyword", "hybrid"]]] = []
    for item in ordered:
        if item.from_vector and item.from_keyword:
            source: Literal["vector", "keyword", "hybrid"] = "hybrid"
        elif item.from_vector:
            source = "vector"
        else:
            source = "keyword"
        fused.append((item.chunk_id, item.score, source))
    return fused


class HybridRetrieverService:
    """User-isolated retrieval service across FAISS, BM25, and PostgreSQL."""

    def __init__(
        self,
        *,
        db: AsyncSession,
        settings: Settings,
        faiss_store: FaissIndexStore | None = None,
        bm25_store: Bm25IndexStore | None = None,
        embedding_provider: EmbeddingProvider | None = None,
    ) -> None:
        self._db = db
        self._settings = settings
        self._repo = DocumentRepository(db)
        self._faiss = faiss_store or FaissIndexStore(
            base_dir=settings.data_dir,
            redis_url=settings.redis_url,
            redis_key_prefix=settings.redis_key_prefix,
            num_threads=settings.faiss_num_threads,
            cache_maxsize=settings.retrieval_index_cache_max_entries,
        )
        self._bm25 = bm25_store or Bm25IndexStore(
            base_dir=settings.data_dir,
            redis_url=settings.redis_url,
            redis_key_prefix=settings.redis_key_prefix,
            cache_maxsize=settings.retrieval_index_cache_max_entries,
        )
        self._embedding_provider = embedding_provider

    def _get_embeddings(self) -> EmbeddingProvider:
        if self._embedding_provider is None:
            self._embedding_provider = get_embedding_provider(self._settings)
        return self._embedding_provider

    async def search(
        self,
        *,
        owner_user_id: uuid.UUID,
        request: RetrievalSearchRequest,
    ) -> RetrievalSearchResponse:
        """Execute semantic, keyword, or RRF hybrid retrieval strictly scoped to owner_user_id."""
        from contextlib import nullcontext

        tracer = get_current_tracer(self._settings)
        top_k = min(request.top_k, self._settings.retrieval_max_top_k)
        span_ctx = (
            tracer.start_span(
                "retrieval.search",
                kind=SpanKind.RETRIEVAL,
                user_id=str(owner_user_id),
                attributes={
                    "mode": request.mode,
                    "top_k": top_k,
                    "document_filter_count": len(request.document_ids or []),
                    "query_chars": len(request.query),
                },
            )
            if tracer is not None
            else nullcontext()
        )
        with span_ctx as span_scope:
            response = await self._execute_search(
                owner_user_id=owner_user_id,
                request=request,
                top_k=top_k,
            )
            if span_scope is not None:
                span_scope.set_attribute("result_count", len(response.results))
                span_scope.set_attribute(
                    "distinct_documents",
                    len({r.document_id for r in response.results}),
                )
            return response

    async def _execute_search(
        self,
        *,
        owner_user_id: uuid.UUID,
        request: RetrievalSearchRequest,
        top_k: int,
    ) -> RetrievalSearchResponse:
        candidate_k = max(top_k * 4, 20) if request.document_ids else max(top_k * 3, 15)

        vector_hits_by_chunk: list[tuple[uuid.UUID, float]] = []
        keyword_hits_by_chunk: list[tuple[uuid.UUID, float]] = []
        chunk_lookup: dict[uuid.UUID, tuple[DocumentChunk, str]] = {}

        if request.mode in ("hybrid", "vector"):
            embedder = self._get_embeddings()
            query_vector = await asyncio.to_thread(embedder.embed_query, request.query)
            faiss_hits = await asyncio.to_thread(
                self._faiss.search,
                owner_user_id=owner_user_id,
                query_vector=query_vector,
                top_k=candidate_k,
                provider=embedder.provider_name,
                model=embedder.model_name,
                dimension=embedder.dimension,
            )
            if faiss_hits:
                faiss_ids = [fid for fid, _ in faiss_hits]
                hydrated_vec = await self._repo.get_chunks_by_faiss_ids_for_owner(
                    owner_user_id=owner_user_id,
                    faiss_ids=faiss_ids,
                    document_ids=request.document_ids,
                )
                id_to_chunk: dict[int, tuple[DocumentChunk, str]] = {}
                for chunk, filename in hydrated_vec:
                    pair = (chunk, filename)
                    id_to_chunk[chunk.faiss_vector_id] = pair
                    chunk_lookup[chunk.id] = pair
                for fid, score in faiss_hits:
                    matched = id_to_chunk.get(fid)
                    if matched is not None:
                        vector_hits_by_chunk.append((matched[0].id, score))

        if request.mode in ("hybrid", "keyword"):
            # Rebuild BM25 from PostgreSQL if index file is missing while chunks exist.
            if not self._bm25.has_index(owner_user_id):
                owner_chunks = await self._repo.list_all_chunks_for_owner(
                    owner_user_id=owner_user_id
                )
                if owner_chunks:
                    await asyncio.to_thread(
                        self._bm25.rebuild_for_user,
                        owner_user_id=owner_user_id,
                        chunk_records=[(c.id, c.chunk_text) for c in owner_chunks],
                    )
            keyword_hits_by_chunk = await asyncio.to_thread(
                self._bm25.search,
                owner_user_id=owner_user_id,
                query=request.query,
                top_k=candidate_k,
            )

        ranked_entries: list[tuple[uuid.UUID, float, Literal["vector", "keyword", "hybrid"]]]
        if request.mode == "vector":
            ranked_entries = [(cid, score, "vector") for cid, score in vector_hits_by_chunk]
        elif request.mode == "keyword":
            ranked_entries = [(cid, score, "keyword") for cid, score in keyword_hits_by_chunk]
        else:
            ranked_entries = compute_rrf_fusion(
                vector_ranked_chunk_ids=[cid for cid, _ in vector_hits_by_chunk],
                keyword_ranked_chunk_ids=[cid for cid, _ in keyword_hits_by_chunk],
                rrf_k=self._settings.rrf_k,
            )

        missing_ids = [cid for cid, _, _ in ranked_entries if cid not in chunk_lookup]
        if missing_ids:
            hydrated_rows = await self._repo.get_chunks_by_ids_for_owner(
                owner_user_id=owner_user_id,
                chunk_ids=missing_ids,
                document_ids=request.document_ids,
            )
            for chunk, filename in hydrated_rows:
                chunk_lookup[chunk.id] = (chunk, filename)

        results: list[RetrievalResultItem] = []
        seen_docs: defaultdict[uuid.UUID, int] = defaultdict(int)
        for chunk_id, score, source in ranked_entries:
            matched = chunk_lookup.get(chunk_id)
            if matched is None:
                continue
            chunk, filename = matched
            seen_docs[chunk.document_id] += 1
            results.append(
                RetrievalResultItem(
                    chunk_id=chunk.id,
                    document_id=chunk.document_id,
                    filename=filename,
                    relevant_text=chunk.chunk_text,
                    score=round(score, 6),
                    retrieval_source=source,
                    chunk_index=chunk.chunk_index,
                    page_number=chunk.page_number,
                    section_title=chunk.section_title,
                    metadata=dict(chunk.metadata_json or {}),
                )
            )
            if len(results) >= top_k:
                break

        return RetrievalSearchResponse(
            query=request.query,
            mode=request.mode,
            top_k=top_k,
            results=results,
        )
