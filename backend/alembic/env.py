"""Alembic migration environment configured for SQLAlchemy 2.x and psycopg v3."""

from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool

import app.models  # noqa: F401
from app.core.config import get_settings
from app.core.test_isolation import (
    require_isolated_test_database_url,
    verify_sync_connected_test_database,
)
from app.db.base import Base

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def _is_test_migration() -> bool:
    x_args = context.get_x_argument(as_dictionary=True)
    if str(x_args.get("test", "")).lower() in {"1", "true", "yes"}:
        return True
    return get_settings().app_env == "test"


def get_database_url() -> str:
    """Resolve database URL from application settings (enforcing isolation in test mode)."""
    if _is_test_migration():
        return require_isolated_test_database_url()
    return get_settings().sync_database_url


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode."""
    url = get_database_url()
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run migrations in 'online' mode."""
    configuration = config.get_section(config.config_ini_section, {})
    configuration["sqlalchemy.url"] = get_database_url()

    connectable = engine_from_config(
        configuration,
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    with connectable.connect() as connection:
        if _is_test_migration():
            verify_sync_connected_test_database(connection)
            connection.rollback()
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            compare_type=True,
        )

        with context.begin_transaction():
            context.run_migrations()
        connection.commit()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
