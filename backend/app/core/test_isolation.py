"""Fail-closed test isolation guards for database, role, Redis, storage, and Celery."""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.engine.url import URL, make_url
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

if TYPE_CHECKING:
    from redis.asyncio import Redis as AsyncRedis

    from app.core.config import Settings


class TestIsolationError(RuntimeError):
    """Raised when automated tests or test configuration risk touching non-test resources."""


DEFAULT_EXPECTED_TEST_DATABASE = "copilot_test"
DEFAULT_EXPECTED_TEST_ROLE = "copilot_test_runner"
FORBIDDEN_TEST_DATABASES = frozenset({"copilot_db", "postgres", "template0", "template1"})
FORBIDDEN_TEST_DB_ROLES = frozenset({"copilot", "postgres"})
FORBIDDEN_REDIS_NAMESPACES = frozenset({"", "dev", "dev:", "prod", "prod:", "copilot", "copilot:"})

_PG_ROLE_CHECK_SQL = text(
    """
    SELECT
        current_database() AS db_name,
        current_user AS role_name,
        r.rolsuper AS is_super,
        r.rolcreatedb AS can_createdb,
        r.rolcreaterole AS can_createrole,
        r.rolinherit AS can_inherit
    FROM pg_roles r
    WHERE r.rolname = current_user
    """
)


def _parse_sqlalchemy_url(raw_url: str, *, label: str) -> URL:
    cleaned = raw_url.strip()
    if not cleaned:
        raise TestIsolationError(f"{label} must be a non-empty PostgreSQL URL.")
    try:
        parsed = make_url(cleaned)
    except Exception as exc:
        raise TestIsolationError(f"{label} is not a valid SQLAlchemy database URL.") from exc
    if not parsed.drivername.startswith("postgresql"):
        raise TestIsolationError(f"{label} must use a PostgreSQL driver.")
    return parsed


def _assert_safe_pg_target(
    parsed: URL,
    *,
    label: str,
    expected_db: str = DEFAULT_EXPECTED_TEST_DATABASE,
    expected_role: str | None = DEFAULT_EXPECTED_TEST_ROLE,
) -> None:
    db_name = (parsed.database or "").strip()
    if not db_name:
        raise TestIsolationError(f"{label} must specify an explicit database name.")
    if db_name in FORBIDDEN_TEST_DATABASES:
        raise TestIsolationError(
            f"{label} targets forbidden non-test database '{db_name}'."
        )
    if db_name != expected_db:
        raise TestIsolationError(
            f"{label} must target '{expected_db}', got '{db_name}'."
        )

    role_name = (parsed.username or "").strip()
    if not role_name:
        raise TestIsolationError(f"{label} must specify an explicit dedicated PostgreSQL role.")
    if role_name in FORBIDDEN_TEST_DB_ROLES:
        raise TestIsolationError(
            f"{label} cannot use development/admin role '{role_name}'."
        )
    if expected_role and role_name != expected_role:
        raise TestIsolationError(
            f"{label} must authenticate as dedicated test role '{expected_role}', "
            f"got '{role_name}'."
        )


def require_isolated_test_database_url(
    env: Mapping[str, str] | None = None,
    *,
    expected_db: str | None = None,
    expected_role: str | None = None,
) -> str:
    """Require explicit TEST_DATABASE_URL without falling back to DATABASE_URL."""
    source = os.environ if env is None else env
    raw_test_url = (source.get("TEST_DATABASE_URL") or "").strip()
    if not raw_test_url:
        raise TestIsolationError(
            "TEST_DATABASE_URL is required for database-dependent tests "
            "(fallback to DATABASE_URL is forbidden)."
        )

    resolved_expected_db = (
        expected_db
        if expected_db is not None
        else (source.get("TEST_EXPECTED_DATABASE") or DEFAULT_EXPECTED_TEST_DATABASE).strip()
    )
    resolved_expected_role = (
        expected_role
        if expected_role is not None
        else (source.get("TEST_EXPECTED_DB_ROLE") or DEFAULT_EXPECTED_TEST_ROLE).strip()
    )

    parsed_test = _parse_sqlalchemy_url(raw_test_url, label="TEST_DATABASE_URL")
    _assert_safe_pg_target(
        parsed_test,
        label="TEST_DATABASE_URL",
        expected_db=resolved_expected_db,
        expected_role=resolved_expected_role,
    )

    # Cross-check against DATABASE_URL when present in env so an aliased dev target is rejected.
    raw_dev_url = (source.get("DATABASE_URL") or "").strip()
    if raw_dev_url:
        try:
            parsed_dev = make_url(raw_dev_url)
        except Exception:
            parsed_dev = None
        if parsed_dev is not None:
            same_host_port = (parsed_test.host or "localhost") == (
                parsed_dev.host or "localhost"
            ) and (parsed_test.port or 5432) == (parsed_dev.port or 5432)
            if same_host_port and parsed_test.database == parsed_dev.database:
                raise TestIsolationError(
                    "TEST_DATABASE_URL resolves to the same database as DATABASE_URL."
                )
            if parsed_test.username == parsed_dev.username:
                raise TestIsolationError(
                    "TEST_DATABASE_URL cannot reuse the development database role "
                    "from DATABASE_URL."
                )

    return raw_test_url


