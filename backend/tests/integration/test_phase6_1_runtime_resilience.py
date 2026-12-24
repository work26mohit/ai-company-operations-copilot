"""Phase 6.1 integration tests for runtime timeout, fallback, lock release, and auth speed."""

from __future__ import annotations

import asyncio
import time
import uuid
from typing import Any

import pytest
from app.agents.schemas import IntentClassification, IntentType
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
from app.models.approval import ApprovalRequest
from app.models.business import Refund, SupportTicket
from app.models.user import User, UserRole
from app.repositories.conversation_repository import ConversationRepository
from httpx import AsyncClient
from langchain_core.messages import AIMessage
from litellm import exceptions as litellm_exceptions
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from tests.conftest import get_test_settings


def _override_settings(client: AsyncClient, **updates: Any) -> Settings:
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
        llm_request_timeout_seconds=45,
        llm_max_retries=2,
        llm_fallback_enabled=True,
        cookie_secure=False,
        backend_cors_origins=["http://localhost:5173"],
        **updates,
    )
    app = client._transport.app  # type: ignore[attr-defined]
    app.dependency_overrides[get_settings] = lambda: override
    return override


async def _create_employee_and_login(
    client: AsyncClient,
    db_engine: AsyncEngine,
    *,
    email: str,
) -> tuple[uuid.UUID, str]:
    factory = async_sessionmaker(bind=db_engine, class_=AsyncSession, expire_on_commit=False)
    uid = uuid.uuid4()
    async with factory() as session:
        session.add(
            User(
                id=uid,
                email=email,
                full_name="Resilience Employee",
                hashed_password=hash_password("StrongPass123!"),
                role=UserRole.EMPLOYEE,
                is_active=True,
            )
        )
        await session.commit()

    login_res = await client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": "StrongPass123!"},
    )
    assert login_res.status_code == 200
    return uid, str(login_res.json()["access_token"])


