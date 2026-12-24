"""Shared pytest configuration and strictly isolated fixtures."""

import os
import shutil
import uuid
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest
import pytest_asyncio
from app.core.config import Settings, get_settings
from app.core.test_isolation import (
    assert_test_runtime_settings_isolated,
    cleanup_test_redis_namespace,
    require_isolated_test_data_dir,
    require_isolated_test_database_url,
    require_isolated_test_redis_namespace,
    require_isolated_test_redis_url,
    verify_connected_test_database,
)
from app.db.redis import RedisManager
from app.main import create_app
from app.retrieval.bm25_store import clear_bm25_index_cache
from app.retrieval.faiss_store import clear_faiss_index_cache
from app.workers.ingestion_tasks import clear_worker_session_cache
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

# Force deterministic test-safe env values that cannot collide with runtime secrets,
# while intentionally NEVER setting DATABASE_URL or REDIS_URL fallbacks.
os.environ["APP_ENV"] = "test"
os.environ["RATE_LIMIT_ENABLED"] = "false"

_TRUNCATE_APP_TABLES_SQL = text(
    "TRUNCATE TABLE llm_usage_events, evaluation_results, evaluation_runs, "
    "evaluation_cases, evaluation_datasets, "
    "security_events, research_sources, research_reports, "
    "approval_audit_logs, approval_requests, "
    "conversation_messages, conversations, "
    "refunds, support_tickets, payments, invoices, order_items, "
    "orders, customers, tool_executions, agent_runs, document_chunks, documents, "
    "refresh_tokens, users RESTART IDENTITY CASCADE"
)
_TRUNCATE_CHECKPOINTS_SQL = text(
    "DO $$ BEGIN "
    "IF to_regclass('public.checkpoints') IS NOT NULL THEN "
    "TRUNCATE TABLE checkpoint_writes, checkpoint_blobs, checkpoints CASCADE; "
    "END IF; END $$;"
)


def get_test_settings(*, data_dir: str | Path | None = None) -> Settings:
    """Build strictly isolated test settings; fail closed on missing or unsafe env targets."""
    test_db_url = require_isolated_test_database_url()
    test_redis_url, _ = require_isolated_test_redis_url()
    test_redis_ns = require_isolated_test_redis_namespace()
    test_data_dir = require_isolated_test_data_dir(data_dir)
    test_data_dir.mkdir(parents=True, exist_ok=True)

    settings = Settings(
        app_env="test",
        debug=False,
        log_level="WARNING",
        database_url=test_db_url,
        redis_url=test_redis_url,
        redis_key_prefix=test_redis_ns,
        celery_broker_url="memory://",
        celery_result_backend="cache+memory://",
        jwt_secret_key="test-secret-key-with-at-least-32-characters-long",
        backend_cors_origins=["http://localhost:5173"],
        data_dir=str(test_data_dir),
        embedding_provider="gemini",
        gemini_api_key="dummy-test-gemini-key",
        embedding_dimension=768,
        llm_primary_model="gemini/gemini-3.5-flash-lite",
        llm_fallback_model="groq/openai/gpt-oss-20b",
        llm_prewarm_on_startup=False,
        rate_limit_enabled=False,
        telemetry_persistence_enabled=True,
    )
    assert_test_runtime_settings_isolated(settings)
    return settings


@pytest.fixture(autouse=True)
def _isolate_caches_and_celery(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Prevent tests from leaking caches or publishing tasks to dev Celery workers."""
    import app.services.document_service as document_service

    enqueued_ingestions: list[tuple[uuid.UUID, bool]] = []
    enqueued_reindexes: list[uuid.UUID] = []

    def _noop_enqueue_ingestion(document_id: uuid.UUID, force_reprocess: bool = False) -> None:
        enqueued_ingestions.append((document_id, force_reprocess))

    def _noop_enqueue_reindex(owner_user_id: uuid.UUID) -> None:
        enqueued_reindexes.append(owner_user_id)

    monkeypatch.setattr(document_service, "default_enqueue_ingestion", _noop_enqueue_ingestion)
    monkeypatch.setattr(document_service, "default_enqueue_reindex", _noop_enqueue_reindex)
    get_settings.cache_clear()
    clear_faiss_index_cache()
    clear_bm25_index_cache()
    clear_worker_session_cache()
    yield
    get_settings.cache_clear()
    clear_faiss_index_cache()
    clear_bm25_index_cache()
    clear_worker_session_cache()


@pytest_asyncio.fixture
async def db_engine() -> AsyncIterator[AsyncEngine]:
    """Provide an async SQLAlchemy engine verified against the isolated test PostgreSQL DB."""
    settings = get_test_settings()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    try:
        await verify_connected_test_database(engine)
        yield engine
    finally:
        await engine.dispose()


@pytest_asyncio.fixture
async def db_session(db_engine: AsyncEngine) -> AsyncIterator[AsyncSession]:
    """Provide an isolated database session after verifying live DB identity before TRUNCATE."""
    factory = async_sessionmaker(bind=db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        conn = await session.connection()
        await verify_connected_test_database(conn)
        await session.execute(_TRUNCATE_APP_TABLES_SQL)
        await session.execute(_TRUNCATE_CHECKPOINTS_SQL)
        await session.commit()
        yield session


@pytest_asyncio.fixture
async def client(
    db_engine: AsyncEngine,
    tmp_path: Path,
) -> AsyncIterator[AsyncClient]:
    """Provide an HTTPX AsyncClient backed by FastAPI with isolated DB, Redis, and storage."""
    per_test_data_dir = (tmp_path / "copilot_test_data").resolve()
    settings = get_test_settings(data_dir=per_test_data_dir)
    factory = async_sessionmaker(bind=db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        conn = await session.connection()
        await verify_connected_test_database(conn)
        await session.execute(_TRUNCATE_APP_TABLES_SQL)
        await session.execute(_TRUNCATE_CHECKPOINTS_SQL)
        await session.commit()

    app = create_app(settings)
    app.dependency_overrides[get_settings] = lambda: settings

    redis_cleanup = RedisManager(settings.redis_url, timeout_seconds=5.0)
    try:
        await cleanup_test_redis_namespace(
            redis_cleanup.client,
            redis_url=settings.redis_url,
            namespace=settings.redis_key_prefix,
        )
        async with app.router.lifespan_context(app):
            await verify_connected_test_database(app.state.db_engine)
            transport = ASGITransport(app=app)
            async with AsyncClient(
                transport=transport,
                base_url="http://localhost:5173",
            ) as async_client:
                yield async_client
        await cleanup_test_redis_namespace(
            redis_cleanup.client,
            redis_url=settings.redis_url,
            namespace=settings.redis_key_prefix,
        )
    finally:
        await redis_cleanup.close()
        shutil.rmtree(per_test_data_dir, ignore_errors=True)