def require_isolated_test_redis_url(env: Mapping[str, str] | None = None) -> tuple[str, int]:
    """Require explicit TEST_REDIS_URL on a non-zero DB index (never fall back to REDIS_URL)."""
    source = os.environ if env is None else env
    raw_test_redis = (source.get("TEST_REDIS_URL") or "").strip()
    if not raw_test_redis:
        raise TestIsolationError(
            "TEST_REDIS_URL is required for Redis-dependent tests "
            "(fallback to REDIS_URL is forbidden)."
        )

    db_index = validate_test_redis_url_value(raw_test_redis)

    raw_dev_redis = (source.get("REDIS_URL") or "").strip()
    if raw_dev_redis:
        try:
            dev_parts = urlsplit(raw_dev_redis)
            test_parts = urlsplit(raw_test_redis)
            dev_db_raw = dev_parts.path.lstrip("/") or "0"
            dev_db = int(dev_db_raw) if dev_db_raw.isdigit() else 0
            if (
                (test_parts.hostname or "localhost") == (dev_parts.hostname or "localhost")
                and (test_parts.port or 6379) == (dev_parts.port or 6379)
                and db_index == dev_db
            ):
                raise TestIsolationError(
                    "TEST_REDIS_URL resolves to the exact same Redis database as REDIS_URL."
                )
        except TestIsolationError:
            raise
        except Exception:
            dev_parts = None  # Invalid dev REDIS_URL does not bypass TEST_REDIS_URL checks above.

    return raw_test_redis, db_index


def validate_test_redis_url_value(raw_redis_url: str) -> int:
    """Validate a Redis URL string targets a non-zero test database."""
    cleaned = raw_redis_url.strip()
    if not cleaned:
        raise TestIsolationError("Test Redis URL must be non-empty.")
    parts = urlsplit(cleaned)
    if parts.scheme not in {"redis", "rediss"}:
        raise TestIsolationError(f"Unsupported Redis URL scheme: '{parts.scheme}'.")
    db_segment = parts.path.lstrip("/")
    if not db_segment or not db_segment.isdigit():
        raise TestIsolationError(
            "Test Redis URL must specify an explicit numeric DB index > 0 (e.g. '/1')."
        )
    db_index = int(db_segment)
    if db_index <= 0:
        raise TestIsolationError(
            "Redis DB 0 is reserved for development/runtime and is forbidden for tests."
        )
    return db_index


def require_isolated_test_redis_namespace(env: Mapping[str, str] | None = None) -> str:
    """Require an explicit non-empty test Redis key prefix namespace."""
    source = os.environ if env is None else env
    raw_ns = (source.get("TEST_REDIS_NAMESPACE") or "").strip()
    return validate_test_redis_namespace_value(raw_ns)


def validate_test_redis_namespace_value(namespace: str) -> str:
    """Validate Redis key namespace belongs strictly to tests."""
    cleaned = namespace.strip()
    if not cleaned or cleaned.lower() in FORBIDDEN_REDIS_NAMESPACES:
        raise TestIsolationError(
            "TEST_REDIS_NAMESPACE must be explicitly set to a dedicated test prefix "
            "(for example 'copilot_test:')."
        )
    if any(ch in cleaned for ch in ("*", "?", " ", "\t", "\n", "\r")):
        raise TestIsolationError(
            "TEST_REDIS_NAMESPACE contains invalid wildcard or whitespace characters."
        )
    if not cleaned.endswith(":"):
        raise TestIsolationError("TEST_REDIS_NAMESPACE must end with ':' (e.g. 'copilot_test:').")
    if not (
        cleaned.startswith("copilot_test:")
        or cleaned.startswith("test:")
        or cleaned.startswith("test_")
    ):
        raise TestIsolationError(
            "TEST_REDIS_NAMESPACE must start with 'copilot_test:', 'test:', or 'test_'."
        )
    return cleaned


