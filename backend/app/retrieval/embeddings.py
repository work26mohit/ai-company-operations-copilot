"""Embedding provider abstraction and verified Google Gemini implementation."""

from __future__ import annotations

import logging
import os
import re
import time
import uuid
from typing import Protocol

import httpx
import numpy as np
from google import genai
from google.genai import errors as genai_errors
from google.genai import types

from app.core.config import Settings
from app.core.exceptions import (
    ExternalServiceError,
    ExternalServicePermanentError,
    ExternalServiceRateLimitError,
)

logger = logging.getLogger(__name__)

_RETRY_IN_RE = re.compile(r"retry in\s+([0-9]+(?:\.[0-9]+)?)s", re.IGNORECASE)
_RETRY_DELAY_RE = re.compile(r"([0-9]+(?:\.[0-9]+)?)s", re.IGNORECASE)


class EmbeddingProvider(Protocol):
    """Protocol for external text embedding providers."""

    provider_name: str
    model_name: str
    dimension: int

    def embed_documents(
        self,
        texts: list[str],
        *,
        document_id: uuid.UUID | None = None,
    ) -> list[list[float]]:
        """Generate normalized embeddings for document chunks."""

    def embed_query(self, query: str) -> list[float]:
        """Generate a normalized embedding for a retrieval query."""


def _l2_normalize_vectors(vectors: list[list[float]]) -> list[list[float]]:
    """L2-normalize embedding vectors for inner-product cosine similarity."""
    if not vectors:
        return []
    arr = np.asarray(vectors, dtype=np.float32)
    norms = np.linalg.norm(arr, axis=1, keepdims=True)
    norms = np.where(norms == 0.0, 1.0, norms)
    normalized = arr / norms
    return [[float(x) for x in row] for row in normalized]


def _extract_retry_delay_seconds(exc: genai_errors.APIError) -> float | None:
    """Extract server-suggested retryDelay seconds from Gemini APIError."""
    details = getattr(exc, "details", None)
    if isinstance(details, dict):
        error_obj = details.get("error", details)
        if isinstance(error_obj, dict):
            detail_list = error_obj.get("details")
            if isinstance(detail_list, list):
                for entry in detail_list:
                    if isinstance(entry, dict) and "retryDelay" in entry:
                        match = _RETRY_DELAY_RE.search(str(entry["retryDelay"]))
                        if match:
                            return float(match.group(1))
    msg_match = _RETRY_IN_RE.search(str(exc))
    if msg_match:
        return float(msg_match.group(1))
    return None


def _classify_api_error(status_code: int | None) -> tuple[str, bool, bool]:
    """Return (error_category, is_retryable, is_rate_limited) for provider HTTP status."""
    if status_code == 429:
        return "rate_limited", True, True
    if status_code in (401, 403):
        return "auth_error", False, False
    if status_code in (400, 404, 422):
        return "invalid_request", False, False
    if status_code in (408, 500, 502, 503, 504):
        return "provider_unavailable", True, False
    if status_code is not None and 400 <= status_code < 500:
        return "client_error", False, False
    return "provider_unavailable", True, False


