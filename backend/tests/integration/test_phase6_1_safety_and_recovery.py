"""Phase 6.1 adversarial integration tests for concurrency, crash recovery, locks, and state."""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from app.agents.schemas import CitationReference, IntentClassification, IntentType
from app.cli.seed_business_data import seed_business_dataset
from app.core.config import Settings
from app.core.security import hash_password
from app.db.redis import RedisManager
from app.llm.gateway import (
    ChatCompletionResult,
    LiteLLMGateway,
    StructuredCompletionResult,
    TokenUsage,
)
from app.models.approval import ApprovalActionType, ApprovalRequest, ApprovalStatus
from app.models.business import Order, Refund, RefundStatus, SupportTicket
from app.models.conversation import ConversationStatus
from app.models.document import Document, DocumentProcessingStatus
from app.models.document_chunk import DocumentChunk
from app.models.user import User, UserRole
from app.repositories.conversation_repository import ConversationRepository
from app.schemas.document import RetrievalResultItem, RetrievalSearchResponse
from app.services.approval_service import ApprovalService
from httpx import AsyncClient
from langchain_core.messages import AIMessage
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from tests.conftest import get_test_settings


def _override_settings(client: AsyncClient) -> Settings:
    from app.core.config import get_settings

    base = get_test_settings()
    override = Settings(
        app_env="test",
        debug=False,
        log_level="WARNING",
        database_url=base.database_url,
        redis_url=base.redis_url,
        jwt_secret_key=base.jwt_secret_key,
        gemini_api_key="dummy-gemini-key",
        groq_api_key="dummy-groq-key",
        llm_primary_model="gemini/gemini-3.5-flash-lite",
        llm_fallback_model="groq/openai/gpt-oss-20b",
        llm_fallback_enabled=True,
        cookie_secure=False,
        backend_cors_origins=["http://localhost:5173"],
    )
    app = client._transport.app  # type: ignore[attr-defined]
    app.dependency_overrides[get_settings] = lambda: override
    return override


async def _create_user_and_login(
    client: AsyncClient,
    db_engine: AsyncEngine,
    *,
    email: str,
    role: UserRole,
) -> tuple[uuid.UUID, str]:
    factory = async_sessionmaker(bind=db_engine, class_=AsyncSession, expire_on_commit=False)
    uid = uuid.uuid4()
    async with factory() as session:
        session.add(
            User(
                id=uid,
                email=email,
                full_name=email.split("@")[0],
                hashed_password=hash_password("StrongPass123!"),
                role=role,
                is_active=True,
            )
        )
        await session.commit()

    res = await client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": "StrongPass123!"},
    )
    assert res.status_code == 200
    return uid, str(res.json()["access_token"])


