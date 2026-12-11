"""Shared pytest fixtures for unit, integration, and security tests."""

import os
from collections.abc import AsyncIterator

os.environ.setdefault(
    "DATABASE_URL",
    "postgresql+psycopg://copilot:testpass@postgres:5432/copilot_test",
)
os.environ.setdefault("REDIS_URL", "redis://redis:6379/1")
os.environ.setdefault(
    "JWT_SECRET_KEY",
    "test-only-super-secret-jwt-key-minimum-32-chars-long",
)
os.environ.setdefault("APP_ENV", "test")

import pytest_asyncio  # noqa: E402
from app.core.config import Settings  # noqa: E402
from app.main import create_app  # noqa: E402
from httpx import ASGITransport, AsyncClient  # noqa: E402
from sqlalchemy import text  # noqa: E402
from sqlalchemy.ext.asyncio import (  # noqa: E402
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)


def get_test_settings() -> Settings:
    """Build test settings from environment without caching across test suites."""
    return Settings(
        app_env="test",
        debug=False,
        log_level="WARNING",
        database_url=os.environ.get(
            "TEST_DATABASE_URL",
            os.environ.get(
                "DATABASE_URL",
                "postgresql+psycopg://copilot:testpass@postgres:5432/copilot_test",
            ),
        ),
        redis_url=os.environ.get(
            "TEST_REDIS_URL",
            os.environ.get("REDIS_URL", "redis://redis:6379/1"),
        ),
        jwt_secret_key=os.environ.get(
            "JWT_SECRET_KEY",
            "test-only-super-secret-jwt-key-minimum-32-chars-long",
        ),
        jwt_access_token_expire_minutes=15,
        jwt_refresh_token_expire_days=7,
        cookie_secure=False,
        backend_cors_origins=["http://localhost:5173"],
    )


@pytest_asyncio.fixture
async def db_engine() -> AsyncIterator[AsyncEngine]:
    """Provide an async SQLAlchemy engine connected to the PostgreSQL test database."""
    settings = get_test_settings()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    yield engine
    await engine.dispose()


@pytest_asyncio.fixture
async def db_session(db_engine: AsyncEngine) -> AsyncIterator[AsyncSession]:
    """Provide an isolated database session and clean tables before each test."""
    factory = async_sessionmaker(bind=db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        await session.execute(
            text(
                "TRUNCATE TABLE tool_executions, agent_runs, document_chunks, documents, "
                "refresh_tokens, users RESTART IDENTITY CASCADE"
            )
        )
        await session.commit()
        yield session


@pytest_asyncio.fixture
async def client(db_engine: AsyncEngine) -> AsyncIterator[AsyncClient]:
    """Provide an HTTPX AsyncClient backed by the FastAPI app with clean DB state."""
    settings = get_test_settings()
    factory = async_sessionmaker(bind=db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        await session.execute(
            text(
                "TRUNCATE TABLE tool_executions, agent_runs, document_chunks, documents, "
                "refresh_tokens, users RESTART IDENTITY CASCADE"
            )
        )
        await session.commit()

    app = create_app(settings)
    # Override cached settings dependency so routes use test settings consistently.
    from app.core.config import get_settings

    app.dependency_overrides[get_settings] = lambda: settings

    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(
            transport=transport,
            base_url="http://localhost:5173",
        ) as async_client:
            yield async_client