def require_isolated_test_data_dir(
    candidate: str | Path | None = None,
    *,
    env: Mapping[str, str] | None = None,
    forbidden_dirs: tuple[str | Path, ...] = ("/app/data", "./data", "data"),
) -> Path:
    """Ensure test uploads, FAISS indexes, and BM25 stores never target development storage."""
    source = os.environ if env is None else env
    raw_path = candidate if candidate is not None else (source.get("TEST_DATA_DIR") or "").strip()
    if not raw_path:
        raise TestIsolationError(
            "Test storage directory is unconfigured; provide TEST_DATA_DIR or a temp directory."
        )

    resolved = Path(raw_path).resolve()
    forbidden_roots: list[Path] = []
    for item in forbidden_dirs:
        try:
            forbidden_roots.append(Path(item).resolve())
        except OSError:
            forbidden_roots.append(Path(item))
    env_dev_data = (source.get("DATA_DIR") or "").strip()
    if env_dev_data:
        forbidden_roots.append(Path(env_dev_data).resolve())

    for root in forbidden_roots:
        if resolved == root or root in resolved.parents:
            raise TestIsolationError(
                f"Test storage path '{resolved}' overlaps forbidden dev directory '{root}'."
            )
    return resolved


def assert_safe_celery_test_config(
    *,
    broker_url: str | None,
    result_backend: str | None,
    data_dir: str | Path | None,
    database_url: str | None,
    expected_db: str = DEFAULT_EXPECTED_TEST_DATABASE,
    expected_role: str = DEFAULT_EXPECTED_TEST_ROLE,
) -> None:
    """Reject Celery worker/broker/backend configurations targeting dev queues or data."""
    targets = (("celery_broker_url", broker_url), ("celery_result_backend", result_backend))
    for label, url_val in targets:
        cleaned = (url_val or "").strip()
        if not cleaned:
            raise TestIsolationError(f"{label} cannot be empty in test mode.")
        if cleaned.startswith(("redis://", "rediss://")):
            validate_test_redis_url_value(cleaned)
        elif not cleaned.startswith(("memory://", "cache+memory://")):
            raise TestIsolationError(
                f"{label} must use an isolated non-zero Redis DB or memory:// in test mode."
            )

    require_isolated_test_data_dir(data_dir, env={})
    if not database_url:
        raise TestIsolationError("Celery test database_url cannot be empty.")
    _assert_safe_pg_target(
        _parse_sqlalchemy_url(database_url, label="celery_database_url"),
        label="celery_database_url",
        expected_db=expected_db,
        expected_role=expected_role,
    )


def assert_test_runtime_settings_isolated(
    settings: Settings,
    *,
    expected_db: str | None = None,
    expected_role: str | None = None,
) -> None:
    """Enforce fail-closed isolation across DB, Checkpointer, Redis, storage, and Celery."""
    resolved_db = (
        expected_db
        if expected_db is not None
        else (os.environ.get("TEST_EXPECTED_DATABASE") or DEFAULT_EXPECTED_TEST_DATABASE).strip()
    )
    resolved_role = (
        expected_role
        if expected_role is not None
        else (os.environ.get("TEST_EXPECTED_DB_ROLE") or DEFAULT_EXPECTED_TEST_ROLE).strip()
    )

    parsed_db = _parse_sqlalchemy_url(settings.database_url, label="Settings.database_url")
    _assert_safe_pg_target(
        parsed_db,
        label="Settings.database_url",
        expected_db=resolved_db,
        expected_role=resolved_role,
    )
    parsed_ckpt = _parse_sqlalchemy_url(
        settings.checkpoint_database_url, label="Settings.checkpoint_database_url"
    )
    _assert_safe_pg_target(
        parsed_ckpt,
        label="Settings.checkpoint_database_url",
        expected_db=resolved_db,
        expected_role=resolved_role,
    )
    validate_test_redis_url_value(settings.redis_url)
    validate_test_redis_namespace_value(settings.redis_key_prefix)
    require_isolated_test_data_dir(settings.data_dir, env={})
    assert_safe_celery_test_config(
        broker_url=settings.effective_celery_broker_url,
        result_backend=settings.effective_celery_result_backend,
        data_dir=settings.data_dir,
        database_url=settings.sync_database_url,
        expected_db=resolved_db,
        expected_role=resolved_role,
    )


