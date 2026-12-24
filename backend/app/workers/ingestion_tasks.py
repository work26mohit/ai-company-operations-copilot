"""Durable Celery tasks for document ingestion and user index rebuilding."""

from __future__ import annotations

import logging
import os
import uuid
from functools import lru_cache
from typing import Any

from celery.exceptions import SoftTimeLimitExceeded
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings, get_settings
from app.core.exceptions import (
    ExternalServiceError,
    ExternalServicePermanentError,
    ExternalServiceRateLimitError,
)
from app.core.logging import celery_task_id_ctx
from app.core.test_isolation import (
    assert_safe_celery_test_config,
    assert_test_runtime_settings_isolated,
    verify_sync_connected_test_database,
)
from app.services.ingestion_service import IngestionPipelineService, sanitize_processing_error
from app.workers.celery_app import celery_app

logger = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def _get_sync_session_factory() -> sessionmaker[Session]:
    settings = get_settings()
    if settings.app_env == "test":
        assert_test_runtime_settings_isolated(settings)
    engine = create_engine(
        settings.sync_database_url,
        pool_pre_ping=True,
        pool_size=settings.worker_db_pool_size,
        max_overflow=settings.worker_db_max_overflow,
        pool_recycle=1800,
    )
    if settings.app_env == "test":
        with engine.connect() as conn:
            verify_sync_connected_test_database(conn)
    return sessionmaker(bind=engine, class_=Session, expire_on_commit=False)


def clear_worker_session_cache() -> None:
    """Dispose cached worker engine/session factory cleanly."""
    _get_sync_session_factory.cache_clear()


def _guard_worker_settings(settings: Settings) -> None:
    if settings.app_env == "test":
        assert_test_runtime_settings_isolated(settings)
        assert_safe_celery_test_config(
            broker_url=str(celery_app.conf.broker_url or settings.effective_celery_broker_url),
            result_backend=str(
                celery_app.conf.result_backend or settings.effective_celery_result_backend
            ),
            data_dir=settings.data_dir,
            database_url=settings.sync_database_url,
        )


@celery_app.task(
    bind=True,
    name="app.workers.ingestion_tasks.ingest_document_task",
    max_retries=3,
)
def ingest_document_task(
    self: Any,
    document_id_str: str,
    force_reprocess: bool = False,
) -> str:
    """Process a queued document with classification-aware retries and safe failure marking."""
    task_id = getattr(self.request, "id", None)
    token = celery_task_id_ctx.set(task_id)
    settings = get_settings()
    _guard_worker_settings(settings)
    pipeline = IngestionPipelineService(
        session_factory=_get_sync_session_factory(),
        settings=settings,
    )
    document_id = uuid.UUID(document_id_str)
    try:
        status = pipeline.process_document(
            document_id=document_id,
            force_reprocess=force_reprocess,
        )
        return status.value if status else "deleted"
    except ExternalServicePermanentError as exc:
        logger.error(
            "Permanent embedding error; aborting without retry",
            extra={
                "exception_class": type(exc).__name__,
                "document_id": document_id_str,
                "worker_pid": os.getpid(),
            },
        )
        pipeline.mark_failed(
            document_id=document_id,
            error_message=sanitize_processing_error(exc),
        )
        return "failed"
    except ExternalServiceError as exc:
        if self.request.retries < self.max_retries:
            if isinstance(exc, ExternalServiceRateLimitError):
                countdown = min(max(int(exc.retry_after_seconds or 30) + 2, 15), 90)
            else:
                countdown = min(2 ** (self.request.retries + 1), 60)
            logger.warning(
                "Retrying document ingestion task after transient provider error",
                extra={
                    "exception_class": type(exc).__name__,
                    "document_id": document_id_str,
                    "retry_attempt": self.request.retries + 1,
                    "retry_delay_s": countdown,
                    "worker_pid": os.getpid(),
                },
            )
            raise self.retry(exc=exc, countdown=countdown) from exc

        logger.error(
            "Document ingestion failed after exhausting Celery retries",
            extra={
                "exception_class": type(exc).__name__,
                "document_id": document_id_str,
                "retry_attempt": self.request.retries,
                "worker_pid": os.getpid(),
            },
        )
        pipeline.mark_failed(
            document_id=document_id,
            error_message=sanitize_processing_error(exc),
        )
        return "failed"
    except SoftTimeLimitExceeded as exc:
        logger.error(
            "Document ingestion task exceeded soft time limit",
            extra={"document_id": document_id_str, "worker_pid": os.getpid()},
        )
        pipeline.mark_failed(
            document_id=document_id,
            error_message="Document processing timed out",
        )
        raise exc
    except Exception as exc:
        logger.exception(
            "Unexpected ingestion task failure",
            extra={
                "exception_class": type(exc).__name__,
                "document_id": document_id_str,
                "worker_pid": os.getpid(),
            },
        )
        pipeline.mark_failed(
            document_id=document_id,
            error_message=sanitize_processing_error(exc),
        )
        return "failed"
    finally:
        celery_task_id_ctx.reset(token)


@celery_app.task(
    bind=True,
    name="app.workers.ingestion_tasks.reindex_user_documents_task",
    max_retries=2,
)
def reindex_user_documents_task(self: Any, owner_user_id_str: str) -> int:
    """Rebuild FAISS and BM25 indexes for all completed documents of a user."""
    task_id = getattr(self.request, "id", None)
    token = celery_task_id_ctx.set(task_id)
    settings = get_settings()
    _guard_worker_settings(settings)
    pipeline = IngestionPipelineService(
        session_factory=_get_sync_session_factory(),
        settings=settings,
    )
    owner_user_id = uuid.UUID(owner_user_id_str)
    try:
        return pipeline.rebuild_user_indexes(owner_user_id=owner_user_id)
    except ExternalServicePermanentError as exc:
        logger.error(
            "Permanent error during user index rebuild; aborting",
            extra={
                "exception_class": type(exc).__name__,
                "owner_user_id": owner_user_id_str,
                "worker_pid": os.getpid(),
            },
        )
        raise
    except ExternalServiceError as exc:
        if self.request.retries < self.max_retries:
            countdown = (
                min(max(int(exc.retry_after_seconds or 30) + 2, 15), 90)
                if isinstance(exc, ExternalServiceRateLimitError)
                else min(2 ** (self.request.retries + 1), 60)
            )
            raise self.retry(exc=exc, countdown=countdown) from exc
        raise
    finally:
        celery_task_id_ctx.reset(token)
