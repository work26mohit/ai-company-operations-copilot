"""Integration tests for document upload, ingestion, hybrid retrieval, reprocess, and deletion."""

import uuid
from pathlib import Path

import pytest
from app.core.config import Settings
from app.models.document import Document, DocumentProcessingStatus
from app.models.document_chunk import DocumentChunk
from app.services.ingestion_service import IngestionPipelineService
from httpx import AsyncClient
from sqlalchemy import create_engine, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session, sessionmaker
from tests.conftest import get_test_settings


class DeterministicEmbeddingProvider:
    """Fast deterministic test double mapping keywords into orthogonal embedding axes."""

    provider_name = "gemini"
    model_name = "gemini-embedding-001"
    dimension = 4

    def _encode(self, text: str) -> list[float]:
        lowered = text.lower()
        vec = [
            1.0 if ("policy" in lowered or "approval" in lowered) else 0.05,
            1.0 if ("postgres" in lowered or "alembic" in lowered) else 0.05,
            1.0 if ("redis" in lowered or "cache" in lowered) else 0.05,
            0.1,
        ]
        norm = sum(x * x for x in vec) ** 0.5
        return [x / norm for x in vec]

    def embed_documents(
        self,
        texts: list[str],
        *,
        document_id: uuid.UUID | None = None,
    ) -> list[list[float]]:
        _ = document_id
        return [self._encode(t) for t in texts]

    def embed_query(self, query: str) -> list[float]:
        return self._encode(query)


async def _register_and_login(client: AsyncClient, email: str) -> tuple[str, uuid.UUID]:
    reg = await client.post(
        "/api/v1/auth/register",
        json={"email": email, "full_name": "Test User", "password": "Password123"},
    )
    assert reg.status_code == 201
    user_id = uuid.UUID(reg.json()["id"])

    login = await client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": "Password123"},
    )
    assert login.status_code == 200
    return str(login.json()["access_token"]), user_id


def _build_sync_pipeline(settings: Settings) -> IngestionPipelineService:
    engine = create_engine(settings.sync_database_url, pool_pre_ping=True)
    factory = sessionmaker(bind=engine, class_=Session, expire_on_commit=False)
    return IngestionPipelineService(
        session_factory=factory,
        settings=settings,
        embedding_provider=DeterministicEmbeddingProvider(),
    )


