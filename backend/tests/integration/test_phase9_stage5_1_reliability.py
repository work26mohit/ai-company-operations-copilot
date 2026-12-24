"""Stage 5.1 reliability tests: Argon2 upgrade, disconnect-safe refresh, capabilities, calc/lock."""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

import pytest
from app.agents.schemas import IntentClassification, IntentType
from app.core.config import Settings
from app.core.exceptions import AppError, AuthenticationError
from app.core.security import hash_password
from app.llm import gateway as gateway_module
from app.models.agent_run import AgentRun, AgentRunStatus
from app.models.user import User, UserRole
from app.services.agent_service import AgentExecutionService
from app.services.auth_service import AuthService
from argon2 import PasswordHasher
from httpx import AsyncClient
from langchain_core.messages import AIMessage
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from tests.conftest import get_test_settings


async def _create_employee(
    db_engine: AsyncEngine,
    *,
    email: str,
    hashed_password: str,
) -> User:
    factory = async_sessionmaker(bind=db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        user = User(
            id=uuid.uuid4(),
            email=email,
            full_name="Stage5.1 Employee",
            hashed_password=hashed_password,
            role=UserRole.EMPLOYEE,
            is_active=True,
        )
        session.add(user)
        await session.commit()
        return user


@pytest.mark.asyncio
async def test_login_upgrades_legacy_argon2_hash_and_disconnect_safe_refresh(
    client: AsyncClient,
    db_engine: AsyncEngine,
) -> None:
    """Verify legacy m=65536 hash upgrades on login and disconnected refresh does not revoke."""
    legacy_hash = PasswordHasher(time_cost=3, memory_cost=65536, parallelism=4).hash("Password123")
    email = f"s51-auth-{uuid.uuid4().hex[:8]}@example.com"
    user = await _create_employee(db_engine, email=email, hashed_password=legacy_hash)

    login_resp = await client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": "Password123"},
    )
    assert login_resp.status_code == 200
    refresh_cookie = client.cookies.get("copilot_refresh_token")
    csrf_cookie = client.cookies.get("copilot_csrf_token")
    assert refresh_cookie and csrf_cookie

    factory = async_sessionmaker(bind=db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        refetched = (await session.execute(select(User).where(User.id == user.id))).scalar_one()
        assert "m=19456,t=2,p=1" in refetched.hashed_password

        # Simulate browser disconnect before commit: token must remain valid & unrevoked
        svc = AuthService(session, get_test_settings())

        async def _disconnected() -> bool:
            return True

        with pytest.raises(AuthenticationError):
            await svc.refresh_session(refresh_cookie, is_disconnected=_disconnected)

    # Subsequent normal refresh using the same cookie succeeds (not falsely revoked)
    ok_refresh = await client.post(
        "/api/v1/auth/refresh",
        headers={"X-CSRF-Token": csrf_cookie},
    )
    assert ok_refresh.status_code == 200

    # Replaying the rotated old cookie still triggers reuse detection -> 401
    client.cookies.set("copilot_refresh_token", refresh_cookie)
    reuse_resp = await client.post(
        "/api/v1/auth/refresh",
        headers={"X-CSRF-Token": client.cookies.get("copilot_csrf_token") or csrf_cookie},
    )
    assert reuse_resp.status_code == 401


@pytest.mark.asyncio
async def test_capabilities_avoids_eager_retriever_init_and_calculator_releases_lock(
    client: AsyncClient,
    db_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify capabilities stay fast/lazy and 'Calculate 145 * 24' completes & cleans lock."""
    email = f"s51-agent-{uuid.uuid4().hex[:8]}@example.com"
    await _create_employee(db_engine, email=email, hashed_password=hash_password("Password123"))
    login_resp = await client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": "Password123"},
    )
    assert login_resp.status_code == 200
    headers = {"Authorization": f"Bearer {login_resp.json()['access_token']}"}

    # Ensure capabilities endpoint does not construct HybridRetrieverService eagerly
    import app.services.agent_service as agent_service_mod

    class _ExplodingRetriever:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            raise AssertionError("HybridRetrieverService should not initialize on /capabilities")

    monkeypatch.setattr(agent_service_mod, "HybridRetrieverService", _ExplodingRetriever)
    caps_resp = await client.get("/api/v1/agents/capabilities", headers=headers)
    assert caps_resp.status_code == 200
    assert caps_resp.json()["primary_configured"] is True
    monkeypatch.undo()

    # Create conversation + run mocked 'Calculate 145 * 24' using deterministic calculator tool
    conv_resp = await client.post("/api/v1/conversations", headers=headers, json={"title": "Math"})
    assert conv_resp.status_code == 201
    conv_id = conv_resp.json()["id"]

    monkeypatch.setattr(gateway_module, "_load_litellm", lambda: object())
    monkeypatch.setattr(gateway_module, "check_model_capabilities", lambda *a, **kw: True)
    monkeypatch.setattr(gateway_module, "resolve_api_key_for_model", lambda *a, **kw: "mock-key")

    class _FakeRunnable:
        def __init__(self, *, structured: bool) -> None:
            self._structured = structured

        def bind_tools(self, _tools: Any) -> _FakeRunnable:
            return self

        async def ainvoke(self, *args: Any, **kwargs: Any) -> Any:
            if self._structured:
                return IntentClassification(
                    intent=IntentType.GENERAL, confidence=0.98, reason="arithmetic"
                )
            messages = args[0] if args else []
            if any(getattr(m, "type", None) == "tool" for m in messages):
                return AIMessage(content="145 * 24 equals 3480.")
            return AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "call-calc-1",
                        "name": "calculate",
                        "args": {"operation": "multiply", "a": 145, "b": 24},
                        "type": "tool_call",
                    }
                ],
            )

    class _FakeChatModel:
        def with_structured_output(self, *_args: Any, **_kwargs: Any) -> _FakeRunnable:
            return _FakeRunnable(structured=True)

        def bind_tools(self, _tools: Any) -> _FakeRunnable:
            return _FakeRunnable(structured=False)

        async def ainvoke(self, *_args: Any, **_kwargs: Any) -> AIMessage:
            return AIMessage(content="145 * 24 equals 3480.")

    monkeypatch.setattr(
        gateway_module.LiteLLMGateway,
        "_build_chat_model",
        lambda self, **kwargs: _FakeChatModel(),
    )

    run_resp = await client.post(
        "/api/v1/agents/run",
        headers=headers,
        json={"message": "Calculate 145 * 24", "conversation_id": conv_id},
    )
    assert run_resp.status_code == 200
    body = run_resp.json()
    assert "3480" in body["final_response"]
    assert body["tool_executions"][0]["tool_name"] == "calculate"
    assert body["tool_executions"][0]["status"] == "completed"

    # Lock must be released so an immediate second turn or timeout recovery succeeds
    settings: Settings = get_test_settings()
    settings.agent_max_execution_seconds = 5

    class _SlowChat:
        def with_structured_output(self, *_args: Any, **_kwargs: Any) -> _SlowChat:
            return self

        def bind_tools(self, _tools: Any) -> _SlowChat:
            return self

        async def ainvoke(self, *_args: Any, **_kwargs: Any) -> Any:
            await asyncio.sleep(10)
            return AIMessage(content="late")

    monkeypatch.setattr(
        gateway_module.LiteLLMGateway,
        "_build_chat_model",
        lambda self, **kwargs: _SlowChat(),
    )
    factory = async_sessionmaker(bind=db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        user_obj = (
            await session.execute(select(User).where(User.email == email))
        ).scalar_one()
        svc = AgentExecutionService(db=session, settings=settings)
        with pytest.raises(AppError):
            await svc.run_agent(
                user=user_obj,
                payload=type(
                    "_P",
                    (),
                    {"message": "timeout check", "conversation_id": uuid.UUID(conv_id)},
                )(),
            )
        runs = (
            await session.execute(
                select(AgentRun)
                .where(AgentRun.owner_user_id == user_obj.id)
                .order_by(AgentRun.created_at.desc())
            )
        ).scalars().all()
        assert runs[0].execution_status == AgentRunStatus.TIMED_OUT.value