@pytest.mark.asyncio
async def test_primary_timeout_fallback_and_both_providers_unavailable_end_to_end(
    client: AsyncClient,
    db_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify agent run recovers via Groq fallback on Gemini timeout, or fails safely at 502."""
    _override_settings(client)
    _, emp_tok = await _create_employee_and_login(client, db_engine, email="fb-emp@example.com")
    conv_id = (
        await client.post(
            "/api/v1/conversations",
            headers={"Authorization": f"Bearer {emp_tok}"},
            json={"title": "Fallback Test"},
        )
    ).json()["id"]

    # 1. Gemini times out on chat & structured, Groq succeeds cleanly
    class _SplitRunnable:
        def __init__(self, model_id: str) -> None:
            self.model_id = model_id
            self.is_struct = False

        def bind_tools(self, _t: Any) -> _SplitRunnable:
            return self

        def with_structured_output(self, *_a: Any, **_k: Any) -> _SplitRunnable:
            self.is_struct = True
            return self

        async def ainvoke(self, _msgs: Any) -> Any:
            if "gemini" in self.model_id:
                raise litellm_exceptions.Timeout(
                    message="Gemini stalled", model=self.model_id, llm_provider="gemini"
                )
            if self.is_struct:
                return {
                    "raw": AIMessage(content="{}"),
                    "parsed": IntentClassification(
                        intent=IntentType.GENERAL, confidence=0.95, reason="fallback"
                    ),
                    "parsing_error": None,
                }
            return AIMessage(content="Hello from Groq fallback!")

    monkeypatch.setattr(
        LiteLLMGateway,
        "_build_chat_model",
        lambda self, *, model_id, **_kw: _SplitRunnable(model_id),
    )

    ok_res = await client.post(
        "/api/v1/agents/run",
        headers={"Authorization": f"Bearer {emp_tok}"},
        json={"conversation_id": conv_id, "message": "Hello"},
    )
    assert ok_res.status_code == 200
    body = ok_res.json()
    assert body["fallback_used"] is True
    assert body["actual_provider"] == "groq"
    assert "Groq fallback" in body["final_response"]

    # 2. Both providers fail -> controlled 502, no corrupted assistant turn appended
    class _AllFailRunnable(_SplitRunnable):
        async def ainvoke(self, _msgs: Any) -> Any:
            raise litellm_exceptions.ServiceUnavailableError(
                message="down", model=self.model_id, llm_provider="provider"
            )

    monkeypatch.setattr(asyncio, "sleep", lambda *_a, **_k: asyncio.sleep(0))
    monkeypatch.setattr(
        LiteLLMGateway,
        "_build_chat_model",
        lambda self, *, model_id, **_kw: _AllFailRunnable(model_id),
    )

    fail_res = await client.post(
        "/api/v1/agents/run",
        headers={"Authorization": f"Bearer {emp_tok}"},
        json={"conversation_id": conv_id, "message": "Are both down?"},
    )
    assert fail_res.status_code == 502

    detail = (
        await client.get(
            f"/api/v1/conversations/{conv_id}",
            headers={"Authorization": f"Bearer {emp_tok}"},
        )
    ).json()
    # Only the 2 messages from the successful fallback turn exist
    assert len(detail["messages"]) == 2


@pytest.mark.asyncio
async def test_conversation_recovery_redis_lock_release_and_no_mutation_after_timeout(
    client: AsyncClient,
    db_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Timeout releases Redis thread lock, blocks unapproved mutations, and allows clean retry."""
    settings = _override_settings(client, agent_max_execution_seconds=5)
    emp_id, emp_tok = await _create_employee_and_login(
        client, db_engine, email="recover-emp@example.com"
    )
    factory = async_sessionmaker(bind=db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        await seed_business_dataset(db=session, owner_user_id=emp_id)
        await session.commit()

    conv_id = (
        await client.post(
            "/api/v1/conversations",
            headers={"Authorization": f"Bearer {emp_tok}"},
            json={"title": "Post-Timeout Continuity"},
        )
    ).json()["id"]

    async with factory() as session:
        conv_row = await ConversationRepository(session).get_by_id_for_owner(
            conversation_id=uuid.UUID(conv_id), owner_user_id=emp_id
        )
        assert conv_row is not None
        thread_id = conv_row.thread_id

    async def _slow_struct(self: Any, *_a: Any, **_k: Any) -> StructuredCompletionResult:
        await asyncio.sleep(2.5)
        return StructuredCompletionResult(
            parsed=IntentClassification(
                intent=IntentType.OPERATIONS, confidence=0.9, reason="slow"
            ),
            provider="gemini",
            model="gemini/gemini-3.5-flash-lite",
            fallback_used=False,
            token_usage=TokenUsage(5, 5, 10),
            duration_ms=2500,
        )

    async def _slow_chat(self: Any, *_a: Any, **_k: Any) -> ChatCompletionResult:
        await asyncio.sleep(6.0)
        return ChatCompletionResult(
            message=AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "r1",
                        "name": "request_refund",
                        "args": {
                            "order_reference": "ORD-1001",
                            "amount": "20.00",
                            "reason": "Must not execute after timeout",
                        },
                    }
                ],
            ),
            provider="gemini",
            model="gemini/gemini-3.5-flash-lite",
            fallback_used=False,
            token_usage=TokenUsage(5, 5, 10),
            duration_ms=6000,
        )

    monkeypatch.setattr(LiteLLMGateway, "ainvoke_structured", _slow_struct)
    monkeypatch.setattr(LiteLLMGateway, "ainvoke_chat", _slow_chat)

    timed_out = await client.post(
        "/api/v1/agents/run",
        headers={"Authorization": f"Bearer {emp_tok}"},
        json={"conversation_id": conv_id, "message": "Refund $20 on ORD-1001"},
    )
    assert timed_out.status_code == 502

    redis_mgr = RedisManager(settings.redis_url)
    try:
        lock_val = await redis_mgr.client.get(f"lock:thread:{thread_id}")
        assert lock_val is None
    finally:
        await redis_mgr.close()

    async with factory() as session:
        req_cnt = int(
            (await session.execute(select(func.count()).select_from(ApprovalRequest))).scalar_one()
        )
        ref_cnt = int(
            (await session.execute(select(func.count()).select_from(Refund))).scalar_one()
        )
        tkt_cnt = int(
            (await session.execute(select(func.count()).select_from(SupportTicket))).scalar_one()
        )
        assert req_cnt == 0
        assert ref_cnt == 3  # Only seeded refunds exist
        assert tkt_cnt == 8  # Only seeded tickets exist

    # Next request on the SAME conversation succeeds cleanly!
    async def _fast_struct(self: Any, *_a: Any, **_k: Any) -> StructuredCompletionResult:
        return StructuredCompletionResult(
            parsed=IntentClassification(
                intent=IntentType.GENERAL, confidence=0.95, reason="recovered chat"
            ),
            provider="gemini",
            model="gemini/gemini-3.5-flash-lite",
            fallback_used=False,
            token_usage=TokenUsage(5, 5, 10),
            duration_ms=1,
        )

    async def _fast_chat(self: Any, *_a: Any, **_k: Any) -> ChatCompletionResult:
        return ChatCompletionResult(
            message=AIMessage(content="Recovered cleanly after timeout!"),
            provider="gemini",
            model="gemini/gemini-3.5-flash-lite",
            fallback_used=False,
            token_usage=TokenUsage(5, 5, 10),
            duration_ms=1,
        )

    monkeypatch.setattr(LiteLLMGateway, "ainvoke_structured", _fast_struct)
    monkeypatch.setattr(LiteLLMGateway, "ainvoke_chat", _fast_chat)

    recovered = await client.post(
        "/api/v1/agents/run",
        headers={"Authorization": f"Bearer {emp_tok}"},
        json={"conversation_id": conv_id, "message": "Hello again"},
    )
    assert recovered.status_code == 200
    assert "Recovered cleanly" in recovered.json()["final_response"]


