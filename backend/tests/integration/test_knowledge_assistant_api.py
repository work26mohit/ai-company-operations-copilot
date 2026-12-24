"""Integration tests for Phase 4 Knowledge Assistant end-to-end RAG, citations, and telemetry."""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

import pytest
from app.agents.schemas import (
    AnswerStatus,
    IntentClassification,
    IntentType,
    KnowledgeGroundedOutput,
)
from app.core.config import Settings, get_settings
from app.llm.gateway import LiteLLMGateway, StructuredCompletionResult, TokenUsage
from app.models.agent_run import AgentRun
from app.models.document import Document, DocumentProcessingStatus
from app.retrieval.bm25_store import clear_bm25_index_cache
from app.retrieval.faiss_store import clear_faiss_index_cache
from app.services.ingestion_service import IngestionPipelineService
from httpx import AsyncClient
from pydantic import SecretStr
from sqlalchemy import create_engine, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from sqlalchemy.orm import Session, sessionmaker
from tests.conftest import get_test_settings


class _DeterministicEmbedder:
    provider_name = "gemini"
    model_name = "gemini-embedding-001"
    dimension = 4

    def _encode(self, text: str) -> list[float]:
        lowered = text.lower()
        vec = [
            1.0 if ("leave" in lowered or "carryover" in lowered or "policy" in lowered) else 0.05,
            1.0 if ("approval" in lowered or "manager" in lowered) else 0.05,
            1.0 if ("revenue" in lowered or "conflict" in lowered) else 0.05,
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


def _configure_test_settings(client: AsyncClient, tmp_path: Path, **updates: Any) -> Settings:
    base = get_test_settings().model_copy(
        update={
            "data_dir": str(tmp_path),
            "embedding_dimension": 4,
            "gemini_api_key": SecretStr("dummy-gemini-key-for-tests"),
            "groq_api_key": SecretStr("dummy-groq-key-for-tests"),
            "llm_primary_model": "gemini/gemini-3.5-flash-lite",
            "llm_fallback_model": "groq/openai/gpt-oss-20b",
            **updates,
        }
    )
    client._transport.app.dependency_overrides[get_settings] = lambda: base  # type: ignore[attr-defined]
    return base


async def _register_and_login(client: AsyncClient, email: str) -> tuple[str, uuid.UUID]:
    reg = await client.post(
        "/api/v1/auth/register",
        json={"email": email, "full_name": "Knowledge Tester", "password": "Password123"},
    )
    assert reg.status_code == 201
    user_id = uuid.UUID(reg.json()["id"])

    login = await client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": "Password123"},
    )
    assert login.status_code == 200
    return str(login.json()["access_token"]), user_id


def _run_sync_ingestion(settings: Settings, doc_id: uuid.UUID) -> None:
    engine = create_engine(settings.sync_database_url, pool_pre_ping=True)
    factory = sessionmaker(bind=engine, class_=Session, expire_on_commit=False)
    try:
        pipeline = IngestionPipelineService(
            session_factory=factory,
            settings=settings,
            embedding_provider=_DeterministicEmbedder(),
        )
        pipeline.process_document(document_id=doc_id)
    finally:
        engine.dispose()


