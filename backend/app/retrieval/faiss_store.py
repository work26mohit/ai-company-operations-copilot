"""Per-user isolated FAISS vector store with atomic persistence and compatibility checks."""

from __future__ import annotations

import json
import logging
import os
import threading
import uuid
from collections import OrderedDict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.core.runtime import configure_numerical_threads

_DEFAULT_THREADS = int(os.environ.get("FAISS_NUM_THREADS", "1") or "1")
configure_numerical_threads(_DEFAULT_THREADS)

import faiss  # noqa: E402
import numpy as np  # noqa: E402

from app.core.exceptions import ConflictError  # noqa: E402
from app.retrieval.locking import user_write_lock  # noqa: E402

logger = logging.getLogger(__name__)

_FAISS_CACHE_GUARD = threading.Lock()
_FAISS_INDEX_CACHE: OrderedDict[tuple[str, str], tuple[int, int, str, str, int, faiss.Index]] = (
    OrderedDict()
)


def clear_faiss_index_cache() -> None:
    """Clear the bounded in-process FAISS index cache (primarily for tests)."""
    with _FAISS_CACHE_GUARD:
        _FAISS_INDEX_CACHE.clear()


class IndexCompatibilityError(ConflictError):
    """Raised when an index on disk uses a different embedding model or dimension."""


