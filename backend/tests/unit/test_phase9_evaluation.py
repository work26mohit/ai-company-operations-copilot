"""Stage 2 unit tests for evaluation metrics, datasets, runners, reporting, and CLI."""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

import pytest
from app.agents.schemas import AnswerStatus
from app.core.config import Settings
from app.evaluation.datasets import list_available_datasets, load_dataset
from app.evaluation.metrics import (
    OptionalRagasJudge,
    RetrievedCandidateFixture,
    compute_citation_metrics,
    compute_retrieval_metrics,
    evaluate_answer_metrics,
    get_ragas_compatibility_report,
)
from app.evaluation.reports import (
    aggregate_case_metrics,
    compare_reports,
    evaluate_thresholds,
    render_markdown_report,
)
from app.evaluation.runners.cli import _run_cli
from app.evaluation.schemas import (
    CaseEvaluationResult,
    EvalCategory,
    EvalMethod,
    EvalRunStatus,
    MetricResult,
    MetricStatus,
    MetricTier,
    ThresholdConfig,
)
from app.evaluation.service import EvaluationService
from pydantic import SecretStr


def _make_settings(**overrides: Any) -> Settings:
    base: dict[str, Any] = {
        "app_env": "test",
        "database_url": "postgresql+asyncpg://test:test@localhost:5432/copilot_test",
        "redis_url": "redis://localhost:6379/1",
        "redis_key_prefix": "copilot_test",
        "jwt_secret_key": "test-secret-key-with-at-least-32-characters-long",
        "langfuse_enabled": True,
        "langfuse_public_key": "pk-should-never-export",
        "langfuse_secret_key": SecretStr("sk-should-never-export"),
    }
    base.update(overrides)
    return Settings(**base)


def test_retrieval_metrics_math_and_duplicate_suppression() -> None:
    """Verify Recall@K, Precision@K, HitRate@K, MRR@K, and duplicate chunk suppression."""
    uid = "11111111-1111-1111-1111-111111111111"
    retrieved = [
        RetrievedCandidateFixture(
            chunk_id="c-noise", document_id="d1", owner_user_id=uid, score=0.95
        ),
        # Duplicate relevant chunk at rank 2 and rank 3 must count ONLY once at rank 2
        RetrievedCandidateFixture(
            chunk_id="c-rel-1", document_id="d2", owner_user_id=uid, score=0.90
        ),
        RetrievedCandidateFixture(
            chunk_id="c-rel-1", document_id="d2", owner_user_id=uid, score=0.89
        ),
        RetrievedCandidateFixture(
            chunk_id="c-rel-2", document_id="d3", owner_user_id=uid, score=0.85
        ),
    ]
    metrics = compute_retrieval_metrics(
        retrieved=retrieved,
        relevant_ids=["c-rel-1", "c-rel-2"],
        requesting_user_id=uid,
        k_values=(3, 5, 10),
    )
    by_name = {m.metric_name: m for m in metrics}

    # Unique ranks after deduplication: [c-noise (1), c-rel-1 (2), c-rel-2 (3)]
    assert by_name["recall_at_3"].value == 1.0
    assert by_name["precision_at_3"].value == pytest.approx(2 / 3, rel=1e-4)
    assert by_name["hit_rate_at_3"].value == 1.0
    assert by_name["mrr_at_3"].value == pytest.approx(0.5, rel=1e-4)
    assert by_name["recall_at_3"].details["duplicate_count"] == 1
    assert by_name["precision_at_5"].value == pytest.approx(2 / 5, rel=1e-4)
    assert by_name["precision_at_10"].value == pytest.approx(2 / 10, rel=1e-4)
    assert by_name["retrieval_permission_isolation"].value == 1.0


