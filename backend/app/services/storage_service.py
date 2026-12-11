"""Storage abstraction supporting local filesystem now and S3 in later phases."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Protocol


class StorageBackend(Protocol):
    """Protocol for private document byte storage."""

    def save_bytes(self, storage_key: str, content: bytes) -> str:
        """Persist raw bytes under storage_key and return stored key."""

    def read_bytes(self, storage_key: str) -> bytes:
        """Read raw bytes for storage_key."""

    def delete(self, storage_key: str) -> None:
        """Delete object at storage_key if it exists."""

    def exists(self, storage_key: str) -> bool:
        """Check whether storage_key exists."""


class LocalStorageService:
    """Stores uploaded documents privately outside any static/public web root."""

    def __init__(self, base_dir: str | Path) -> None:
        self._root = Path(base_dir).resolve()
        self._uploads_root = (self._root / "uploads").resolve()
        self._uploads_root.mkdir(parents=True, exist_ok=True)

    def _resolve_safe_path(self, storage_key: str) -> Path:
        """Resolve a storage key strictly inside uploads_root to prevent path traversal."""
        cleaned = storage_key.lstrip("/\\")
        candidate = (self._uploads_root / cleaned).resolve()
        if candidate == self._uploads_root or self._uploads_root not in candidate.parents:
            raise ValueError("Invalid storage key path")
        return candidate

    def save_bytes(self, storage_key: str, content: bytes) -> str:
        """Atomically write bytes to a private UUID-keyed path."""
        target = self._resolve_safe_path(storage_key)
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = target.with_suffix(f"{target.suffix}.tmp")
        tmp_path.write_bytes(content)
        os.replace(tmp_path, target)
        return storage_key

    def read_bytes(self, storage_key: str) -> bytes:
        """Read stored document bytes."""
        target = self._resolve_safe_path(storage_key)
        return target.read_bytes()

    def delete(self, storage_key: str) -> None:
        """Remove stored file if present."""
        target = self._resolve_safe_path(storage_key)
        if target.exists():
            target.unlink()

    def exists(self, storage_key: str) -> bool:
        """Return True if stored file exists on disk."""
        target = self._resolve_safe_path(storage_key)
        return target.is_file()
