"""Celery application configured with Redis broker, result backend, and JSON app logging."""

from __future__ import annotations

import logging
import sys
from typing import Any

from celery import Celery
from celery.signals import after_setup_logger, after_setup_task_logger

from app.core.config import get_settings
from app.core.logging import JsonLogFormatter
from app.core.runtime import configure_numerical_threads

settings = get_settings()
configure_numerical_threads(settings.faiss_num_threads)

celery_app = Celery(
    "copilot_worker",
    broker=settings.effective_celery_broker_url,
    backend=settings.effective_celery_result_backend,
    include=["app.workers.ingestion_tasks"],
)

celery_app.conf.update(
    task_serializer="json",
    result_serializer="json",
    accept_content=["json"],
    timezone="UTC",
    enable_utc=True,
    task_acks_late=True,
    worker_prefetch_multiplier=settings.celery_worker_prefetch_multiplier,
    worker_max_tasks_per_child=settings.celery_worker_max_tasks_per_child,
    task_reject_on_worker_lost=True,
    broker_connection_retry_on_startup=True,
    broker_transport_options={
        "socket_timeout": 5,
        "socket_connect_timeout": 5,
    },
    task_publish_retry_policy={
        "max_retries": 2,
        "interval_start": 0.1,
        "interval_max": 0.5,
        "interval_step": 0.2,
    },
    worker_hijack_root_logger=False,
)


def _attach_app_json_handler() -> None:
    """Ensure application loggers emit unbuffered JSON to stderr inside Celery workers."""
    app_logger = logging.getLogger("app")
    app_logger.setLevel(settings.log_level.upper())
    app_logger.propagate = False
    app_logger.handlers.clear()
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(JsonLogFormatter())
    app_logger.addHandler(handler)


@after_setup_logger.connect
def on_celery_logger_setup(**_kwargs: Any) -> None:
    """Configure app logger after Celery sets up main worker logging."""
    _attach_app_json_handler()


@after_setup_task_logger.connect
def on_celery_task_logger_setup(**_kwargs: Any) -> None:
    """Configure app logger inside forked Celery task worker processes."""
    _attach_app_json_handler()
