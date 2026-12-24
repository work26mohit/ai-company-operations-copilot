"""User-scoped BM25 keyword retrieval index with JSON-only atomic persistence."""

from __future__ import annotations

import json
import os
import re
import threading
import uuid
from collections import OrderedDict
from datetime import UTC, datetime
from pathlib import Path

from rank_bm25 import BM25Okapi

from app.retrieval.locking import user_write_lock

_TOKEN_RE = re.compile(r"[a-z0-9]+")

_BM25_CACHE_GUARD = threading.Lock()
_BM25_INDEX_CACHE: OrderedDict[
    tuple[str, str], tuple[int, int, list[str], list[list[str]], BM25Okapi]
] = OrderedDict()


def clear_bm25_index_cache() -> None:
    """Clear the bounded in-process BM25 index cache (primarily for tests)."""
    with _BM25_CACHE_GUARD:
        _BM25_INDEX_CACHE.clear()


def tokenize_for_bm25(text: str) -> list[str]:
    """Consistent lowercase alphanumeric tokenization for indexing and queries."""
    return _TOKEN_RE.findall(text.lower())


class Bm25IndexStore:
    """Persists per-user BM25 token corpora safely as JSON (no pickle)."""

    def __init__(
        self,
        *,
        base_dir: str | Path,
        redis_url: str | None = None,
        redis_key_prefix: str = "",
        cache_maxsize: int = 16,
    ) -> None:
        self._root = (Path(base_dir).resolve() / "bm25").resolve()
        self._root.mkdir(parents=True, exist_ok=True)
        self._redis_url = redis_url
        self._redis_key_prefix = redis_key_prefix
        self._cache_maxsize = max(0, cache_maxsize)

    def _index_path(self, owner_user_id: uuid.UUID) -> Path:
        candidate = (self._root / str(owner_user_id) / "index.json").resolve()
        if self._root not in candidate.parents:
            raise ValueError("Invalid BM25 index path")
        return candidate

    def rebuild_for_user(
        self,
        *,
        owner_user_id: uuid.UUID,
        chunk_records: list[tuple[uuid.UUID, str]],
    ) -> None:
        """Rebuild and atomically persist the user's BM25 JSON corpus."""
        chunk_ids: list[str] = []
        tokenized_docs: list[list[str]] = []
        for chunk_id, chunk_text in chunk_records:
            tokens = tokenize_for_bm25(chunk_text)
            if tokens:
                chunk_ids.append(str(chunk_id))
                tokenized_docs.append(tokens)

        payload = {
            "owner_user_id": str(owner_user_id),
            "chunk_ids": chunk_ids,
            "tokenized_docs": tokenized_docs,
            "updated_at": datetime.now(UTC).isoformat(),
        }

        with user_write_lock(
            namespace="bm25",
            owner_user_id=owner_user_id,
            redis_url=self._redis_url,
            key_prefix=self._redis_key_prefix,
        ):
            target = self._index_path(owner_user_id)
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = target.with_suffix(".json.tmp")
            tmp_path.write_text(json.dumps(payload), encoding="utf-8")
            os.replace(tmp_path, target)
            cache_key = (str(self._root), str(owner_user_id))
            with _BM25_CACHE_GUARD:
                _BM25_INDEX_CACHE.pop(cache_key, None)

    def has_index(self, owner_user_id: uuid.UUID) -> bool:
        """Return True if a valid BM25 index file exists for the user."""
        return self._index_path(owner_user_id).is_file()

    def search(
        self,
        *,
        owner_user_id: uuid.UUID,
        query: str,
        top_k: int,
    ) -> list[tuple[uuid.UUID, float]]:
        """Score user chunks with BM25Okapi and return (chunk_id, score) descending."""
        target = self._index_path(owner_user_id)
        if not target.is_file():
            return []

        try:
            stat = target.stat()
            cache_key = (str(self._root), str(owner_user_id))
            cached_entry: tuple[list[str], list[list[str]], BM25Okapi] | None = None

            if self._cache_maxsize > 0:
                with _BM25_CACHE_GUARD:
                    cached = _BM25_INDEX_CACHE.get(cache_key)
                    if (
                        cached is not None
                        and cached[0] == stat.st_mtime_ns
                        and cached[1] == stat.st_size
                    ):
                        _BM25_INDEX_CACHE.move_to_end(cache_key)
                        cached_entry = (cached[2], cached[3], cached[4])

            if cached_entry is not None:
                chunk_ids, tokenized_docs, bm25 = cached_entry
                loaded_from_cache = True
            else:
                data = json.loads(target.read_text(encoding="utf-8"))
                chunk_ids = data.get("chunk_ids", [])
                tokenized_docs = data.get("tokenized_docs", [])
                loaded_from_cache = False
        except Exception:
            return []

        if not chunk_ids or not tokenized_docs or len(chunk_ids) != len(tokenized_docs):
            return []

        query_tokens = tokenize_for_bm25(query)
        if not query_tokens:
            return []

        query_token_set = set(query_tokens)
        if not loaded_from_cache:
            bm25 = BM25Okapi(tokenized_docs)
            if self._cache_maxsize > 0:
                with _BM25_CACHE_GUARD:
                    _BM25_INDEX_CACHE[cache_key] = (
                        stat.st_mtime_ns,
                        stat.st_size,
                        chunk_ids,
                        tokenized_docs,
                        bm25,
                    )
                    _BM25_INDEX_CACHE.move_to_end(cache_key)
                    while len(_BM25_INDEX_CACHE) > self._cache_maxsize:
                        _BM25_INDEX_CACHE.popitem(last=False)

        raw_scores = bm25.get_scores(query_tokens)

        scored: list[tuple[uuid.UUID, float]] = []
        for idx, (cid_str, doc_tokens) in enumerate(zip(chunk_ids, tokenized_docs, strict=True)):
            overlap_count = sum(1 for tok in query_token_set if tok in doc_tokens)
            if overlap_count == 0:
                continue
            bm25_score = float(raw_scores[idx])
            # On very small corpora (1-2 chunks), BM25Okapi IDF can clamp near zero;
            # fall back to positive overlap ratio only for chunks that actually match query terms.
            effective_score = (
                bm25_score if bm25_score > 0.0 else (overlap_count / len(query_token_set)) * 1e-4
            )
            scored.append((uuid.UUID(cid_str), effective_score))

        scored.sort(key=lambda pair: pair[1], reverse=True)
        return scored[:top_k]