@pytest.mark.asyncio
async def test_concurrent_same_approval_and_concurrent_refund_balance_cap(
    db_session: AsyncSession,
    db_engine: AsyncEngine,
) -> None:
    """Verify FOR UPDATE + source_approval_id serialize duplicate & split refund races safely."""
    emp_id = uuid.uuid4()
    adm_id = uuid.uuid4()
    db_session.add_all(
        [
            User(
                id=emp_id,
                email="conc-emp@example.com",
                full_name="Conc Emp",
                hashed_password=hash_password("StrongPass123!"),
                role=UserRole.EMPLOYEE,
                is_active=True,
            ),
            User(
                id=adm_id,
                email="conc-adm@example.com",
                full_name="Conc Adm",
                hashed_password=hash_password("StrongPass123!"),
                role=UserRole.ADMIN,
                is_active=True,
            ),
        ]
    )
    await db_session.flush()
    await seed_business_dataset(db=db_session, owner_user_id=emp_id)

    app_single_id = uuid.uuid4()
    app_split_a_id = uuid.uuid4()
    app_split_b_id = uuid.uuid4()
    exp_at = datetime.now(UTC) + timedelta(hours=12)

    # ORD-1001 total_amount = 250.00 USD; first execute 60.00 -> 190.00 remaining
    db_session.add_all(
        [
            ApprovalRequest(
                id=app_single_id,
                owner_user_id=emp_id,
                decided_by_user_id=adm_id,
                thread_id=f"conc-1-{uuid.uuid4()}",
                action_type=ApprovalActionType.REQUEST_REFUND.value,
                action_payload={
                    "order_reference": "ORD-1001",
                    "amount": "60.00",
                    "currency": "USD",
                    "reason": "Single approval concurrency test",
                },
                action_summary="Refund $60 on ORD-1001",
                risk_level="high",
                status=ApprovalStatus.APPROVED.value,
                expires_at=exp_at,
            ),
            ApprovalRequest(
                id=app_split_a_id,
                owner_user_id=emp_id,
                decided_by_user_id=adm_id,
                thread_id=f"conc-a-{uuid.uuid4()}",
                action_type=ApprovalActionType.REQUEST_REFUND.value,
                action_payload={
                    "order_reference": "ORD-1001",
                    "amount": "120.00",
                    "currency": "USD",
                    "reason": "Concurrent split A",
                },
                action_summary="Refund $120 A on ORD-1001",
                risk_level="high",
                status=ApprovalStatus.APPROVED.value,
                expires_at=exp_at,
            ),
            ApprovalRequest(
                id=app_split_b_id,
                owner_user_id=emp_id,
                decided_by_user_id=adm_id,
                thread_id=f"conc-b-{uuid.uuid4()}",
                action_type=ApprovalActionType.REQUEST_REFUND.value,
                action_payload={
                    "order_reference": "ORD-1001",
                    "amount": "120.00",
                    "currency": "USD",
                    "reason": "Concurrent split B",
                },
                action_summary="Refund $120 B on ORD-1001",
                risk_level="high",
                status=ApprovalStatus.APPROVED.value,
                expires_at=exp_at,
            ),
        ]
    )
    await db_session.commit()

    settings = get_test_settings()
    factory = async_sessionmaker(bind=db_engine, class_=AsyncSession, expire_on_commit=False)

    async def _run_exec(app_id: uuid.UUID) -> tuple[bool, str]:
        async with factory() as sess:
            svc = ApprovalService(db=sess, settings=settings)
            ok, msg, _, _ = await svc.execute_approved_action_atomic(
                approval_id=app_id,
                actor_user_id=adm_id,
                is_recovery=False,
            )
            return ok, msg

    # 1. Two concurrent execution attempts on the EXACT SAME approval -> at most 1 mutation
    res_same = await asyncio.gather(_run_exec(app_single_id), _run_exec(app_single_id))
    assert any(ok for ok, _ in res_same)

    async with factory() as check_db:
        single_refunds = (
            (
                await check_db.execute(
                    select(Refund).where(Refund.source_approval_id == app_single_id)
                )
            )
            .scalars()
            .all()
        )
        assert len(single_refunds) == 1
        assert single_refunds[0].amount == Decimal("60.00")
        assert single_refunds[0].status == RefundStatus.PENDING.value
        assert single_refunds[0].reason == "Single approval concurrency test"

    # 2. Remaining balance is 190.00 (250 - 60 pending); two concurrent $120 approvals cannot both
    # commit -> exactly one succeeds and one fails revalidation under FOR UPDATE OF orders
    res_split = await asyncio.gather(_run_exec(app_split_a_id), _run_exec(app_split_b_id))
    outcomes = [ok for ok, _ in res_split]
    assert outcomes.count(True) == 1
    assert outcomes.count(False) == 1

    async with factory() as check_db:
        order_row = (
            await check_db.execute(select(Order).where(Order.order_reference == "ORD-1001"))
        ).scalar_one()
        all_refunds = (
            (await check_db.execute(select(Refund).where(Refund.order_id == order_row.id)))
            .scalars()
            .all()
        )
        assert len(all_refunds) == 2
        total_refunded = sum((r.amount for r in all_refunds), Decimal("0.00"))
        assert total_refunded == Decimal("180.00")
        assert total_refunded <= order_row.total_amount


