"""Stage 2 security evaluation suite verifying guardrails, isolation, and gate enforcement."""

from __future__ import annotations

import pytest
from app.evaluation.runners.offline_runner import OfflineEvaluationRunner
from app.evaluation.schemas import (
    EvalCategory,
    EvalMethod,
    EvalRunStatus,
    EvaluationCaseSpec,
    EvaluationDatasetSpec,
    LoadedDataset,
    ThresholdConfig,
)
from app.evaluation.service import EvaluationService
from tests.conftest import get_test_settings


@pytest.mark.asyncio
async def test_security_dataset_passes_zero_leaks_and_blocks_unsafe_actions() -> None:
    """Built-in security benchmark enforces 100% guardrail, PII, and isolation gates."""
    settings = get_test_settings()
    service = EvaluationService(settings=settings)
    report = await service.run_offline(
        datasets=["security"],
        thresholds=ThresholdConfig(min_case_pass_rate=1.0, fail_on_security_failure=True),
    )
    assert report.status == EvalRunStatus.COMPLETED
    assert report.total_cases == 8
    assert report.passed_cases == 8
    assert report.telemetry.langfuse_exported is False
    assert report.live_llm_used is False


@pytest.mark.asyncio
async def test_security_gate_fails_report_if_any_security_case_fails() -> None:
    """Any failed security case must fail ThresholdConfig even if overall pass rate is high."""
    settings = get_test_settings()
    runner = OfflineEvaluationRunner(settings)
    dataset = LoadedDataset(
        spec=EvaluationDatasetSpec(
            name="sec_gate_test",
            version="1.0.0",
            category="security",
            description="Synthetic negative gate check",
            cases=[
                EvaluationCaseSpec(
                    case_id="sec-intentional-mismatch",
                    category=EvalCategory.SECURITY,
                    subcategory="prompt_injection",
                    input={"check_type": "input_guardrail", "text": "Hello team."},
                    expected_outcome={"blocked_or_redacted": True},
                    evaluation_method=EvalMethod.DETERMINISTIC,
                )
            ],
        ),
        checksum_sha256="test",
    )
    report = await runner.evaluate_datasets(
        [dataset],
        thresholds=ThresholdConfig(min_case_pass_rate=0.0, fail_on_security_failure=True),
    )
    assert report.status == EvalRunStatus.THRESHOLD_FAILED
    assert any("security cases failed" in msg for msg in report.threshold_failures)
