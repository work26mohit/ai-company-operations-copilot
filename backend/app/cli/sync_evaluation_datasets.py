"""Explicit CLI entrypoint to register built-in versioned evaluation datasets."""

from __future__ import annotations

import asyncio
import json

from app.core.config import get_settings
from app.db.session import build_async_engine, build_session_factory
from app.services.evaluation_persistence_service import EvaluationPersistenceService


async def _run_sync() -> list[dict[str, object]]:
    settings = get_settings()
    engine = build_async_engine(settings)
    try:
        session_factory = build_session_factory(engine)
        async with session_factory() as db:
            service = EvaluationPersistenceService(db=db, settings=settings)
            resp = await service.sync_datasets()
            return [
                {
                    "name": item.name,
                    "version": item.version,
                    "case_count": item.case_count,
                    "checksum_sha256": item.checksum_sha256,
                }
                for item in resp.items
            ]
    finally:
        await engine.dispose()


def main() -> None:
    """Register built-in synthetic evaluation datasets and print summary JSON."""
    synced = asyncio.run(_run_sync())
    print(json.dumps({"synced_datasets": synced}, indent=2))


if __name__ == "__main__":
    main()