@pytest.mark.asyncio
async def test_auth_login_remains_responsive_while_agent_provider_stalls(
    client: AsyncClient,
    db_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Confirm /auth/login stays sub-second while another user's agent call stalls."""
    _override_settings(client)
    _, emp_tok = await _create_employee_and_login(client, db_engine, email="stall-emp@example.com")
    await _create_employee_and_login(client, db_engine, email="login-fast@example.com")

    agent_finished_at = 0.0

    async def _stalled_struct(self: Any, *_a: Any, **_k: Any) -> StructuredCompletionResult:
        nonlocal agent_finished_at
        await asyncio.sleep(3.0)
        agent_finished_at = time.monotonic()
        return StructuredCompletionResult(
            parsed=IntentClassification(
                intent=IntentType.GENERAL, confidence=0.9, reason="concurrent chat"
            ),
            provider="gemini",
            model="gemini/gemini-3.5-flash-lite",
            fallback_used=False,
            token_usage=TokenUsage(5, 5, 10),
            duration_ms=3000,
        )

    async def _fast_chat(self: Any, *_a: Any, **_k: Any) -> ChatCompletionResult:
        return ChatCompletionResult(
            message=AIMessage(content="Done"),
            provider="gemini",
            model="gemini/gemini-3.5-flash-lite",
            fallback_used=False,
            token_usage=TokenUsage(5, 5, 10),
            duration_ms=5,
        )

    monkeypatch.setattr(LiteLLMGateway, "ainvoke_structured", _stalled_struct)
    monkeypatch.setattr(LiteLLMGateway, "ainvoke_chat", _fast_chat)

    async def _timed_login() -> tuple[int, float, float]:
        await asyncio.sleep(0.15)
        t0 = time.monotonic()
        r = await client.post(
            "/api/v1/auth/login",
            json={"email": "login-fast@example.com", "password": "StrongPass123!"},
        )
        t1 = time.monotonic()
        return r.status_code, (t1 - t0) * 1000, t1

    agent_task = asyncio.create_task(
        client.post(
            "/api/v1/agents/run",
            headers={"Authorization": f"Bearer {emp_tok}"},
            json={"message": "Hello during stall"},
        )
    )
    login_status, login_ms, login_finished_at = await _timed_login()
    agent_res = await agent_task

    assert login_status == 200
    assert login_ms < 2000.0
    assert login_finished_at < agent_finished_at
    assert agent_res.status_code == 200