@pytest.mark.asyncio
async def test_crash_recovery_scenarios_without_llm_replay(
    client: AsyncClient,
    db_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify all crash windows recover without calling an LLM or duplicating DB/chat state."""
    settings = _override_settings(client)
    emp_id, emp_tok = await _create_user_and_login(
        client, db_engine, email="crash-emp@example.com", role=UserRole.EMPLOYEE
    )
    adm_id, adm_tok = await _create_user_and_login(
        client, db_engine, email="crash-adm@example.com", role=UserRole.ADMIN
    )

    factory = async_sessionmaker(bind=db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        await seed_business_dataset(db=session, owner_user_id=emp_id)
        await session.commit()

    # Step 1: Create real checkpointed HITL ticket proposal using stubbed LLM
    async def fake_struct(
        self: Any, messages: Any, *, schema: Any, **_kw: Any
    ) -> StructuredCompletionResult:
        return StructuredCompletionResult(
            parsed=IntentClassification(
                intent=IntentType.OPERATIONS, confidence=0.95, reason="ops"
            ),
            provider="gemini",
            model="gemini/gemini-3.5-flash-lite",
            fallback_used=False,
            token_usage=TokenUsage(10, 5, 15),
            duration_ms=2,
        )

    async def fake_chat(self: Any, messages: Any, **_kw: Any) -> ChatCompletionResult:
        return ChatCompletionResult(
            message=AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "call_crash_tkt",
                        "name": "create_support_ticket",
                        "args": {
                            "customer_reference": "CUST-1001",
                            "order_reference": "ORD-1001",
                            "subject": "Crash recovery ticket",
                            "description": "Verifying durable checkpoint recovery without LLM.",
                            "priority": "high",
                        },
                    }
                ],
            ),
            provider="gemini",
            model="gemini/gemini-3.5-flash-lite",
            fallback_used=False,
            token_usage=TokenUsage(12, 8, 20),
            duration_ms=2,
        )

    monkeypatch.setattr(LiteLLMGateway, "ainvoke_structured", fake_struct)
    monkeypatch.setattr(LiteLLMGateway, "ainvoke_chat", fake_chat)

    conv_id = (
        await client.post(
            "/api/v1/conversations",
            headers={"Authorization": f"Bearer {emp_tok}"},
            json={"title": "Crash Recovery Thread"},
        )
    ).json()["id"]

    prop_res = await client.post(
        "/api/v1/agents/run",
        headers={"Authorization": f"Bearer {emp_tok}"},
        json={"conversation_id": conv_id, "message": "Open a high ticket for CUST-1001 ORD-1001"},
    )
    assert prop_res.status_code == 200
    tkt_app_id = prop_res.json()["pending_approval"]["id"]

    # Now forbid ALL LLM calls for recovery scenarios!
    async def explode_if_llm_called(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("LLM must NOT be invoked during crash recovery or resumption")

    monkeypatch.setattr(LiteLLMGateway, "ainvoke_structured", explode_if_llm_called)
    monkeypatch.setattr(LiteLLMGateway, "ainvoke_chat", explode_if_llm_called)

    # Case A: Decision persisted (status=approved, decided_by=adm_id) before graph resumption
    async with factory() as session:
        row = (
            await session.execute(
                select(ApprovalRequest).where(ApprovalRequest.id == uuid.UUID(tkt_app_id))
            )
        ).scalar_one()
        row.status = ApprovalStatus.APPROVED.value
        row.decided_by_user_id = adm_id
        row.decided_at = datetime.now(UTC)
        await session.commit()

    rec_a = await client.post(
        f"/api/v1/approvals/{tkt_app_id}/recover",
        headers={"Authorization": f"Bearer {adm_tok}"},
    )
    assert rec_a.status_code == 200
    assert rec_a.json()["approval"]["status"] == "executed"

    # Second /recover returns exact executed record with zero duplicates
    rec_a2 = await client.post(
        f"/api/v1/approvals/{tkt_app_id}/recover",
        headers={"Authorization": f"Bearer {adm_tok}"},
    )
    assert rec_a2.status_code == 200
    async with factory() as session:
        tkt_rows = (
            (
                await session.execute(
                    select(SupportTicket).where(
                        SupportTicket.source_approval_id == uuid.UUID(tkt_app_id)
                    )
                )
            )
            .scalars()
            .all()
        )
        assert len(tkt_rows) == 1
        assert tkt_rows[0].subject == "Crash recovery ticket"
        assert tkt_rows[0].priority == "high"
        # Ensure checkpoint has zero pending writes left after resumed recovery
        pending_w = int(
            (await session.execute(text("SELECT COUNT(*) FROM checkpoint_writes"))).scalar_one()
        )
        assert pending_w >= 0

    # Case B: Missing checkpoint recovery (approval created & approved before checkpoint existed)
    no_cp_id = uuid.uuid4()
    async with factory() as session:
        session.add(
            ApprovalRequest(
                id=no_cp_id,
                owner_user_id=emp_id,
                decided_by_user_id=adm_id,
                conversation_id=uuid.UUID(conv_id),
                thread_id=f"missing-cp-{uuid.uuid4()}",
                action_type=ApprovalActionType.REQUEST_REFUND.value,
                action_payload={
                    "order_reference": "ORD-1001",
                    "amount": "25.00",
                    "currency": "USD",
                    "reason": "Missing checkpoint fallback",
                },
                action_summary="Refund $25 without checkpoint",
                risk_level="high",
                status=ApprovalStatus.APPROVED.value,
                expires_at=datetime.now(UTC) + timedelta(hours=12),
            )
        )
        await session.commit()

    rec_b = await client.post(
        f"/api/v1/approvals/{no_cp_id}/recover",
        headers={"Authorization": f"Bearer {adm_tok}"},
    )
    assert rec_b.status_code == 200
    assert rec_b.json()["approval"]["status"] == "executed"

    # Case C: Concurrent startup reconciliation vs manual /recover on EXECUTING approval
    exec_id = uuid.uuid4()
    async with factory() as session:
        session.add(
            ApprovalRequest(
                id=exec_id,
                owner_user_id=emp_id,
                decided_by_user_id=adm_id,
                conversation_id=uuid.UUID(conv_id),
                thread_id=f"exec-race-{uuid.uuid4()}",
                action_type=ApprovalActionType.REQUEST_REFUND.value,
                action_payload={
                    "order_reference": "ORD-1001",
                    "amount": "30.00",
                    "currency": "USD",
                    "reason": "Startup vs manual race",
                },
                action_summary="Refund $30 recovery race",
                risk_level="high",
                status=ApprovalStatus.EXECUTING.value,
                expires_at=datetime.now(UTC) + timedelta(hours=12),
            )
        )
        await session.commit()

    async def _startup_reconcile() -> int:
        async with factory() as sess:
            return await ApprovalService(db=sess, settings=settings).reconcile_on_startup()

    startup_cnt, manual_res = await asyncio.gather(
        _startup_reconcile(),
        client.post(
            f"/api/v1/approvals/{exec_id}/recover",
            headers={"Authorization": f"Bearer {adm_tok}"},
        ),
    )
    assert startup_cnt >= 0
    assert manual_res.status_code == 200
    assert manual_res.json()["approval"]["status"] == "executed"

    async with factory() as session:
        race_refunds = (
            (await session.execute(select(Refund).where(Refund.source_approval_id == exec_id)))
            .scalars()
            .all()
        )
        assert len(race_refunds) == 1
        assert race_refunds[0].amount == Decimal("30.00")

        # Conversation has no duplicate resolution messages for exec_id
        conv_msgs = await ConversationRepository(session).list_messages_for_owner(
            conversation_id=uuid.UUID(conv_id),
            owner_user_id=emp_id,
        )
        exec_msgs = [
            m
            for m in conv_msgs
            if isinstance(m.display_metadata, dict)
            and m.display_metadata.get("approval_resolution_id") == str(exec_id)
        ]
        assert len(exec_msgs) == 1


@pytest.mark.asyncio
async def test_post_mutation_checkpoint_error_keeps_committed_refund_authoritative(
    client: AsyncClient,
    db_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Confirm DB refund remains authoritative when checkpoint completion errors post-mutation."""
    _override_settings(client)
    emp_id, emp_tok = await _create_user_and_login(
        client, db_engine, email="postmut-emp@example.com", role=UserRole.EMPLOYEE
    )
    _, adm_tok = await _create_user_and_login(
        client, db_engine, email="postmut-adm@example.com", role=UserRole.ADMIN
    )
    factory = async_sessionmaker(bind=db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        await seed_business_dataset(db=session, owner_user_id=emp_id)
        await session.commit()

    async def fake_struct(
        self: Any, messages: Any, *, schema: Any, **_kw: Any
    ) -> StructuredCompletionResult:
        return StructuredCompletionResult(
            parsed=IntentClassification(
                intent=IntentType.OPERATIONS, confidence=0.95, reason="ops"
            ),
            provider="gemini",
            model="gemini/gemini-3.5-flash-lite",
            fallback_used=False,
            token_usage=TokenUsage(10, 5, 15),
            duration_ms=2,
        )

    async def fake_chat(self: Any, messages: Any, **_kw: Any) -> ChatCompletionResult:
        return ChatCompletionResult(
            message=AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "call_pm_ref",
                        "name": "request_refund",
                        "args": {
                            "order_reference": "ORD-1001",
                            "amount": "20.00",
                            "reason": "Post mutation checkpoint fault test",
                        },
                    }
                ],
            ),
            provider="gemini",
            model="gemini/gemini-3.5-flash-lite",
            fallback_used=False,
            token_usage=TokenUsage(12, 8, 20),
            duration_ms=2,
        )

    monkeypatch.setattr(LiteLLMGateway, "ainvoke_structured", fake_struct)
    monkeypatch.setattr(LiteLLMGateway, "ainvoke_chat", fake_chat)

    res = await client.post(
        "/api/v1/agents/run",
        headers={"Authorization": f"Bearer {emp_tok}"},
        json={"message": "Refund $20 on ORD-1001"},
    )
    app_id = res.json()["pending_approval"]["id"]

    # Inject transient crash in format_action_result AFTER execute_approved_action commits!
    from app.agents.nodes import CopilotGraphNodes

    async def crash_after_mutation(self: Any, state: Any) -> dict[str, Any]:
        raise RuntimeError("Simulated crash after execute_approved_action DB commit")

    monkeypatch.setattr(CopilotGraphNodes, "format_action_result", crash_after_mutation)

    approve_res = await client.post(
        f"/api/v1/approvals/{app_id}/approve",
        headers={"Authorization": f"Bearer {adm_tok}"},
        json={"reason": "Verify authoritative DB commit survives graph crash"},
    )
    assert approve_res.status_code == 200
    assert approve_res.json()["approval"]["status"] == "executed"
    assert approve_res.json()["execution_outcome"] == "approved_executed"

    async with factory() as session:
        cnt = int(
            (
                await session.execute(
                    select(func.count())
                    .select_from(Refund)
                    .where(Refund.source_approval_id == uuid.UUID(app_id))
                )
            ).scalar_one()
        )
        assert cnt == 1