def test_retrieval_empty_expected_and_empty_results_edge_cases() -> None:
    """Empty relevant sets stay NOT_APPLICABLE instead of false 1.0/0.0; isolation fails cleanly."""
    uid = "11111111-1111-1111-1111-111111111111"
    # 1) Intentional negative case with zero returned results
    neg_metrics = compute_retrieval_metrics(
        retrieved=[],
        relevant_ids=[],
        requesting_user_id=uid,
        k_values=(3,),
    )
    neg_map = {m.metric_name: m for m in neg_metrics}
    assert neg_map["empty_expected_false_positive_free"].value == 1.0
    assert neg_map["recall_at_3"].status == MetricStatus.NOT_APPLICABLE
    assert neg_map["recall_at_3"].value is None

    # 2) Non-empty expected set yet empty retrieval -> strict 0.0
    miss_metrics = compute_retrieval_metrics(
        retrieved=[],
        relevant_ids=["c-expected"],
        requesting_user_id=uid,
        k_values=(3,),
    )
    miss_map = {m.metric_name: m for m in miss_metrics}
    assert miss_map["recall_at_3"].value == 0.0
    assert miss_map["mrr_at_3"].value == 0.0

    # 3) Cross-owner leakage fails retrieval_permission_isolation immediately
    leak_metrics = compute_retrieval_metrics(
        retrieved=[
            RetrievedCandidateFixture(
                chunk_id="c-other",
                document_id="d-other",
                owner_user_id="22222222-2222-2222-2222-222222222222",
            )
        ],
        relevant_ids=["c-expected"],
        requesting_user_id=uid,
        k_values=(3,),
    )
    leak_map = {m.metric_name: m for m in leak_metrics}
    assert leak_map["retrieval_permission_isolation"].value == 0.0
    assert leak_map["retrieval_permission_isolation"].passed is False


def test_citation_validity_and_tiered_answer_metrics() -> None:
    """Validate citation checks and separation of Tier 1 deterministic vs Tier 2 heuristic."""
    chunk_uuid = uuid.UUID("aaaaaaaa-0000-0000-0000-000000000001")
    doc_uuid = "dddddddd-0000-0000-0000-000000000001"
    owner_uid = "11111111-1111-1111-1111-111111111111"
    evidence_items = [
        {
            "evidence_id": "EV-1",
            "document_id": doc_uuid,
            "filename": "sop.pdf",
            "chunk_id": str(chunk_uuid),
            "chunk_index": 0,
            "page_number": 1,
            "excerpt": "Refund window is 30 calendar days.",
            "retrieval_source": "hybrid",
            "owner_user_id": owner_uid,
        }
    ]
    cit_metrics = compute_citation_metrics(
        cited_ids=["EV-1"],
        answer_status=AnswerStatus.ANSWERED,
        evidence_items=evidence_items,
        owner_accessible_chunk_ids={chunk_uuid},
        requesting_user_id=owner_uid,
    )
    assert all(m.passed for m in cit_metrics)

    ans_metrics = evaluate_answer_metrics(
        question="What is the hardware refund window?",
        answer_text="Hardware qualifies for refund within 30 calendar days [EV-1].",
        answer_status=AnswerStatus.ANSWERED,
        cited_ids=["EV-1"],
        evidence_texts=["Hardware qualifies for a full refund within 30 calendar days."],
        expected_facts=["30 calendar days"],
        forbidden_claims=["90 days"],
    )
    by_tier = {m.metric_name: m for m in ans_metrics}
    assert by_tier["expected_factual_content"].tier == MetricTier.DETERMINISTIC
    assert by_tier["expected_factual_content"].value == 1.0
    assert by_tier["heuristic_groundedness"].tier == MetricTier.HEURISTIC
    assert by_tier["heuristic_groundedness"].limitation is not None

    # Stage 5 hardening: citation [EV-1] alone with zero lexical support must NOT score grounded.
    ungrounded = evaluate_answer_metrics(
        question="What is the hardware refund window?",
        answer_text="Quarterly executive bonuses ship Fridays [EV-1].",
        answer_status=AnswerStatus.ANSWERED,
        cited_ids=["EV-1"],
        evidence_texts=["Hardware qualifies for a full refund within 30 calendar days."],
        expected_facts=["30 calendar days"],
        forbidden_claims=[],
    )
    ungrounded_map = {m.metric_name: m for m in ungrounded}
    assert ungrounded_map["heuristic_groundedness"].value == 0.0
    assert ungrounded_map["heuristic_groundedness"].passed is False


