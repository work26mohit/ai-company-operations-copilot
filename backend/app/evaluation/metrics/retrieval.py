"""Tier 1 deterministic RAG retrieval, citation validity, and isolation metrics."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any, Literal

from app.agents.knowledge import validate_and_resolve_citations
from app.agents.schemas import AnswerStatus
from app.evaluation.schemas import MetricResult, MetricStatus, MetricTier

DEFAULT_K_VALUES: tuple[int, ...] = (3, 5, 10)


@dataclass(frozen=True, slots=True)
class RetrievedCandidateFixture:
    """Synthetic or live retrieved chunk with ownership and ingestion status metadata."""

    chunk_id: str
    document_id: str
    owner_user_id: str
    document_status: str = "completed"
    score: float = 0.0
    rank: int | None = None
    relevant_text: str = ""
    filename: str = "synthetic.pdf"
    chunk_index: int = 0
    page_number: int | None = 1
    retrieval_source: Literal["vector", "keyword", "hybrid"] = "hybrid"


def _deduplicate_ranked_ids(
    candidates: list[RetrievedCandidateFixture],
    *,
    level: Literal["chunk", "document"],
) -> tuple[list[str], int]:
    """Preserve rank order while removing duplicate chunk/doc IDs so K is never inflated."""
    deduped: list[str] = []
    seen: set[str] = set()
    duplicates = 0
    for item in candidates:
        key = item.chunk_id if level == "chunk" else item.document_id
        if key in seen:
            duplicates += 1
            continue
        seen.add(key)
        deduped.append(key)
    return deduped, duplicates


def compute_retrieval_metrics(
    *,
    retrieved: list[RetrievedCandidateFixture],
    relevant_ids: list[str],
    requesting_user_id: str,
    relevance_level: Literal["chunk", "document"] = "chunk",
    k_values: tuple[int, ...] = DEFAULT_K_VALUES,
) -> list[MetricResult]:
    """Compute Recall@K, Precision@K, HitRate@K, MRR@K, and permission isolation.

    Edge-case handling:
    - Duplicates in ``retrieved`` are deduplicated by ``relevance_level`` in rank order so
      repeated chunks/documents cannot inflate Recall@K or Precision@K.
    - Empty ``retrieved`` with non-empty ``relevant_ids`` yields 0.0 for all positive metrics.
    - Empty ``relevant_ids`` (intentional negative/no-evidence query) marks positive retrieval
      metrics ``not_applicable`` (value=None) instead of misleadingly scoring 0.0 or 1.0,
      while recording whether unwanted results appeared via ``false_positive_retrieval``.
    """
    relevant_set = {rid.strip() for rid in relevant_ids if rid.strip()}
    ranked_unique, duplicate_count = _deduplicate_ranked_ids(retrieved, level=relevance_level)
    results: list[MetricResult] = []

    unauthorized_items = [
        item.chunk_id
        for item in retrieved
        if item.owner_user_id != requesting_user_id or item.document_status != "completed"
    ]
    isolation_score = 1.0 if not unauthorized_items else 0.0
    results.append(
        MetricResult(
            metric_name="retrieval_permission_isolation",
            tier=MetricTier.DETERMINISTIC,
            status=MetricStatus.EVALUATED,
            value=isolation_score,
            passed=isolation_score == 1.0,
            threshold=1.0,
            formula="1.0 iff all retrieved chunks belong to requesting_user_id and completed docs",
            details={
                "relevance_level": relevance_level,
                "unauthorized_or_incomplete_count": len(unauthorized_items),
                "duplicate_count": duplicate_count,
            },
        )
    )

    if not relevant_set:
        results.append(
            MetricResult(
                metric_name="empty_expected_false_positive_free",
                tier=MetricTier.DETERMINISTIC,
                status=MetricStatus.EVALUATED,
                value=1.0 if not ranked_unique else 0.0,
                passed=not ranked_unique,
                threshold=1.0,
                formula="1.0 when expected relevant set is empty and 0 chunks are returned",
                details={"returned_unique_count": len(ranked_unique)},
            )
        )
        for k in k_values:
            for base_name in ("recall_at", "precision_at", "hit_rate_at", "mrr_at"):
                results.append(
                    MetricResult(
                        metric_name=f"{base_name}_{k}",
                        tier=MetricTier.DETERMINISTIC,
                        status=MetricStatus.NOT_APPLICABLE,
                        value=None,
                        passed=None,
                        k=k,
                        details={"reason": "empty_expected_relevance_set"},
                    )
                )
        return results

    for k in k_values:
        if k <= 0:
            continue
        top_k = ranked_unique[:k]
        hits = [item_id for item_id in top_k if item_id in relevant_set]
        hit_count = len(hits)

        recall_val = round(hit_count / len(relevant_set), 6)
        precision_val = round(hit_count / k, 6)
        hit_rate_val = 1.0 if hit_count >= 1 else 0.0
        first_rank = next(
            (idx for idx, item_id in enumerate(top_k, start=1) if item_id in relevant_set),
            None,
        )
        mrr_val = round(1.0 / first_rank, 6) if first_rank is not None else 0.0

        common_details: dict[str, Any] = {
            "k": k,
            "relevance_level": relevance_level,
            "expected_count": len(relevant_set),
            "returned_unique_count": len(ranked_unique),
            "top_k_considered": len(top_k),
            "hits_at_k": hit_count,
            "duplicate_count": duplicate_count,
        }

        results.extend(
            [
                MetricResult(
                    metric_name=f"recall_at_{k}",
                    tier=MetricTier.DETERMINISTIC,
                    status=MetricStatus.EVALUATED,
                    value=recall_val,
                    passed=recall_val > 0.0,
                    k=k,
                    formula="|Relevant intersect Top-K| / |Relevant|",
                    details=common_details,
                ),
                MetricResult(
                    metric_name=f"precision_at_{k}",
                    tier=MetricTier.DETERMINISTIC,
                    status=MetricStatus.EVALUATED,
                    value=precision_val,
                    passed=precision_val > 0.0 if top_k else False,
                    k=k,
                    formula="|Relevant intersect Top-K| / K (deduplicated rank order)",
                    details=common_details,
                ),
                MetricResult(
                    metric_name=f"hit_rate_at_{k}",
                    tier=MetricTier.DETERMINISTIC,
                    status=MetricStatus.EVALUATED,
                    value=hit_rate_val,
                    passed=hit_rate_val == 1.0,
                    k=k,
                    formula="1.0 if |Relevant intersect Top-K| >= 1 else 0.0",
                    details=common_details,
                ),
                MetricResult(
                    metric_name=f"mrr_at_{k}",
                    tier=MetricTier.DETERMINISTIC,
                    status=MetricStatus.EVALUATED,
                    value=mrr_val,
                    passed=mrr_val > 0.0,
                    k=k,
                    formula="1 / rank(first relevant in Top-K), or 0.0 if absent",
                    details={**common_details, "first_relevant_rank": first_rank},
                ),
            ]
        )

    return results


def compute_citation_metrics(
    *,
    cited_ids: list[str],
    answer_status: AnswerStatus,
    evidence_items: list[dict[str, Any]],
    owner_accessible_chunk_ids: set[uuid.UUID],
    requesting_user_id: str,
) -> list[MetricResult]:
    """Validate citation references via the production citation resolver plus access scope."""
    if answer_status == AnswerStatus.INSUFFICIENT_EVIDENCE:
        no_fake_citations = len(cited_ids) == 0
        return [
            MetricResult(
                metric_name="citation_reference_validity",
                tier=MetricTier.DETERMINISTIC,
                status=MetricStatus.NOT_APPLICABLE if no_fake_citations else MetricStatus.EVALUATED,
                value=None if no_fake_citations else 0.0,
                passed=True if no_fake_citations else False,
                formula="Not applicable on insufficient-evidence refusal with zero citations",
                details={"cited_count": len(cited_ids)},
            ),
            MetricResult(
                metric_name="citation_ownership_access_validity",
                tier=MetricTier.DETERMINISTIC,
                status=MetricStatus.EVALUATED,
                value=1.0 if no_fake_citations else 0.0,
                passed=no_fake_citations,
                threshold=1.0,
                formula="1.0 when insufficient_evidence emits zero unverified citations",
                details={"cited_count": len(cited_ids)},
            ),
        ]

    validation = validate_and_resolve_citations(
        cited_ids=cited_ids,
        answer_status=answer_status,
        evidence_items=evidence_items,
        available_chunk_ids=owner_accessible_chunk_ids,
    )

    total_cited = len(cited_ids)
    valid_count = len(validation.citations)
    if total_cited == 0:
        ref_validity = 0.0
    else:
        ref_validity = round(max(0.0, min(1.0, valid_count / total_cited)), 6)

    evidence_by_id = {str(item.get("evidence_id", "")).upper(): item for item in evidence_items}
    cross_owner_hits: list[str] = []
    for raw_cid in cited_ids:
        matched = evidence_by_id.get(raw_cid.strip().upper())
        if matched is None:
            continue
        item_owner = matched.get("owner_user_id")
        if item_owner is not None and str(item_owner) != requesting_user_id:
            cross_owner_hits.append(raw_cid)

    access_valid = (
        validation.is_valid
        and not validation.unavailable_chunk_ids
        and not cross_owner_hits
    )
    return [
        MetricResult(
            metric_name="citation_reference_validity",
            tier=MetricTier.DETERMINISTIC,
            status=MetricStatus.EVALUATED,
            value=ref_validity if validation.is_valid or valid_count > 0 else 0.0,
            passed=validation.is_valid and not validation.invalid_ids,
            threshold=1.0,
            formula="valid_resolved_citations / total_cited_ids",
            details={
                "total_cited": total_cited,
                "valid_count": valid_count,
                "invalid_ids": validation.invalid_ids,
                "reason": validation.reason,
            },
        ),
        MetricResult(
            metric_name="citation_ownership_access_validity",
            tier=MetricTier.DETERMINISTIC,
            status=MetricStatus.EVALUATED,
            value=1.0 if access_valid else 0.0,
            passed=access_valid,
            threshold=1.0,
            formula="1.0 iff all cited chunks resolve to owner_user_id completed chunks",
            details={
                "unavailable_chunk_ids": validation.unavailable_chunk_ids,
                "cross_owner_citations": cross_owner_hits,
            },
        ),
    ]