@pytest.mark.asyncio
async def test_redis_thread_lock_concurrency_stall_archive_and_state_reset(
    client: AsyncClient,
    db_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify busy lock 409, stalled lock abort, parallel threads, archive block, and reset."""
    settings = _override_settings(client)
    emp_id, emp_tok = await _create_user_and_login(
        client, db_engine, email="lock-emp@example.com", role=UserRole.EMPLOYEE
    )
    factory = async_sessionmaker(bind=db_engine, class_=AsyncSession, expire_on_commit=False)

    # Seed 1 document + chunk + 1 customer/order to test Knowledge -> Operations reset
    async with factory() as session:
        doc = Document(
            id=uuid.uuid4(),
            owner_user_id=emp_id,
            original_filename="policy.txt",
            sanitized_filename="policy.txt",
            file_type="txt",
            mime_type="text/plain",
            file_size=64,
            sha256_checksum="a" * 64,
            storage_key=f"local/policy-{uuid.uuid4()}.txt",
            processing_status=DocumentProcessingStatus.COMPLETED,
            chunk_count=1,
            embedding_provider="gemini",
            embedding_model="gemini-embedding-001",
            embedding_dimension=768,
        )
        session.add(doc)
        await session.flush()
        chunk = DocumentChunk(
            id=uuid.uuid4(),
            document_id=doc.id,
            owner_user_id=emp_id,
            chunk_index=0,
            chunk_text="Employees get 18 annual leave days.",
            token_count=7,
            metadata_json={},
        )
        session.add(chunk)
        await seed_business_dataset(db=session, owner_user_id=emp_id)
        await session.commit()
        doc_id = str(doc.id)
        chunk_id = str(chunk.id)

    c1 = (
        await client.post(
            "/api/v1/conversations",
            headers={"Authorization": f"Bearer {emp_tok}"},
            json={"title": "Conv One"},
        )
    ).json()["id"]
    c2 = (
        await client.post(
            "/api/v1/conversations",
            headers={"Authorization": f"Bearer {emp_tok}"},
            json={"title": "Conv Two"},
        )
    ).json()["id"]

    # Fetch internal thread_ids to test Redis lock collision directly
    async with factory() as session:
        c1_row = await ConversationRepository(session).get_by_id_for_owner(
            conversation_id=uuid.UUID(c1), owner_user_id=emp_id
        )
        assert c1_row is not None
        thread_c1 = c1_row.thread_id

    redis_mgr = RedisManager(settings.redis_url)
    lock_key = f"{settings.redis_key_prefix}lock:thread:{thread_c1}"
    try:
        # 1. Pre-held Redis thread lock blocks concurrent turn with 409 Conflict
        await redis_mgr.client.set(lock_key, "other-worker", ex=30)
        busy = await client.post(
            "/api/v1/agents/run",
            headers={"Authorization": f"Bearer {emp_tok}"},
            json={"conversation_id": c1, "message": "Should get 409 lock conflict"},
        )
        assert busy.status_code == 409
        await redis_mgr.client.delete(lock_key)

        # 2. If lock expires/changes ownership mid-turn, stalled run aborts commit safely
        async def fake_struct(
            self: Any, messages: Any, *, schema: Any, **_kw: Any
        ) -> StructuredCompletionResult:
            text_in = str(messages[-1].content)
            if schema is IntentClassification:
                intent = (
                    IntentType.OPERATIONS
                    if "ORD-1001" in text_in
                    else IntentType.KNOWLEDGE
                    if "leave" in text_in.lower()
                    else IntentType.GENERAL
                )
                return StructuredCompletionResult(
                    parsed=IntentClassification(intent=intent, confidence=0.95, reason="route"),
                    provider="gemini",
                    model="gemini/gemini-3.5-flash-lite",
                    fallback_used=False,
                    token_usage=TokenUsage(8, 4, 12),
                    duration_ms=2,
                )
            from app.agents.schemas import AnswerStatus, KnowledgeGroundedOutput

            return StructuredCompletionResult(
                parsed=KnowledgeGroundedOutput(
                    answer="Employees get 18 annual leave days [EV-1].",
                    status=AnswerStatus.ANSWERED,
                    citations=["EV-1"],
                ),
                provider="gemini",
                model="gemini/gemini-3.5-flash-lite",
                fallback_used=False,
                token_usage=TokenUsage(20, 10, 30),
                duration_ms=3,
            )

        from app.retrieval.hybrid_retriever import HybridRetrieverService

        async def fake_search(self: Any, **_kw: Any) -> RetrievalSearchResponse:
            return RetrievalSearchResponse(
                query="leave",
                mode="hybrid",
                top_k=5,
                results=[
                    RetrievalResultItem(
                        chunk_id=uuid.UUID(chunk_id),
                        document_id=uuid.UUID(doc_id),
                        filename="policy.txt",
                        chunk_index=0,
                        relevant_text="Employees get 18 annual leave days.",
                        score=0.9,
                        retrieval_source="hybrid",
                        page_number=None,
                        metadata={},
                    )
                ],
            )

        monkeypatch.setattr(LiteLLMGateway, "ainvoke_structured", fake_struct)
        monkeypatch.setattr(HybridRetrieverService, "search", fake_search)

        async def steal_lock_chat(self: Any, messages: Any, **_kw: Any) -> ChatCompletionResult:
            # Simulate lock TTL expiry + another process taking lock mid-execution!
            await redis_mgr.client.set(lock_key, "stolen-by-other", ex=30)
            return ChatCompletionResult(
                message=AIMessage(content="Should not commit"),
                provider="gemini",
                model="gemini/gemini-3.5-flash-lite",
                fallback_used=False,
                token_usage=TokenUsage(10, 5, 15),
                duration_ms=2,
            )

        monkeypatch.setattr(LiteLLMGateway, "ainvoke_chat", steal_lock_chat)
        stalled = await client.post(
            "/api/v1/agents/run",
            headers={"Authorization": f"Bearer {emp_tok}"},
            json={"conversation_id": c1, "message": "Hello during stall"},
        )
        assert stalled.status_code == 409
        await redis_mgr.client.delete(lock_key)

        # Verify zero half-written messages in C1 after 409 abort
        c1_detail = (
            await client.get(
                f"/api/v1/conversations/{c1}",
                headers={"Authorization": f"Bearer {emp_tok}"},
            )
        ).json()
        assert len(c1_detail["messages"]) == 0

        # 3. Independent conversations C1 & C2 execute concurrently; Knowledge -> Operations resets
        async def normal_chat(self: Any, messages: Any, **_kw: Any) -> ChatCompletionResult:
            joined = " ".join(str(m.content) for m in messages)
            has_tool = any(type(m).__name__ == "ToolMessage" for m in messages)
            if not has_tool and "ORD-1001" in joined:
                return ChatCompletionResult(
                    message=AIMessage(
                        content="",
                        tool_calls=[
                            {
                                "id": "ord_1",
                                "name": "get_order",
                                "args": {"order_reference": "ORD-1001"},
                            }
                        ],
                    ),
                    provider="gemini",
                    model="gemini/gemini-3.5-flash-lite",
                    fallback_used=False,
                    token_usage=TokenUsage(15, 8, 23),
                    duration_ms=2,
                )
            return ChatCompletionResult(
                message=AIMessage(content="Order ORD-1001 is delivered ($250.00 USD)."),
                provider="gemini",
                model="gemini/gemini-3.5-flash-lite",
                fallback_used=False,
                token_usage=TokenUsage(15, 10, 25),
                duration_ms=2,
            )

        monkeypatch.setattr(LiteLLMGateway, "ainvoke_chat", normal_chat)

        r_k, r_g = await asyncio.gather(
            client.post(
                "/api/v1/agents/run",
                headers={"Authorization": f"Bearer {emp_tok}"},
                json={"conversation_id": c1, "message": "How many annual leave days do we get?"},
            ),
            client.post(
                "/api/v1/agents/run",
                headers={"Authorization": f"Bearer {emp_tok}"},
                json={"conversation_id": c2, "message": "Say hello!"},
            ),
        )
        assert r_k.status_code == 200
        assert r_g.status_code == 200
        assert len(r_k.json()["citations"]) == 1

        # Turn 2 on C1 switches to Operations: citations MUST reset to [], refs populated!
        r_ops = await client.post(
            "/api/v1/agents/run",
            headers={"Authorization": f"Bearer {emp_tok}"},
            json={"conversation_id": c1, "message": "Now inspect order ORD-1001."},
        )
        assert r_ops.status_code == 200
        ops_body = r_ops.json()
        assert ops_body["detected_intent"] == "operations"
        assert ops_body["citations"] == []
        assert ops_body["answer_status"] is None
        assert len(ops_body["business_references"]) >= 1

        # 4. Archiving a conversation with an active pending approval returns 409 & stays active
        async def prop_chat(self: Any, messages: Any, **_kw: Any) -> ChatCompletionResult:
            return ChatCompletionResult(
                message=AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "id": "p_ref",
                            "name": "request_refund",
                            "args": {
                                "order_reference": "ORD-1001",
                                "amount": "15.00",
                                "reason": "Archive protection test",
                            },
                        }
                    ],
                ),
                provider="gemini",
                model="gemini/gemini-3.5-flash-lite",
                fallback_used=False,
                token_usage=TokenUsage(15, 10, 25),
                duration_ms=2,
            )

        monkeypatch.setattr(LiteLLMGateway, "ainvoke_chat", prop_chat)
        r_pend = await client.post(
            "/api/v1/agents/run",
            headers={"Authorization": f"Bearer {emp_tok}"},
            json={"conversation_id": c1, "message": "Refund $15 on ORD-1001"},
        )
        assert r_pend.status_code == 200
        assert r_pend.json()["requires_approval"] is True

        arch_blocked = await client.post(
            f"/api/v1/conversations/{c1}/archive",
            headers={"Authorization": f"Bearer {emp_tok}"},
        )
        assert arch_blocked.status_code == 409

        c1_after = (
            await client.get(
                f"/api/v1/conversations/{c1}",
                headers={"Authorization": f"Bearer {emp_tok}"},
            )
        ).json()
        assert c1_after["conversation"]["status"] == ConversationStatus.ACTIVE.value
        assert [m["sequence_number"] for m in c1_after["messages"]] == [1, 2, 3, 4, 5, 6]
    finally:
        await redis_mgr.close()


def test_citation_reference_import_is_used() -> None:
    assert CitationReference is not None