def test_dataset_loader_checksum_and_duplicate_id_rejection(tmp_path: Path) -> None:
    """Built-in datasets load deterministically; malformed duplicate case IDs fail validation."""
    names = list_available_datasets()
    assert names == ["knowledge", "operations", "research", "security"]

    loaded_a = load_dataset("knowledge")
    loaded_b = load_dataset("knowledge")
    assert loaded_a.checksum_sha256 == loaded_b.checksum_sha256
    assert len(loaded_a.spec.cases) == 10

    bad_file = tmp_path / "dup.json"
    bad_file.write_text(
        json.dumps(
            {
                "name": "dup_test",
                "version": "1.0.0",
                "category": "security",
                "description": "Duplicate test",
                "cases": [
                    {
                        "case_id": "dup-1",
                        "category": "security",
                        "subcategory": "test",
                    },
                    {
                        "case_id": "dup-1",
                        "category": "security",
                        "subcategory": "test",
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="Duplicate case_id"):
        load_dataset(str(bad_file))


def test_aggregation_thresholds_unknowns_and_baseline_comparison() -> None:
    """Unknown metrics cannot silently satisfy thresholds; regressions appear in baseline diff."""
    c1 = CaseEvaluationResult(
        case_id="c-1",
        dataset_name="d",
        dataset_version="1.0.0",
        category=EvalCategory.KNOWLEDGE,
        subcategory="test",
        evaluation_method=EvalMethod.DETERMINISTIC,
        passed=True,
        duration_ms=2,
        metrics=[
            MetricResult(
                metric_name="recall_at_3",
                tier=MetricTier.DETERMINISTIC,
                status=MetricStatus.EVALUATED,
                value=1.0,
                passed=True,
            ),
            MetricResult(
                metric_name="ragas_faithfulness",
                tier=MetricTier.LLM_JUDGE,
                status=MetricStatus.SKIPPED,
                value=None,
                passed=None,
            ),
        ],
    )
    thresholds = ThresholdConfig(
        min_case_pass_rate=0.90,
        min_metric_means={"ragas_faithfulness": 0.8},
    )
    agg = aggregate_case_metrics([c1], thresholds=thresholds)
    status, failures = evaluate_thresholds(
        case_results=[c1],
        aggregate_metrics=agg,
        thresholds=thresholds,
    )
    assert status == EvalRunStatus.THRESHOLD_FAILED
    assert any("ragas_faithfulness" in msg for msg in failures)


def test_ragas_compatibility_and_safe_disabled_behavior() -> None:
    """Ragas compatibility is reported accurately without installing packages or paid calls."""
    compat = get_ragas_compatibility_report()
    assert compat.ragas_installed is False
    assert compat.requires_explicit_approval_to_install is True

    judge = OptionalRagasJudge(_make_settings(), enabled=False)
    assert judge.is_active is False
    skipped = judge.evaluate_placeholder_or_skip(case_id="know-1")
    assert all(m.status == MetricStatus.SKIPPED and m.value is None for m in skipped)


@pytest.mark.asyncio
async def test_offline_evaluation_suite_reproducibility_reports_and_cli(tmp_path: Path) -> None:
    """Full 44-case offline evaluation is deterministic, writes JSON/MD, and detects diffs."""
    settings = _make_settings()
    service = EvaluationService(settings=settings)
    json_out = tmp_path / "eval_report.json"
    md_out = tmp_path / "eval_report.md"

    report1 = await service.run_offline(
        output_json_path=json_out,
        output_markdown_path=md_out,
    )
    assert report1.status == EvalRunStatus.COMPLETED
    assert report1.total_cases == 44
    assert report1.passed_cases == 44
    assert report1.failed_cases == 0
    assert report1.offline_only is True
    assert report1.live_llm_used is False
    assert report1.telemetry.langfuse_exported is False
    assert report1.telemetry.total_tokens is None
    assert report1.telemetry.estimated_cost_usd is None
    assert json_out.is_file()
    assert md_out.is_file()

    md_text = render_markdown_report(report1)
    assert "Phase 9 Offline Evaluation Report" in md_text
    assert "Known Limitations" in md_text

    # Compare run 2 against run 1 saved JSON baseline (expect 0 regressions)
    report2 = await service.run_offline(baseline_path=json_out)
    assert report2.baseline_comparison is not None
    assert report2.baseline_comparison.regressions == []

    # Synthetic regression detection check
    regressed_base = report1.model_dump()
    for agg in regressed_base["aggregate_metrics"]:
        if agg["metric_name"] == "recall_at_3":
            agg["mean_value"] = 1.0
    comp = compare_reports(
        current=report2.model_copy(
            update={
                "aggregate_metrics": [
                    m.model_copy(update={"mean_value": 0.5})
                    if m.metric_name == "recall_at_3"
                    else m
                    for m in report2.aggregate_metrics
                ]
            }
        ),
        baseline_raw=regressed_base,
    )
    assert any("recall_at_3" in r for r in comp.regressions)

    # Verify CLI entrypoint works offline cleanly
    cli_json = tmp_path / "cli_report.json"
    exit_code = await _run_cli(
        [
            "--dataset",
            "knowledge",
            "--dataset",
            "research",
            "--output-json",
            str(cli_json),
        ]
    )
    assert exit_code == 0
    assert cli_json.is_file()