class FaissIndexStore:
    """Manages strictly isolated per-user FAISS IndexIDMap2(IndexFlatIP) indexes."""

    def __init__(
        self,
        *,
        base_dir: str | Path,
        redis_url: str | None = None,
        redis_key_prefix: str = "",
        num_threads: int = 1,
        cache_maxsize: int = 16,
    ) -> None:
        self._root = (Path(base_dir).resolve() / "faiss").resolve()
        self._root.mkdir(parents=True, exist_ok=True)
        self._redis_url = redis_url
        self._redis_key_prefix = redis_key_prefix
        self._num_threads = max(1, num_threads)
        self._cache_maxsize = max(0, cache_maxsize)
        faiss.omp_set_num_threads(self._num_threads)

    def _user_dir(self, owner_user_id: uuid.UUID) -> Path:
        candidate = (self._root / str(owner_user_id)).resolve()
        if self._root not in candidate.parents:
            raise ValueError("Invalid user index path")
        return candidate

    def _index_path(self, owner_user_id: uuid.UUID) -> Path:
        return self._user_dir(owner_user_id) / "index.faiss"

    def _metadata_path(self, owner_user_id: uuid.UUID) -> Path:
        return self._user_dir(owner_user_id) / "metadata.json"

    def read_metadata(self, owner_user_id: uuid.UUID) -> dict[str, Any] | None:
        """Load JSON metadata for a user's FAISS index if present and valid."""
        meta_path = self._metadata_path(owner_user_id)
        if not meta_path.is_file():
            return None
        try:
            data = json.loads(meta_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else None
        except Exception:
            return None

    def _assert_compatible(
        self,
        metadata: dict[str, Any],
        *,
        provider: str,
        model: str,
        dimension: int,
    ) -> None:
        if (
            metadata.get("embedding_provider") != provider
            or metadata.get("embedding_model") != model
            or metadata.get("embedding_dimension") != dimension
        ):
            raise IndexCompatibilityError(
                "Existing FAISS index embedding configuration differs from current settings; "
                "reindexing is required."
            )

    def _create_empty_index(self, dimension: int) -> faiss.IndexIDMap2:
        base_index = faiss.IndexFlatIP(dimension)
        return faiss.IndexIDMap2(base_index)

    def _load_or_init_index(
        self,
        owner_user_id: uuid.UUID,
        *,
        provider: str,
        model: str,
        dimension: int,
    ) -> faiss.Index:
        index_path = self._index_path(owner_user_id)
        meta = self.read_metadata(owner_user_id)

        if index_path.is_file() and meta is not None:
            self._assert_compatible(meta, provider=provider, model=model, dimension=dimension)
            try:
                loaded = faiss.read_index(str(index_path))
                if loaded.d != dimension:
                    raise IndexCompatibilityError(
                        "FAISS index dimension mismatch; reindexing is required."
                    )
                return loaded
            except IndexCompatibilityError:
                raise
            except Exception as exc:
                logger.warning(
                    "Corrupted FAISS index detected; reinitializing empty index",
                    extra={"owner_user_id": str(owner_user_id), "error_type": type(exc).__name__},
                )
        return self._create_empty_index(dimension)

    def _atomic_persist(
        self,
        owner_user_id: uuid.UUID,
        index: faiss.Index,
        *,
        provider: str,
        model: str,
        dimension: int,
    ) -> None:
        user_dir = self._user_dir(owner_user_id)
        user_dir.mkdir(parents=True, exist_ok=True)
        index_path = self._index_path(owner_user_id)
        meta_path = self._metadata_path(owner_user_id)

        tmp_index = index_path.with_suffix(".faiss.tmp")
        tmp_meta = meta_path.with_suffix(".json.tmp")

        faiss.write_index(index, str(tmp_index))
        metadata = {
            "owner_user_id": str(owner_user_id),
            "embedding_provider": provider,
            "embedding_model": model,
            "embedding_dimension": dimension,
            "vector_count": int(index.ntotal),
            "updated_at": datetime.now(UTC).isoformat(),
        }
        tmp_meta.write_text(json.dumps(metadata, indent=2), encoding="utf-8")

        os.replace(tmp_index, index_path)
        os.replace(tmp_meta, meta_path)
        cache_key = (str(self._root), str(owner_user_id))
        with _FAISS_CACHE_GUARD:
            _FAISS_INDEX_CACHE.pop(cache_key, None)

    def add_vectors(
        self,
        *,
        owner_user_id: uuid.UUID,
        faiss_ids: list[int],
        vectors: list[list[float]],
        provider: str,
        model: str,
        dimension: int,
    ) -> None:
        """Add L2-normalized vectors mapped to PostgreSQL faiss_vector_id values."""
        if not faiss_ids or not vectors:
            return
        if len(faiss_ids) != len(vectors):
            raise ValueError("faiss_ids and vectors must have identical length")

        arr = np.asarray(vectors, dtype=np.float32)
        if arr.ndim != 2 or arr.shape[1] != dimension:
            raise ValueError(f"Expected vector shape (N, {dimension}), got {arr.shape}")
        faiss.normalize_L2(arr)
        id_arr = np.asarray(faiss_ids, dtype=np.int64)

        with user_write_lock(
            namespace="faiss",
            owner_user_id=owner_user_id,
            redis_url=self._redis_url,
            key_prefix=self._redis_key_prefix,
        ):
            index = self._load_or_init_index(
                owner_user_id,
                provider=provider,
                model=model,
                dimension=dimension,
            )
            # Remove existing IDs if reprocessing to prevent duplicate vector IDs.
            if index.ntotal > 0:
                index.remove_ids(faiss.IDSelectorBatch(id_arr))
            index.add_with_ids(arr, id_arr)
            self._atomic_persist(
                owner_user_id,
                index,
                provider=provider,
                model=model,
                dimension=dimension,
            )

    def remove_vectors(self, *, owner_user_id: uuid.UUID, faiss_ids: list[int]) -> None:
        """Remove deleted chunk vectors from the user's FAISS index."""
        if not faiss_ids:
            return
        with user_write_lock(
            namespace="faiss",
            owner_user_id=owner_user_id,
            redis_url=self._redis_url,
            key_prefix=self._redis_key_prefix,
        ):
            index_path = self._index_path(owner_user_id)
            meta = self.read_metadata(owner_user_id)
            if not index_path.is_file() or meta is None:
                return
            try:
                index = faiss.read_index(str(index_path))
                id_arr = np.asarray(faiss_ids, dtype=np.int64)
                index.remove_ids(faiss.IDSelectorBatch(id_arr))
                self._atomic_persist(
                    owner_user_id,
                    index,
                    provider=str(meta["embedding_provider"]),
                    model=str(meta["embedding_model"]),
                    dimension=int(meta["embedding_dimension"]),
                )
            except Exception as exc:
                logger.warning(
                    "Failed removing vectors from FAISS index",
                    extra={"owner_user_id": str(owner_user_id), "error_type": type(exc).__name__},
                )

    def rebuild_index(
        self,
        *,
        owner_user_id: uuid.UUID,
        faiss_ids: list[int],
        vectors: list[list[float]],
        provider: str,
        model: str,
        dimension: int,
    ) -> None:
        """Replace a user's FAISS index cleanly from authoritative chunks and embeddings."""
        with user_write_lock(
            namespace="faiss",
            owner_user_id=owner_user_id,
            redis_url=self._redis_url,
            key_prefix=self._redis_key_prefix,
        ):
            index = self._create_empty_index(dimension)
            if faiss_ids and vectors:
                arr = np.asarray(vectors, dtype=np.float32)
                faiss.normalize_L2(arr)
                id_arr = np.asarray(faiss_ids, dtype=np.int64)
                index.add_with_ids(arr, id_arr)
            self._atomic_persist(
                owner_user_id,
                index,
                provider=provider,
                model=model,
                dimension=dimension,
            )

    def search(
        self,
        *,
        owner_user_id: uuid.UUID,
        query_vector: list[float],
        top_k: int,
        provider: str,
        model: str,
        dimension: int,
    ) -> list[tuple[int, float]]:
        """Search user's isolated FAISS index and return (faiss_vector_id, cosine_score)."""
        index_path = self._index_path(owner_user_id)
        meta = self.read_metadata(owner_user_id)
        if not index_path.is_file() or meta is None:
            return []

        self._assert_compatible(meta, provider=provider, model=model, dimension=dimension)
        try:
            stat = index_path.stat()
            cache_key = (str(self._root), str(owner_user_id))
            index: faiss.Index | None = None

            if self._cache_maxsize > 0:
                with _FAISS_CACHE_GUARD:
                    cached = _FAISS_INDEX_CACHE.get(cache_key)
                    if (
                        cached is not None
                        and cached[0] == stat.st_mtime_ns
                        and cached[1] == stat.st_size
                        and cached[2] == provider
                        and cached[3] == model
                        and cached[4] == dimension
                    ):
                        _FAISS_INDEX_CACHE.move_to_end(cache_key)
                        index = cached[5]

            if index is None:
                index = faiss.read_index(str(index_path))
                if self._cache_maxsize > 0:
                    with _FAISS_CACHE_GUARD:
                        _FAISS_INDEX_CACHE[cache_key] = (
                            stat.st_mtime_ns,
                            stat.st_size,
                            provider,
                            model,
                            dimension,
                            index,
                        )
                        _FAISS_INDEX_CACHE.move_to_end(cache_key)
                        while len(_FAISS_INDEX_CACHE) > self._cache_maxsize:
                            _FAISS_INDEX_CACHE.popitem(last=False)
        except Exception as exc:
            raise IndexCompatibilityError(
                "FAISS index file is corrupted; rebuild required"
            ) from exc

        if index.ntotal == 0:
            return []

        q = np.asarray([query_vector], dtype=np.float32)
        faiss.normalize_L2(q)
        limit = min(top_k, int(index.ntotal))
        scores, ids = index.search(q, limit)

        hits: list[tuple[int, float]] = []
        for faiss_id, score in zip(ids[0].tolist(), scores[0].tolist(), strict=True):
            if faiss_id >= 0:
                hits.append((int(faiss_id), float(score)))
        return hits
