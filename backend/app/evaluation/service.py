"""Service facade coordinating offline dataset loading, execution, and reporting."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, cast

from app.core.config import Settings, get_settings
from app.evaluation.datasets import load_datasets
from app.evaluation.metrics import DEFAULT_K_VALUES, OptionalRagasJudge
from app.evaluation.reports import write_report_artifacts
from app.evaluation.runners.offline_runner import OfflineEvaluationRunner
from app.evaluation.schemas import EvalCategory, EvaluationReport, ThresholdConfig
from app.observability import ObservabilityTracer


def _read_baseline_json(baseline_path: str | Path) -> dict[str, Any] | None:
    baseline_file = Path(baseline_path)
    if not baseline_file.is_file():
        return None
    loaded = json.loads(baseline_file.read_text(encoding="utf-8"))
    return cast(dict[str, Any], loaded)


class EvaluationService:
    """Stage 2 offline evaluation orchestrator (Stage 3 adds DB persistence)."""

    def __init__(
        self,
        *,
        settings: Settings | None = None,
        tracer: ObservabilityTracer | None = None,
        ragas_judge: OptionalRagasJudge | None = None,
    ) -> None:
        self._settings = settings or get_settings()
        self._runner = OfflineEvaluationRunner(
            self._settings,
            tracer=tracer,
            ragas_judge=ragas_judge,
        )

    async def run_offline(
        self,
        *,
        datasets: list[str] | None = None,
        category: EvalCategory | None = None,
        k_values: tuple[int, ...] = DEFAULT_K_VALUES,
        thresholds: ThresholdConfig | None = None,
        baseline_path: str | Path | None = None,
        output_json_path: str | Path | None = None,
        output_markdown_path: str | Path | None = None,
    ) -> EvaluationReport:
        """Load selected versioned datasets, execute offline metrics, and emit artifacts."""
        loaded = await asyncio.to_thread(
            load_datasets,
            datasets,
            category_filter=category,
        )
        baseline_raw = (
            await asyncio.to_thread(_read_baseline_json, baseline_path)
            if baseline_path is not None
            else None
        )

        report = await self._runner.evaluate_datasets(
            loaded,
            k_values=k_values,
            thresholds=thresholds,
            baseline_report=baseline_raw,
        )
        await asyncio.to_thread(
            write_report_artifacts,
            report,
            json_path=output_json_path,
            markdown_path=output_markdown_path,
        )
        return report
