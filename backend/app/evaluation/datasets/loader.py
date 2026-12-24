"""Versioned synthetic dataset loader with schema and SHA-256 integrity validation."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from app.evaluation.schemas import EvalCategory, EvaluationDatasetSpec, LoadedDataset

_DATASETS_DIR = Path(__file__).resolve().parent

_DATASET_REGISTRY: dict[str, str] = {
    "knowledge": "knowledge_v1.json",
    "operations": "operations_v1.json",
    "research": "research_v1.json",
    "security": "security_v1.json",
}

_DATASET_NAME_ALIASES: dict[str, str] = {
    "copilot_knowledge_eval": "knowledge",
    "copilot_operations_and_hitl_eval": "operations",
    "copilot_research_eval": "research",
    "copilot_security_eval": "security",
}


def resolve_dataset_key(name_or_path: str) -> str:
    """Resolve canonical spec name or short registry key to registry key when built-in."""
    return _DATASET_NAME_ALIASES.get(name_or_path, name_or_path)


def compute_dataset_checksum(raw_bytes: bytes) -> str:
    """Compute canonical SHA-256 digest of a dataset payload."""
    return hashlib.sha256(raw_bytes).hexdigest()


def list_available_datasets() -> list[str]:
    """Return built-in versioned synthetic dataset identifiers."""
    return sorted(_DATASET_REGISTRY.keys())


def load_dataset(
    name_or_path: str,
    *,
    category_filter: EvalCategory | None = None,
) -> LoadedDataset:
    """Load, hash, and strictly validate a built-in dataset or JSON file path."""
    resolved_key = resolve_dataset_key(name_or_path)
    if resolved_key in _DATASET_REGISTRY:
        target = _DATASETS_DIR / _DATASET_REGISTRY[resolved_key]
    else:
        target = Path(name_or_path)
        if not target.is_file():
            raise FileNotFoundError(
                f"Evaluation dataset '{name_or_path}' not found "
                f"(available: {', '.join(list_available_datasets())})"
            )

    raw_bytes = target.read_bytes()
    checksum = compute_dataset_checksum(raw_bytes)
    payload = json.loads(raw_bytes.decode("utf-8"))
    spec = EvaluationDatasetSpec.model_validate(payload)

    seen_ids: set[str] = set()
    for case in spec.cases:
        if case.case_id in seen_ids:
            raise ValueError(f"Duplicate case_id '{case.case_id}' in dataset '{spec.name}'")
        seen_ids.add(case.case_id)

    if category_filter is not None:
        filtered_cases = [c for c in spec.cases if c.category == category_filter]
        spec = spec.model_copy(update={"cases": filtered_cases})

    return LoadedDataset(
        spec=spec,
        checksum_sha256=checksum,
        file_path=str(target),
    )


def load_datasets(
    names: list[str] | None = None,
    *,
    category_filter: EvalCategory | None = None,
) -> list[LoadedDataset]:
    """Load one or more versioned datasets while preserving deterministic ordering."""
    selected = names if names else list_available_datasets()
    return [load_dataset(item, category_filter=category_filter) for item in selected]
