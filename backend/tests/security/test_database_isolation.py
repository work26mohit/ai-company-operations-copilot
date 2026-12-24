"""Regression tests enforcing fail-closed database, role, Redis, storage, and Celery isolation."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlparse

import psycopg
import pytest
from app.core.config import Settings
from app.core.test_isolation import (
    TestIsolationError,
    assert_safe_celery_test_config,
    assert_test_runtime_settings_isolated,
    cleanup_test_redis_namespace,
    require_isolated_test_data_dir,
    require_isolated_test_database_url,
    require_isolated_test_redis_namespace,
    require_isolated_test_redis_url,
    verify_connected_test_database,
)
from app.main import create_app
from sqlalchemy import text
from tests.conftest import get_test_settings


def _valid_isolated_env(tmp_path: Path) -> dict[str, str]:
    return {
        "TEST_DATABASE_URL": "postgresql+psycopg://copilot_test_runner:testpw@postgres:5432/copilot_test",
        "TEST_REDIS_URL": "redis://redis:6379/1",
        "TEST_REDIS_NAMESPACE": "copilot_test:",
        "TEST_DATA_DIR": str(tmp_path / "isolated_data"),
        "DATABASE_URL": "postgresql+psycopg://copilot:devpw@postgres:5432/copilot_db",
        "REDIS_URL": "redis://redis:6379/0",
        "DATA_DIR": "/app/data",
    }


def test_missing_test_database_url_does_not_fall_back_to_database_url(tmp_path: Path) -> None:
    env = _valid_isolated_env(tmp_path)
    env.pop("TEST_DATABASE_URL")
    with pytest.raises(TestIsolationError, match="TEST_DATABASE_URL is required"):
        require_isolated_test_database_url(env)


def test_missing_test_redis_url_does_not_fall_back_to_redis_url(tmp_path: Path) -> None:
    env = _valid_isolated_env(tmp_path)
    env.pop("TEST_REDIS_URL")
    with pytest.raises(TestIsolationError, match="TEST_REDIS_URL is required"):
        require_isolated_test_redis_url(env)


@pytest.mark.parametrize(
    "bad_db",
    ["copilot_db", "postgres", "template0", "template1", "other_test", "copilot_prod"],
)
def test_forbidden_and_unexpected_database_names_rejected(tmp_path: Path, bad_db: str) -> None:
    env = _valid_isolated_env(tmp_path)
    env["TEST_DATABASE_URL"] = (
        f"postgresql+psycopg://copilot_test_runner:testpw@postgres:5432/{bad_db}"
    )
    with pytest.raises(TestIsolationError):
        require_isolated_test_database_url(env)


def test_dev_role_in_test_database_url_rejected(tmp_path: Path) -> None:
    env = _valid_isolated_env(tmp_path)
    env["TEST_DATABASE_URL"] = "postgresql+psycopg://copilot:devpw@postgres:5432/copilot_test"
    with pytest.raises(TestIsolationError):
        require_isolated_test_database_url(env)


@pytest.mark.asyncio
async def test_connected_database_and_privilege_mismatch_rejected() -> None:
    class _FakeResult:
        def __init__(self, row: tuple[Any, ...]) -> None:
            self._row = row

        def fetchone(self) -> tuple[Any, ...]:
            return self._row

    class _FakeConn:
        def __init__(self, row: tuple[Any, ...]) -> None:
            self._row = row

        async def execute(self, _sql: Any) -> _FakeResult:
            return _FakeResult(self._row)

    # Wrong live database despite matching URL string
    with pytest.raises(TestIsolationError, match="database mismatch"):
        await verify_connected_test_database(
            _FakeConn(("copilot_db", "copilot_test_runner", False, False, False, False))  # type: ignore[arg-type]
        )

    # Wrong live role (development superuser)
    with pytest.raises(TestIsolationError, match="role mismatch"):
        await verify_connected_test_database(
            _FakeConn(("copilot_test", "copilot", True, True, True, True))  # type: ignore[arg-type]
        )

    # Superuser / createdb flag set on test role
    with pytest.raises(TestIsolationError, match="elevated privileges"):
        await verify_connected_test_database(
            _FakeConn(("copilot_test", "copilot_test_runner", True, False, False, False))  # type: ignore[arg-type]
        )


def test_live_test_role_cannot_connect_to_development_database() -> None:
    settings = get_test_settings()
    parsed = urlparse(settings.checkpoint_database_url)
    assert parsed.username == "copilot_test_runner"
    assert parsed.path.lstrip("/") == "copilot_test"

    # Dedicated test role must have zero superuser/createdb/createrole/inherit privileges
    with psycopg.connect(settings.checkpoint_database_url) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT current_database(), current_user, rolsuper, "
                "rolcreatedb, rolcreaterole, rolinherit "
                "FROM pg_roles WHERE rolname = current_user"
            )
            row = cur.fetchone()
            assert row == ("copilot_test", "copilot_test_runner", False, False, False, False)

    # PostgreSQL itself must deny connection from test role to copilot_db and postgres
    for forbidden in ("copilot_db", "postgres", "template1"):
        forbidden_uri = settings.checkpoint_database_url.rsplit("/", 1)[0] + f"/{forbidden}"
        with pytest.raises(psycopg.OperationalError):
            psycopg.connect(forbidden_uri).close()


@pytest.mark.parametrize(
    "bad_redis",
    ["redis://redis:6379/0", "redis://redis:6379", "redis://redis:6379/"],
)
def test_redis_db_zero_and_missing_index_rejected(tmp_path: Path, bad_redis: str) -> None:
    env = _valid_isolated_env(tmp_path)
    env["TEST_REDIS_URL"] = bad_redis
    with pytest.raises(TestIsolationError):
        require_isolated_test_redis_url(env)


@pytest.mark.parametrize(
    "bad_ns",
    ["", "dev:", "copilot:", "prod:", "copilot_test", "test *", "bad:ns"],
)
def test_development_and_invalid_redis_namespaces_rejected(tmp_path: Path, bad_ns: str) -> None:
    env = _valid_isolated_env(tmp_path)
    env["TEST_REDIS_NAMESPACE"] = bad_ns
    with pytest.raises(TestIsolationError):
        require_isolated_test_redis_namespace(env)


@pytest.mark.asyncio
async def test_cleanup_redis_namespace_rejects_db_zero_and_deletes_only_prefix() -> None:
    deleted_batches: list[tuple[Any, ...]] = []

    class _FakeRedis:
        async def scan_iter(self, *, match: str, count: int) -> Any:
            _ = count
            assert match == "copilot_test:*"
            for k in ("copilot_test:rl:a", "copilot_test:lock:b"):
                yield k

        async def delete(self, *keys: Any) -> int:
            deleted_batches.append(keys)
            return len(keys)

    with pytest.raises(TestIsolationError):
        await cleanup_test_redis_namespace(
            _FakeRedis(),  # type: ignore[arg-type]
            redis_url="redis://redis:6379/0",
            namespace="copilot_test:",
        )

    removed = await cleanup_test_redis_namespace(
        _FakeRedis(),  # type: ignore[arg-type]
        redis_url="redis://redis:6379/1",
        namespace="copilot_test:",
    )
    assert removed == 2
    assert deleted_batches == [("copilot_test:rl:a", "copilot_test:lock:b")]


@pytest.mark.parametrize(
    "bad_path",
    [
        "/app/data",
        "/app/data/uploads",
        "/app/data/faiss",
        "/app/data/bm25",
        "./data",
    ],
)
def test_development_upload_and_vector_directories_rejected(tmp_path: Path, bad_path: str) -> None:
    env = _valid_isolated_env(tmp_path)
    with pytest.raises(TestIsolationError):
        require_isolated_test_data_dir(bad_path, env=env)


def test_development_checkpoint_db_rejected_on_test_app_creation(tmp_path: Path) -> None:
    unsafe_settings = Settings(
        app_env="test",
        database_url="postgresql+psycopg://copilot:devpw@postgres:5432/copilot_db",
        redis_url="redis://redis:6379/1",
        redis_key_prefix="copilot_test:",
        celery_broker_url="memory://",
        celery_result_backend="cache+memory://",
        jwt_secret_key="test-secret-key-with-at-least-32-characters-long",
        data_dir=str(tmp_path / "isolated"),
    )
    with pytest.raises(TestIsolationError):
        assert_test_runtime_settings_isolated(unsafe_settings)
    with pytest.raises(TestIsolationError):
        create_app(unsafe_settings)


def test_unsafe_celery_configuration_rejected(tmp_path: Path) -> None:
    with pytest.raises(TestIsolationError):
        assert_safe_celery_test_config(
            broker_url="redis://redis:6379/0",
            result_backend="redis://redis:6379/1",
            data_dir=tmp_path / "isolated",
            database_url="postgresql+psycopg://copilot_test_runner:pw@postgres:5432/copilot_test",
        )
    with pytest.raises(TestIsolationError):
        assert_safe_celery_test_config(
            broker_url="memory://",
            result_backend="cache+memory://",
            data_dir="/app/data",
            database_url="postgresql+psycopg://copilot_test_runner:pw@postgres:5432/copilot_test",
        )
    with pytest.raises(TestIsolationError):
        assert_safe_celery_test_config(
            broker_url="memory://",
            result_backend="cache+memory://",
            data_dir=tmp_path / "isolated",
            database_url="postgresql+psycopg://copilot:pw@postgres:5432/copilot_db",
        )


@pytest.mark.asyncio
async def test_destructive_fixture_aborts_before_executing_truncate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import tests.conftest as conf

    executed_sql: list[str] = []

    class _SpyResult:
        def fetchone(self) -> tuple[Any, ...]:
            return ("copilot_db", "copilot", True, True, True, True)

    class _SpyConn:
        async def execute(self, stmt: Any) -> _SpyResult:
            executed_sql.append(str(stmt))
            return _SpyResult()

    class _SpySession:
        def __init__(self) -> None:
            self.conn = _SpyConn()

        async def connection(self) -> _SpyConn:
            return self.conn

        async def execute(self, stmt: Any) -> _SpyResult:
            executed_sql.append(str(stmt))
            return _SpyResult()

        async def commit(self) -> None:
            executed_sql.append("COMMIT")

    class _SpyFactoryCtx:
        async def __aenter__(self) -> _SpySession:
            return _SpySession()

        async def __aexit__(self, *_a: Any) -> None:
            return None

    monkeypatch.setattr(conf, "async_sessionmaker", lambda **_kw: (lambda: _SpyFactoryCtx()))

    gen = conf.db_session.__wrapped__(SimpleNamespace())  # type: ignore[attr-defined]
    with pytest.raises(TestIsolationError, match="database mismatch"):
        await gen.__anext__()

    # Must run ONLY the SELECT current_database() check and NEVER reach TRUNCATE
    assert len(executed_sql) == 1
    assert "current_database()" in executed_sql[0]
    assert not any("TRUNCATE" in sql_str.upper() for sql_str in executed_sql)
    # Also ensure real TRUNCATE constant wasn't executed
    assert str(text("TRUNCATE")).upper() not in " ".join(executed_sql).upper()