class GeminiEmbeddingProvider:
    """Google Gemini embedding provider using google-genai SDK and gemini-embedding-001."""

    provider_name = "gemini"

    def __init__(
        self,
        *,
        api_key: str,
        model_name: str = "gemini-embedding-001",
        dimension: int = 768,
        batch_size: int = 32,
        timeout_seconds: int = 30,
        max_retries: int = 4,
        max_rate_limit_wait_seconds: int = 65,
    ) -> None:
        if not api_key.strip():
            raise ExternalServicePermanentError("GEMINI_API_KEY is not configured")
        if batch_size < 1 or batch_size > 100:
            raise ValueError("Gemini embedding batch_size must be between 1 and 100")

        self.model_name = model_name
        self.dimension = dimension
        self._batch_size = batch_size
        self._max_retries = max_retries
        self._max_rate_limit_wait = max_rate_limit_wait_seconds
        self._client = genai.Client(
            api_key=api_key,
            http_options=types.HttpOptions(timeout=timeout_seconds * 1000),
        )

    def embed_documents(
        self,
        texts: list[str],
        *,
        document_id: uuid.UUID | None = None,
    ) -> list[list[float]]:
        """Embed document chunks in bounded batches with rate-limit-aware retry/backoff."""
        if not texts:
            return []

        all_vectors: list[list[float]] = []
        for batch_idx, start in enumerate(range(0, len(texts), self._batch_size)):
            batch = texts[start : start + self._batch_size]
            vectors = self._embed_with_retry(
                contents=batch,
                task_type="RETRIEVAL_DOCUMENT",
                batch_index=batch_idx,
                document_id=document_id,
            )
            all_vectors.extend(vectors)
        return _l2_normalize_vectors(all_vectors)

    def embed_query(self, query: str) -> list[float]:
        """Embed a single retrieval query using RETRIEVAL_QUERY task type."""
        cleaned = query.strip()
        if not cleaned:
            raise ValueError("Query text cannot be empty")
        vectors = self._embed_with_retry(
            contents=[cleaned],
            task_type="RETRIEVAL_QUERY",
            batch_index=0,
            document_id=None,
        )
        normalized = _l2_normalize_vectors(vectors)
        return normalized[0]

    def _embed_with_retry(
        self,
        *,
        contents: list[str],
        task_type: str,
        batch_index: int,
        document_id: uuid.UUID | None,
    ) -> list[list[float]]:
        last_error: Exception | None = None
        last_retry_after: float | None = None
        last_is_rate_limit = False

        for attempt in range(self._max_retries):
            started = time.monotonic()
            try:
                response = self._client.models.embed_content(
                    model=self.model_name,
                    contents=contents,
                    config=types.EmbedContentConfig(
                        task_type=task_type,
                        output_dimensionality=self.dimension,
                    ),
                )
                embeddings = response.embeddings or []
                if len(embeddings) != len(contents):
                    raise ExternalServicePermanentError(
                        "Embedding provider returned unexpected vector count"
                    )
                vectors: list[list[float]] = []
                for item in embeddings:
                    values = list(item.values or [])
                    if len(values) != self.dimension:
                        raise ExternalServicePermanentError(
                            f"Expected embedding dimension {self.dimension}, got {len(values)}"
                        )
                    vectors.append([float(v) for v in values])
                return vectors
            except ExternalServicePermanentError:
                raise
            except genai_errors.APIError as exc:
                duration_ms = round((time.monotonic() - started) * 1000, 1)
                status_code = getattr(exc, "code", None)
                category, retryable, is_rate_limited = _classify_api_error(status_code)
                retry_after = _extract_retry_delay_seconds(exc) if is_rate_limited else None

                last_error = exc
                last_retry_after = retry_after
                last_is_rate_limit = is_rate_limited

                if not retryable:
                    logger.error(
                        "Permanent Gemini embedding API error",
                        extra={
                            "exception_class": type(exc).__name__,
                            "provider_status_code": status_code,
                            "error_category": category,
                            "embedding_model": self.model_name,
                            "embedding_dimension": self.dimension,
                            "batch_size": len(contents),
                            "batch_index": batch_index,
                            "duration_ms": duration_ms,
                            "retry_attempt": attempt,
                            "document_id": str(document_id) if document_id else None,
                            "worker_pid": os.getpid(),
                        },
                    )
                    raise ExternalServicePermanentError(
                        "Embedding provider rejected request due to authentication or configuration"
                    ) from exc

                if attempt == self._max_retries - 1:
                    logger.error(
                        "Gemini embedding retries exhausted",
                        extra={
                            "exception_class": type(exc).__name__,
                            "provider_status_code": status_code,
                            "error_category": category,
                            "embedding_model": self.model_name,
                            "embedding_dimension": self.dimension,
                            "batch_size": len(contents),
                            "batch_index": batch_index,
                            "duration_ms": duration_ms,
                            "retry_attempt": attempt,
                            "retry_delay_s": retry_after,
                            "document_id": str(document_id) if document_id else None,
                            "worker_pid": os.getpid(),
                        },
                    )
                    break

                if is_rate_limited and retry_after is not None:
                    delay = min(
                        max(retry_after + 1.0, float(2**attempt)),
                        float(self._max_rate_limit_wait),
                    )
                elif is_rate_limited:
                    delay = min(float(15 * (attempt + 1)), float(self._max_rate_limit_wait))
                else:
                    delay = float(min(2**attempt, 16))

                logger.warning(
                    "Transient Gemini embedding API error; retrying batch",
                    extra={
                        "exception_class": type(exc).__name__,
                        "provider_status_code": status_code,
                        "error_category": category,
                        "embedding_model": self.model_name,
                        "embedding_dimension": self.dimension,
                        "batch_size": len(contents),
                        "batch_index": batch_index,
                        "duration_ms": duration_ms,
                        "retry_attempt": attempt + 1,
                        "retry_delay_s": round(delay, 1),
                        "document_id": str(document_id) if document_id else None,
                        "worker_pid": os.getpid(),
                    },
                )
                time.sleep(delay)
            except (httpx.HTTPError, TimeoutError, ConnectionError, OSError) as exc:
                duration_ms = round((time.monotonic() - started) * 1000, 1)
                last_error = exc
                is_timeout = isinstance(exc, (TimeoutError, httpx.TimeoutException))
                category = "timeout" if is_timeout else "network_error"
                if attempt == self._max_retries - 1:
                    logger.error(
                        "Gemini embedding network/timeout failure",
                        extra={
                            "exception_class": type(exc).__name__,
                            "provider_status_code": None,
                            "error_category": category,
                            "embedding_model": self.model_name,
                            "embedding_dimension": self.dimension,
                            "batch_size": len(contents),
                            "batch_index": batch_index,
                            "duration_ms": duration_ms,
                            "retry_attempt": attempt,
                            "document_id": str(document_id) if document_id else None,
                            "worker_pid": os.getpid(),
                        },
                    )
                    break
                delay = float(min(2**attempt, 16))
                logger.warning(
                    "Transient Gemini embedding transport error; retrying batch",
                    extra={
                        "exception_class": type(exc).__name__,
                        "provider_status_code": None,
                        "error_category": category,
                        "embedding_model": self.model_name,
                        "embedding_dimension": self.dimension,
                        "batch_size": len(contents),
                        "batch_index": batch_index,
                        "duration_ms": duration_ms,
                        "retry_attempt": attempt + 1,
                        "retry_delay_s": delay,
                        "document_id": str(document_id) if document_id else None,
                        "worker_pid": os.getpid(),
                    },
                )
                time.sleep(delay)

        if last_is_rate_limit:
            raise ExternalServiceRateLimitError(
                "Embedding provider rate limit exceeded; retry later",
                retry_after_seconds=last_retry_after,
            ) from last_error
        raise ExternalServiceError("Embedding service is temporarily unavailable") from last_error


def get_embedding_provider(settings: Settings) -> EmbeddingProvider:
    """Instantiate the configured embedding provider."""
    if settings.embedding_provider == "gemini":
        api_key = settings.gemini_api_key.get_secret_value() if settings.gemini_api_key else ""
        if not api_key or api_key.startswith("YOUR_"):
            raise ExternalServicePermanentError("GEMINI_API_KEY must be configured for embeddings")
        return GeminiEmbeddingProvider(
            api_key=api_key,
            model_name=settings.embedding_model,
            dimension=settings.embedding_dimension,
            batch_size=settings.embedding_batch_size,
            timeout_seconds=settings.embedding_request_timeout_seconds,
            max_retries=settings.embedding_max_retries,
            max_rate_limit_wait_seconds=settings.embedding_rate_limit_max_wait_seconds,
        )
    raise ValueError(f"Unsupported embedding provider: {settings.embedding_provider}")