def _validate_live_db_row(
    row: Any,
    *,
    expected_db: str,
    expected_role: str,
) -> tuple[str, str]:
    if row is None:
        raise TestIsolationError("Unable to verify live PostgreSQL session identity.")
    db_name, role_name, is_super, can_createdb, can_createrole, _can_inherit = row
    if db_name in FORBIDDEN_TEST_DATABASES or db_name != expected_db:
        raise TestIsolationError(
            f"Connected PostgreSQL database mismatch: expected '{expected_db}', got '{db_name}'."
        )
    if role_name in FORBIDDEN_TEST_DB_ROLES or role_name != expected_role:
        raise TestIsolationError(
            f"Connected PostgreSQL role mismatch: expected '{expected_role}', got '{role_name}'."
        )
    if is_super or can_createdb or can_createrole:
        raise TestIsolationError(
            f"Test PostgreSQL role '{role_name}' has forbidden elevated privileges "
            f"(super={is_super}, createdb={can_createdb}, createrole={can_createrole})."
        )
    return str(db_name), str(role_name)


async def verify_connected_test_database(
    conn_or_engine: AsyncConnection | AsyncEngine,
    *,
    expected_db: str | None = None,
    expected_role: str | None = None,
) -> tuple[str, str]:
    """Verify live async connection targets copilot_test with least-privilege test role."""
    resolved_db = (
        expected_db
        if expected_db is not None
        else (os.environ.get("TEST_EXPECTED_DATABASE") or DEFAULT_EXPECTED_TEST_DATABASE).strip()
    )
    resolved_role = (
        expected_role
        if expected_role is not None
        else (os.environ.get("TEST_EXPECTED_DB_ROLE") or DEFAULT_EXPECTED_TEST_ROLE).strip()
    )
    if isinstance(conn_or_engine, AsyncEngine):
        async with conn_or_engine.connect() as conn:
            res = await conn.execute(_PG_ROLE_CHECK_SQL)
            return _validate_live_db_row(
                res.fetchone(), expected_db=resolved_db, expected_role=resolved_role
            )
    res = await conn_or_engine.execute(_PG_ROLE_CHECK_SQL)
    return _validate_live_db_row(
        res.fetchone(), expected_db=resolved_db, expected_role=resolved_role
    )


def verify_sync_connected_test_database(
    conn: Connection,
    *,
    expected_db: str | None = None,
    expected_role: str | None = None,
) -> tuple[str, str]:
    """Verify live sync SQLAlchemy/Alembic connection targets isolated test database & role."""
    resolved_db = (
        expected_db
        if expected_db is not None
        else (os.environ.get("TEST_EXPECTED_DATABASE") or DEFAULT_EXPECTED_TEST_DATABASE).strip()
    )
    resolved_role = (
        expected_role
        if expected_role is not None
        else (os.environ.get("TEST_EXPECTED_DB_ROLE") or DEFAULT_EXPECTED_TEST_ROLE).strip()
    )
    res = conn.execute(_PG_ROLE_CHECK_SQL)
    return _validate_live_db_row(
        res.fetchone(), expected_db=resolved_db, expected_role=resolved_role
    )


async def cleanup_test_redis_namespace(
    redis_client: AsyncRedis,
    *,
    redis_url: str,
    namespace: str,
) -> int:
    """Delete ONLY keys inside the validated test Redis namespace on a non-zero test DB."""
    validate_test_redis_url_value(redis_url)
    validated_ns = validate_test_redis_namespace_value(namespace)
    pattern = f"{validated_ns}*"
    deleted = 0
    batch: list[Any] = []
    async for key in redis_client.scan_iter(match=pattern, count=200):
        batch.append(key)
        if len(batch) >= 200:
            deleted += int(await redis_client.delete(*batch))
            batch.clear()
    if batch:
        deleted += int(await redis_client.delete(*batch))
    return deleted
