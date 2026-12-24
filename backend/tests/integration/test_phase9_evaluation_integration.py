"""Stage 2 integration tests verifying offline evaluation inside isolated test config."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from app.evaluation.schemas import EvalCategory, EvalRunStatus, ThresholdConfig
from app.evaluation.service import EvaluationService
from app.observability import ObservabilityTracer
from tests.conftest import get_test_settings


@pytest.mark.asyncio
async def test_evaluation_service_full_offline_run_and_tracing_isolation(
    tmp_path: Path,
) -> None:
    """Verify full 44-case evaluation executes offline via isolated settings and traces cleanly."""
    settings = get_test_settings(data_dir=tmp_path / "eval_data")
    tracer = ObservabilityTracer(settings, emit_structured_logs=False)
    service = EvaluationService(settings=settings, tracer=tracer)

    json_path = tmp_path / "report.json"
    md_path = tmp_path / "report.md"

    report = await service.run_offline(
        thresholds=ThresholdConfig(
            min_case_pass_rate=1.0,
            min_metric_means={"retrieval_permission_isolation": 1.0},
            fail_on_security_failure=True,
        ),
        output_json_path=json_path,
        output_markdown_path=md_path,
    )

    assert report.status == EvalRunStatus.COMPLETED
    assert report.total_cases == 44
    assert report.passed_cases == 44
    assert report.live_llm_used is False
    assert report.telemetry.langfuse_exported is False

    # Verify Stage 1 ObservabilityTracer captured the evaluation trace with correlation
    spans = tracer.memory_sink.get_spans(trace_id=report.evaluation_run_id)
    assert len(spans) == 45  # 1 workflow root + 44 case child spans
    assert all(s.evaluation_run_id == report.evaluation_run_id for s in spans)

    # Verify JSON & Markdown artifacts are valid and free of secrets
    parsed = json.loads(json_path.read_text(encoding="utf-8"))
    assert parsed["dataset_versions"] == {
        "copilot_knowledge_eval": "1.0.0",
        "copilot_operations_and_hitl_eval": "1.0.0",
        "copilot_research_eval": "1.0.0",
        "copilot_security_eval": "1.0.0",
    }
    assert "dummy-test-gemini-key" not in md_path.read_text(encoding="utf-8")

    # Verify category filter works deterministically
    hitl_only = await service.run_offline(
        datasets=["operations"],
        category=EvalCategory.HITL,
    )
    assert hitl_only.total_cases == 8
    assert hitl_only.passed_cases == 8
