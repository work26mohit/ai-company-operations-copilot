"""Security tests verifying strict per-user document and retrieval isolation."""

import uuid
from pathlib import Path

import pytest
from httpx import AsyncClient
from tests.conftest import get_test_settings
from tests.integration.test_documents_and_retrieval import (
    DeterministicEmbeddingProvider,
    _build_sync_pipeline,
    _register_and_login,
)


@pytest.mark.asyncio
async def test_user_isolation_across_documents_and_all_retrieval_modes(
    client: AsyncClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = get_test_settings().model_copy(
        update={
            "data_dir": str(tmp_path),
            "embedding_dimension": 4,
            "gemini_api_key": "dummy-test-key-for-security",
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

    # Unauthenticated access rejected
    assert (await client.get("/api/v1/documents")).status_code == 401
    assert (
        await client.post("/api/v1/retrieval/search", json={"query": "secret"})
    ).status_code == 401

    token_a, _ = await _register_and_login(client, "alice@company.com")
    token_b, _ = await _register_and_login(client, "bob@company.com")
    headers_a = {"Authorization": f"Bearer {token_a}"}
    headers_b = {"Authorization": f"Bearer {token_b}"}

    # Alice uploads confidential document
    res_a = await client.post(
        "/api/v1/documents/upload",
        headers=headers_a,
        files={
            "file": (
                "alice_confidential.txt",
                b"Alice confidential executive merger policy requires board approval.",
                "text/plain",
            )
        },
    )
    assert res_a.status_code == 202
    doc_a_id = res_a.json()["document"]["id"]

    pipeline = _build_sync_pipeline(settings)
    pipeline.process_document(document_id=uuid.UUID(doc_a_id))

    # Bob uploads unrelated document
    res_b = await client.post(
        "/api/v1/documents/upload",
        headers=headers_b,
        files={
            "file": (
                "bob_notes.txt",
                b"Redis cache TTL configuration for local development.",
                "text/plain",
            )
        },
    )
    assert res_b.status_code == 202
    doc_b_id = res_b.json()["document"]["id"]
    pipeline.process_document(document_id=uuid.UUID(doc_b_id))

    # Bob cannot list, inspect, reprocess, or delete Alice's document
    bob_list = await client.get("/api/v1/documents", headers=headers_b)
    assert bob_list.status_code == 200
    assert [d["id"] for d in bob_list.json()["items"]] == [doc_b_id]

    assert (await client.get(f"/api/v1/documents/{doc_a_id}", headers=headers_b)).status_code == 404
    assert (
        await client.post(f"/api/v1/documents/{doc_a_id}/reprocess", headers=headers_b)
    ).status_code == 404
    assert (
        await client.delete(f"/api/v1/documents/{doc_a_id}", headers=headers_b)
    ).status_code == 404

    # Bob cannot retrieve Alice's confidential chunks in ANY mode, even if passing doc_a_id
    for mode in ("hybrid", "vector", "keyword"):
        bob_search = await client.post(
            "/api/v1/retrieval/search",
            headers=headers_b,
            json={
                "query": "confidential executive merger policy",
                "mode": mode,
                "top_k": 10,
                "document_ids": [doc_a_id],
            },
        )
        assert bob_search.status_code == 200
        assert bob_search.json()["results"] == []

        bob_unfiltered = await client.post(
            "/api/v1/retrieval/search",
            headers=headers_b,
            json={"query": "confidential executive merger policy", "mode": mode, "top_k": 10},
        )
        assert bob_unfiltered.status_code == 200
        assert all(
            item["document_id"] != doc_a_id for item in bob_unfiltered.json()["results"]
        )