@pytest.mark.asyncio
async def test_document_upload_ingestion_hybrid_search_and_delete_lifecycle(
    client: AsyncClient,
    db_session: AsyncSession,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = get_test_settings().model_copy(
        update={
            "data_dir": str(tmp_path),
            "embedding_dimension": 4,
            "gemini_api_key": "dummy-test-key-for-integration",
        }
    )
    from app.core.config import get_settings

    client._transport.app.dependency_overrides[get_settings] = lambda: settings  # type: ignore[attr-defined]
    monkeypatch.setattr(
        "app.services.document_service.default_enqueue_ingestion",
        lambda _doc_id, _force=False: None,
    )
    monkeypatch.setattr(
        "app.retrieval.hybrid_retriever.get_embedding_provider",
        lambda _settings: DeterministicEmbeddingProvider(),
    )

    token, _user_id = await _register_and_login(client, "kb-owner@company.com")
    auth_headers = {"Authorization": f"Bearer {token}"}

    # Upload TXT document
    upload_res = await client.post(
        "/api/v1/documents/upload",
        headers=auth_headers,
        files={
            "file": (
                "ops_policy.txt",
                b"Deployment policy requires explicit approval before production hotfixes.\n"
                b"PostgreSQL migrations must run with Alembic upgrade head.",
                "text/plain",
            )
        },
    )
    assert upload_res.status_code == 202
    doc_id = uuid.UUID(upload_res.json()["document"]["id"])
    assert upload_res.json()["document"]["processing_status"] == "queued"

    # Duplicate checksum rejected with 409
    dup_res = await client.post(
        "/api/v1/documents/upload",
        headers=auth_headers,
        files={
            "file": (
                "ops_policy_copy.txt",
                b"Deployment policy requires explicit approval before production hotfixes.\n"
                b"PostgreSQL migrations must run with Alembic upgrade head.",
                "text/plain",
            )
        },
    )
    assert dup_res.status_code == 409

    # Run deterministic ingestion pipeline synchronously
    pipeline = _build_sync_pipeline(settings)
    status = pipeline.process_document(document_id=doc_id)
    assert status == DocumentProcessingStatus.COMPLETED

    # Verify status via API
    detail_res = await client.get(f"/api/v1/documents/{doc_id}", headers=auth_headers)
    assert detail_res.status_code == 200
    detail = detail_res.json()
    assert detail["processing_status"] == "completed"
    assert detail["chunk_count"] >= 1
    assert detail["embedding_model"] == "gemini-embedding-001"
    assert detail["embedding_dimension"] == 4

    # Search in hybrid, vector, and keyword modes
    for mode in ("hybrid", "vector", "keyword"):
        search_res = await client.post(
            "/api/v1/retrieval/search",
            headers=auth_headers,
            json={"query": "deployment policy approval", "mode": mode, "top_k": 5},
        )
        assert search_res.status_code == 200
        body = search_res.json()
        assert len(body["results"]) >= 1
        assert body["results"][0]["document_id"] == str(doc_id)
        assert body["results"][0]["retrieval_source"] == mode

    # Reprocess document completes cleanly without duplicate chunks
    reproc_res = await client.post(f"/api/v1/documents/{doc_id}/reprocess", headers=auth_headers)
    assert reproc_res.status_code == 202
    assert pipeline.process_document(document_id=doc_id, force_reprocess=True) == (
        DocumentProcessingStatus.COMPLETED
    )

    # Delete document cleans DB chunks, FAISS, BM25, and search returns empty
    del_res = await client.delete(f"/api/v1/documents/{doc_id}", headers=auth_headers)
    assert del_res.status_code == 200

    remaining_docs = (
        await db_session.execute(select(Document).where(Document.id == doc_id))
    ).scalar_one_or_none()
    assert remaining_docs is None
    remaining_chunks = (
        (await db_session.execute(select(DocumentChunk).where(DocumentChunk.document_id == doc_id)))
        .scalars()
        .all()
    )
    assert remaining_chunks == []

    post_del_search = await client.post(
        "/api/v1/retrieval/search",
        headers=auth_headers,
        json={"query": "deployment policy approval", "mode": "hybrid", "top_k": 5},
    )
    assert post_del_search.status_code == 200
    assert post_del_search.json()["results"] == []


@pytest.mark.asyncio
async def test_deleted_document_mid_processing_leaves_no_orphans(
    client: AsyncClient,
    db_session: AsyncSession,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = get_test_settings().model_copy(
        update={"data_dir": str(tmp_path), "embedding_dimension": 4}
    )
    from app.core.config import get_settings

    client._transport.app.dependency_overrides[get_settings] = lambda: settings  # type: ignore[attr-defined]
    monkeypatch.setattr(
        "app.services.document_service.default_enqueue_ingestion",
        lambda _doc_id, _force=False: None,
    )

    token, _ = await _register_and_login(client, "race@company.com")
    auth_headers = {"Authorization": f"Bearer {token}"}

    upload_res = await client.post(
        "/api/v1/documents/upload",
        headers=auth_headers,
        files={"file": ("race.txt", b"Temporary document deleted mid-run.", "text/plain")},
    )
    doc_id = uuid.UUID(upload_res.json()["document"]["id"])

    # Delete before worker completes
    await client.delete(f"/api/v1/documents/{doc_id}", headers=auth_headers)

    pipeline = _build_sync_pipeline(settings)
    assert pipeline.process_document(document_id=doc_id) is None
    chunks = (
        (await db_session.execute(select(DocumentChunk).where(DocumentChunk.document_id == doc_id)))
        .scalars()
        .all()
    )
    assert chunks == []


@pytest.mark.asyncio
async def test_atomic_claim_stale_recovery_and_rollback_compensation(
    client: AsyncClient,
    db_session: AsyncSession,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from datetime import UTC, datetime, timedelta

    from app.retrieval.bm25_store import Bm25IndexStore
    from app.retrieval.faiss_store import FaissIndexStore

    settings = get_test_settings().model_copy(
        update={
            "data_dir": str(tmp_path),
            "embedding_dimension": 4,
            "stale_processing_timeout_minutes": 10,
        }
    )
    from app.core.config import get_settings

    client._transport.app.dependency_overrides[get_settings] = lambda: settings  # type: ignore[attr-defined]
    monkeypatch.setattr(
        "app.services.document_service.default_enqueue_ingestion",
        lambda _doc_id, _force=False: None,
    )

    token, _ = await _register_and_login(client, "concurrency@company.com")
    auth_headers = {"Authorization": f"Bearer {token}"}

    upload_res = await client.post(
        "/api/v1/documents/upload",
        headers=auth_headers,
        files={"file": ("atomic.txt", b"Atomic claim and rollback safety test.", "text/plain")},
    )
    doc_id = uuid.UUID(upload_res.json()["document"]["id"])
    pipeline = _build_sync_pipeline(settings)

    # First claim succeeds; second concurrent claim sees PROCESSING and skips.
    claim1 = pipeline._claim_document(document_id=doc_id, force_reprocess=False)
    assert isinstance(claim1, tuple)
    claim2 = pipeline._claim_document(document_id=doc_id, force_reprocess=False)
    assert claim2 == DocumentProcessingStatus.PROCESSING

    # Simulate stale worker crash (>10 min old PROCESSING) -> reprocess API allows recovery.
    doc_row = (await db_session.execute(select(Document).where(Document.id == doc_id))).scalar_one()
    doc_row.updated_at = datetime.now(UTC) - timedelta(minutes=20)
    await db_session.commit()

    stale_reproc = await client.post(f"/api/v1/documents/{doc_id}/reprocess", headers=auth_headers)
    assert stale_reproc.status_code == 202

    # Simulate BM25 crash after FAISS write -> DB rolls back and FAISS vectors are compensated.
    monkeypatch.setattr(
        Bm25IndexStore,
        "rebuild_for_user",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("disk full")),
    )
    status = pipeline.process_document(document_id=doc_id, force_reprocess=True)
    assert status == DocumentProcessingStatus.FAILED

    db_session.expire_all()
    refreshed_doc = (
        await db_session.execute(select(Document).where(Document.id == doc_id))
    ).scalar_one()
    assert refreshed_doc.processing_status == DocumentProcessingStatus.FAILED
    chunks = (
        (await db_session.execute(select(DocumentChunk).where(DocumentChunk.document_id == doc_id)))
        .scalars()
        .all()
    )
    assert chunks == []
    faiss_store = FaissIndexStore(base_dir=tmp_path, redis_url=None)
    meta = faiss_store.read_metadata(refreshed_doc.owner_user_id)
    assert meta is None or meta["vector_count"] == 0


@pytest.mark.asyncio
async def test_reprocess_rejects_active_queued_document_and_recovers_stale_queued(
    client: AsyncClient,
    db_session: AsyncSession,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from datetime import UTC, datetime, timedelta

    settings = get_test_settings().model_copy(
        update={
            "data_dir": str(tmp_path),
            "embedding_dimension": 4,
            "stale_processing_timeout_minutes": 10,
        }
    )
    from app.core.config import get_settings

    client._transport.app.dependency_overrides[get_settings] = lambda: settings  # type: ignore[attr-defined]
    enqueued_calls: list[tuple[uuid.UUID, bool]] = []
    monkeypatch.setattr(
        "app.services.document_service.default_enqueue_ingestion",
        lambda doc_id, force=False: enqueued_calls.append((doc_id, force)),
    )

    token, _ = await _register_and_login(client, "queued-guard@company.com")
    auth_headers = {"Authorization": f"Bearer {token}"}

    upload_res = await client.post(
        "/api/v1/documents/upload",
        headers=auth_headers,
        files={"file": ("queued.txt", b"Prevent duplicate queued task dispatch.", "text/plain")},
    )
    assert upload_res.status_code == 202
    doc_id = uuid.UUID(upload_res.json()["document"]["id"])
    assert len(enqueued_calls) == 1

    # Freshly queued document must reject duplicate reprocess requests with 409 Conflict.
    dup_reproc = await client.post(f"/api/v1/documents/{doc_id}/reprocess", headers=auth_headers)
    assert dup_reproc.status_code == 409
    assert len(enqueued_calls) == 1

    # Stale queued document (>10 min old) can still be recovered via reprocess.
    doc_row = (await db_session.execute(select(Document).where(Document.id == doc_id))).scalar_one()
    doc_row.updated_at = datetime.now(UTC) - timedelta(minutes=20)
    await db_session.commit()

    stale_reproc = await client.post(f"/api/v1/documents/{doc_id}/reprocess", headers=auth_headers)
    assert stale_reproc.status_code == 202
    assert len(enqueued_calls) == 2
    assert enqueued_calls[1] == (doc_id, True)