@pytest.mark.asyncio
async def test_knowledge_grounded_answer_citations_and_telemetry_persistence(
    client: AsyncClient,
    db_engine: AsyncEngine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clear_faiss_index_cache()
    clear_bm25_index_cache()
    settings = _configure_test_settings(client, tmp_path)
    monkeypatch.setattr(
        "app.services.document_service.default_enqueue_ingestion",
        lambda _doc_id, _force=False: None,
    )
    monkeypatch.setattr(
        "app.retrieval.hybrid_retriever.get_embedding_provider",
        lambda _settings: _DeterministicEmbedder(),
    )

    token, _ = await _register_and_login(client, "leave@company.com")
    headers = {"Authorization": f"Bearer {token}"}

    up = await client.post(
        "/api/v1/documents/upload",
        headers=headers,
        files={
            "file": (
                "employee_leave_policy.txt",
                (
                    b"Employee Leave Policy:\n"
                    b"- Employees receive 18 annual leave days.\n"
                    b"- Employees receive 10 sick leave days.\n"
                    b"- Leave requests longer than 3 working days require manager approval.\n"
                    b"- Unused annual leave carryover is limited to 5 days.\n"
                ),
                "text/plain",
            )
        },
    )
    assert up.status_code == 202
    doc_id = uuid.UUID(up.json()["document"]["id"])
    _run_sync_ingestion(settings, doc_id)

    async def fake_structured(
        _self: LiteLLMGateway,
        _messages: list[Any],
        *,
        schema: type[Any],
        **_kw: Any,
    ) -> StructuredCompletionResult:
        if schema.__name__ == "IntentClassification":
            return StructuredCompletionResult(
                parsed=IntentClassification(
                    intent=IntentType.KNOWLEDGE,
                    confidence=0.96,
                    reason="Company leave policy question.",
                ),
                provider="gemini",
                model="gemini/gemini-3.5-flash-lite",
                fallback_used=False,
                token_usage=TokenUsage(12, 6, 18),
                duration_ms=10,
            )
        return StructuredCompletionResult(
            parsed=KnowledgeGroundedOutput(
                answer="Employees receive 18 annual leave days per year.",
                status=AnswerStatus.ANSWERED,
                citations=["EV-1"],
            ),
            provider="gemini",
            model="gemini/gemini-3.5-flash-lite",
            fallback_used=False,
            token_usage=TokenUsage(120, 25, 145),
            duration_ms=22,
        )

    monkeypatch.setattr(LiteLLMGateway, "ainvoke_structured", fake_structured)

    res = await client.post(
        "/api/v1/agents/run",
        headers=headers,
        json={"message": "How many annual leave days do employees receive?"},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["detected_intent"] == "knowledge"
    assert body["execution_status"] == "completed"
    assert body["answer_status"] == "answered"
    assert body["retrieval_mode"] == "hybrid"
    assert body["retrieved_chunk_count"] >= 1
    assert len(body["citations"]) == 1
    assert body["citations"][0]["evidence_id"] == "EV-1"
    assert body["citations"][0]["document_id"] == str(doc_id)
    assert body["citations"][0]["document_name"] == "employee_leave_policy.txt"
    assert body["citations"][0]["page_number"] is None
    assert "18 annual leave days" in body["citations"][0]["excerpt"]

    # Telemetry row captures safe metrics without storing document text excerpts
    factory = async_sessionmaker(bind=db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        run_row = (await session.execute(select(AgentRun))).scalar_one()
        assert run_row.detected_intent == "knowledge"
        assert run_row.retrieval_mode == "hybrid"
        assert run_row.citation_count == 1
        assert run_row.selected_evidence_count == 1
        assert run_row.answer_status == "answered"
        assert run_row.total_tokens == 163


@pytest.mark.asyncio
async def test_knowledge_no_documents_and_processing_states(
    client: AsyncClient,
    db_engine: AsyncEngine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configure_test_settings(client, tmp_path)
    monkeypatch.setattr(
        "app.services.document_service.default_enqueue_ingestion",
        lambda _doc_id, _force=False: None,
    )
    token, _ = await _register_and_login(client, "nodocs@company.com")
    headers = {"Authorization": f"Bearer {token}"}

    calls: list[str] = []

    async def fake_structured(
        _self: LiteLLMGateway,
        _messages: list[Any],
        *,
        schema: type[Any],
        **_kw: Any,
    ) -> StructuredCompletionResult:
        calls.append(schema.__name__)
        return StructuredCompletionResult(
            parsed=IntentClassification(
                intent=IntentType.KNOWLEDGE,
                confidence=0.92,
                reason="Document question.",
            ),
            provider="gemini",
            model="gemini/gemini-3.5-flash-lite",
            fallback_used=False,
            token_usage=TokenUsage(10, 5, 15),
            duration_ms=8,
        )

    monkeypatch.setattr(LiteLLMGateway, "ainvoke_structured", fake_structured)

    # 1. User has zero uploaded documents -> insufficient_evidence without calling answer LLM
    res_empty = await client.post(
        "/api/v1/agents/run",
        headers=headers,
        json={"message": "What is our leave policy?"},
    )
    assert res_empty.status_code == 200
    b1 = res_empty.json()
    assert b1["answer_status"] == "insufficient_evidence"
    assert b1["citations"] == []
    assert "do not have any completed documents" in b1["final_response"].lower()
    assert calls == ["IntentClassification"]

    # 2. User has a queued/processing document -> honest still-processing message
    up = await client.post(
        "/api/v1/documents/upload",
        headers=headers,
        files={"file": ("pending.txt", b"Pending policy document", "text/plain")},
    )
    assert up.status_code == 202
    doc_id = uuid.UUID(up.json()["document"]["id"])

    factory = async_sessionmaker(bind=db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        doc = (await session.execute(select(Document).where(Document.id == doc_id))).scalar_one()
        doc.processing_status = DocumentProcessingStatus.PROCESSING
        await session.commit()

    res_proc = await client.post(
        "/api/v1/agents/run",
        headers=headers,
        json={"message": "What is in pending.txt?"},
    )
    assert res_proc.status_code == 200
    b2 = res_proc.json()
    assert b2["answer_status"] == "insufficient_evidence"
    assert "still being processed" in b2["final_response"].lower()


@pytest.mark.asyncio
async def test_knowledge_unrelated_partial_conflicting_and_deleted_midflight(
    client: AsyncClient,
    db_engine: AsyncEngine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clear_faiss_index_cache()
    clear_bm25_index_cache()
    settings = _configure_test_settings(client, tmp_path, knowledge_max_query_rewrites=0)
    monkeypatch.setattr(
        "app.services.document_service.default_enqueue_ingestion",
        lambda _doc_id, _force=False: None,
    )
    monkeypatch.setattr(
        "app.retrieval.hybrid_retriever.get_embedding_provider",
        lambda _settings: _DeterministicEmbedder(),
    )

    token, _ = await _register_and_login(client, "edge@company.com")
    headers = {"Authorization": f"Bearer {token}"}

    up = await client.post(
        "/api/v1/documents/upload",
        headers=headers,
        files={
            "file": (
                "conflict_leave.txt",
                (
                    b"Policy A says unused leave carryover is 5 days.\n"
                    b"Legacy memo mentions carryover conflict of 10 days for contractors.\n"
                ),
                "text/plain",
            )
        },
    )
    assert up.status_code == 202
    doc_id = uuid.UUID(up.json()["document"]["id"])
    _run_sync_ingestion(settings, doc_id)

    # 1. Unrelated question -> insufficient_evidence
    async def fake_unrelated(
        _self: LiteLLMGateway,
        _messages: list[Any],
        *,
        schema: type[Any],
        **_kw: Any,
    ) -> StructuredCompletionResult:
        if schema.__name__ == "IntentClassification":
            return StructuredCompletionResult(
                parsed=IntentClassification(
                    intent=IntentType.KNOWLEDGE,
                    confidence=0.9,
                    reason="Revenue question.",
                ),
                provider="gemini",
                model="gemini/gemini-3.5-flash-lite",
                fallback_used=False,
                token_usage=TokenUsage(10, 5, 15),
                duration_ms=5,
            )
        return StructuredCompletionResult(
            parsed=KnowledgeGroundedOutput(
                answer="Not mentioned in documents.",
                status=AnswerStatus.INSUFFICIENT_EVIDENCE,
                citations=[],
            ),
            provider="gemini",
            model="gemini/gemini-3.5-flash-lite",
            fallback_used=False,
            token_usage=TokenUsage(40, 10, 50),
            duration_ms=10,
        )

    monkeypatch.setattr(LiteLLMGateway, "ainvoke_structured", fake_unrelated)
    res_unrel = await client.post(
        "/api/v1/agents/run",
        headers=headers,
        json={"message": "What is the company's annual revenue?"},
    )
    assert res_unrel.status_code == 200
    assert res_unrel.json()["answer_status"] == "insufficient_evidence"
    assert res_unrel.json()["citations"] == []

    # 2. Partial / conflicting evidence -> partial_answer with valid citation
    async def fake_partial(
        _self: LiteLLMGateway,
        _messages: list[Any],
        *,
        schema: type[Any],
        **_kw: Any,
    ) -> StructuredCompletionResult:
        if schema.__name__ == "IntentClassification":
            return StructuredCompletionResult(
                parsed=IntentClassification(
                    intent=IntentType.KNOWLEDGE,
                    confidence=0.9,
                    reason="Carryover policy.",
                ),
                provider="gemini",
                model="gemini/gemini-3.5-flash-lite",
                fallback_used=False,
                token_usage=TokenUsage(10, 5, 15),
                duration_ms=5,
            )
        return StructuredCompletionResult(
            parsed=KnowledgeGroundedOutput(
                answer=(
                    "Policy A limits unused leave carryover to 5 days, while a legacy memo "
                    "conflicts by mentioning 10 days for contractors. Company revenue is missing."
                ),
                status=AnswerStatus.PARTIAL_ANSWER,
                citations=["EV-1"],
            ),
            provider="gemini",
            model="gemini/gemini-3.5-flash-lite",
            fallback_used=False,
            token_usage=TokenUsage(60, 20, 80),
            duration_ms=12,
        )

    monkeypatch.setattr(LiteLLMGateway, "ainvoke_structured", fake_partial)
    res_part = await client.post(
        "/api/v1/agents/run",
        headers=headers,
        json={"message": "Explain carryover conflicts and annual revenue."},
    )
    assert res_part.status_code == 200
    part_body = res_part.json()
    assert part_body["answer_status"] == "partial_answer"
    assert len(part_body["citations"]) == 1

    # 3. Document deleted / becomes unavailable during generation before citation validation
    factory = async_sessionmaker(bind=db_engine, class_=AsyncSession, expire_on_commit=False)

    async def fake_answer_then_delete_doc(
        _self: LiteLLMGateway,
        _messages: list[Any],
        *,
        schema: type[Any],
        **_kw: Any,
    ) -> StructuredCompletionResult:
        if schema.__name__ == "IntentClassification":
            return StructuredCompletionResult(
                parsed=IntentClassification(
                    intent=IntentType.KNOWLEDGE,
                    confidence=0.95,
                    reason="Leave carryover.",
                ),
                provider="gemini",
                model="gemini/gemini-3.5-flash-lite",
                fallback_used=False,
                token_usage=TokenUsage(10, 5, 15),
                duration_ms=5,
            )
        async with factory() as session:
            stmt = select(Document).where(Document.id == doc_id)
            row = (await session.execute(stmt)).scalar_one()
            await session.delete(row)
            await session.commit()
        return StructuredCompletionResult(
            parsed=KnowledgeGroundedOutput(
                answer="Carryover is 5 days.",
                status=AnswerStatus.ANSWERED,
                citations=["EV-1"],
            ),
            provider="gemini",
            model="gemini/gemini-3.5-flash-lite",
            fallback_used=False,
            token_usage=TokenUsage(45, 12, 57),
            duration_ms=10,
        )

    monkeypatch.setattr(LiteLLMGateway, "ainvoke_structured", fake_answer_then_delete_doc)
    res_del = await client.post(
        "/api/v1/agents/run",
        headers=headers,
        json={"message": "What is carryover?"},
    )
    assert res_del.status_code == 200
    del_body = res_del.json()
    assert del_body["answer_status"] == "insufficient_evidence"
    assert del_body["citations"] == []
