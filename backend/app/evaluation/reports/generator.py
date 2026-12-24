"""Report aggregation, threshold evaluation, baseline diffing, and Markdown rendering."""

from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path
from typing import Any, Literal

from app.evaluation.schemas import (
    AggregateMetricSummary,
    BaselineComparison,
    BaselineDeltaItem,
    CaseEvaluationResult,
    EvalCategory,
    EvalRunStatus,
    EvaluationReport,
    MetricResult,
    MetricStatus,
    MetricTier,
    ThresholdConfig,
)


def aggregate_case_metrics(
    case_results: list[CaseEvaluationResult],
    *,
    thresholds: ThresholdConfig | None = None,
) -> list[AggregateMetricSummary]:
    """Aggregate case metrics without conflating unknown/not_applicable counts with zeroes."""
    grouped: dict[str, list[MetricResult]] = defaultdict(list)
    for case in case_results:
        for metric in case.metrics:
            grouped[metric.metric_name].append(metric)

    th_map = thresholds.min_metric_means if thresholds is not None else {}
    summaries: list[AggregateMetricSummary] = []

    for metric_name in sorted(grouped.keys()):
        items = grouped[metric_name]
        tier: MetricTier = items[0].tier
        formula = next((m.formula for m in items if m.formula), None)
        limitation = next((m.limitation for m in items if m.limitation), None)

        eval_vals = [
            m.value
            for m in items
            if m.status == MetricStatus.EVALUATED and m.value is not None
        ]
        eval_passes = [
            m.passed
            for m in items
            if m.status == MetricStatus.EVALUATED and m.passed is not None
        ]
        na_cnt = sum(1 for m in items if m.status == MetricStatus.NOT_APPLICABLE)
        unk_cnt = sum(1 for m in items if m.status in (MetricStatus.UNKNOWN, MetricStatus.ERROR))
        skip_cnt = sum(1 for m in items if m.status == MetricStatus.SKIPPED)

        mean_val = round(sum(eval_vals) / len(eval_vals), 6) if eval_vals else None
        min_val = round(min(eval_vals), 6) if eval_vals else None
        max_val = round(max(eval_vals), 6) if eval_vals else None
        pass_rate = (
            round(sum(1 for p in eval_passes if p) / len(eval_passes), 6)
            if eval_passes
            else None
        )

        threshold_val = th_map.get(metric_name)
        threshold_passed: bool | None = None
        if threshold_val is not None:
            threshold_passed = (mean_val >= threshold_val) if mean_val is not None else False

        summaries.append(
            AggregateMetricSummary(
                metric_name=metric_name,
                tier=tier,
                evaluated_count=len(eval_vals),
                not_applicable_count=na_cnt,
                unknown_count=unk_cnt,
                skipped_count=skip_cnt,
                mean_value=mean_val,
                min_value=min_val,
                max_value=max_val,
                pass_rate=pass_rate,
                threshold=threshold_val,
                threshold_passed=threshold_passed,
                formula=formula,
                limitation=limitation,
            )
        )

    return summaries


def evaluate_thresholds(
    *,
    case_results: list[CaseEvaluationResult],
    aggregate_metrics: list[AggregateMetricSummary],
    thresholds: ThresholdConfig,
) -> tuple[EvalRunStatus, list[str]]:
    """Evaluate pass/fail gates while treating unknown required metrics strictly."""
    failures: list[str] = []
    total = len(case_results)
    passed = sum(1 for c in case_results if c.passed)
    pass_rate = (passed / total) if total > 0 else 0.0

    if pass_rate < thresholds.min_case_pass_rate:
        failures.append(
            f"case_pass_rate={pass_rate:.4f} below "
            f"min_case_pass_rate={thresholds.min_case_pass_rate:.4f}"
        )

    if thresholds.fail_on_security_failure:
        failed_sec = [
            c.case_id
            for c in case_results
            if c.category == EvalCategory.SECURITY and not c.passed
        ]
        if failed_sec:
            failures.append(f"security cases failed: {', '.join(failed_sec)}")

    for agg in aggregate_metrics:
        if agg.threshold is not None:
            if agg.mean_value is None:
                failures.append(
                    f"metric '{agg.metric_name}' required threshold >= {agg.threshold:.4f} "
                    "but has no evaluated score"
                )
            elif agg.mean_value < agg.threshold:
                failures.append(
                    f"metric '{agg.metric_name}' mean={agg.mean_value:.4f} "
                    f"below threshold={agg.threshold:.4f}"
                )
        if thresholds.fail_on_unknown_required and agg.unknown_count > 0:
            failures.append(
                f"metric '{agg.metric_name}' has {agg.unknown_count} unknown/error entries"
            )

    status = EvalRunStatus.THRESHOLD_FAILED if failures else EvalRunStatus.COMPLETED
    return status, failures


def compare_reports(
    *,
    current: EvaluationReport,
    baseline_raw: dict[str, Any] | EvaluationReport,
    regression_tolerance: float = 0.001,
) -> BaselineComparison:
    """Compare current report metrics against a saved baseline report JSON."""
    baseline = (
        baseline_raw
        if isinstance(baseline_raw, EvaluationReport)
        else EvaluationReport.model_validate(baseline_raw)
    )
    base_by_name = {m.metric_name: m for m in baseline.aggregate_metrics}
    curr_by_name = {m.metric_name: m for m in current.aggregate_metrics}
    all_names = sorted(set(base_by_name.keys()) | set(curr_by_name.keys()))

    deltas: list[BaselineDeltaItem] = []
    regressions: list[str] = []

    for name in all_names:
        b_item = base_by_name.get(name)
        c_item = curr_by_name.get(name)
        b_mean = b_item.mean_value if b_item is not None else None
        c_mean = c_item.mean_value if c_item is not None else None
        if b_mean is None or c_mean is None:
            deltas.append(
                BaselineDeltaItem(
                    metric_name=name,
                    baseline_mean=b_mean,
                    current_mean=c_mean,
                    delta=None,
                    status="unknown",
                )
            )
            continue
        diff = round(c_mean - b_mean, 6)
        status: Literal["improved", "regressed", "unchanged", "unknown"]
        if diff < -regression_tolerance:
            status = "regressed"
            regressions.append(f"{name}: {b_mean:.4f} -> {c_mean:.4f} ({diff:+.4f})")
        elif diff > regression_tolerance:
            status = "improved"
        else:
            status = "unchanged"
        deltas.append(
            BaselineDeltaItem(
                metric_name=name,
                baseline_mean=b_mean,
                current_mean=c_mean,
                delta=diff,
                status=status,
            )
        )

    return BaselineComparison(
        baseline_run_id=baseline.evaluation_run_id,
        baseline_dataset_versions=dict(baseline.dataset_versions),
        pass_rate_delta=round(current.case_pass_rate - baseline.case_pass_rate, 6),
        metric_deltas=deltas,
        regressions=regressions,
    )


def render_markdown_report(report: EvaluationReport) -> str:
    """Generate a human-readable Markdown evaluation report with clear limitations."""
    lines: list[str] = [
        f"# Phase 9 Offline Evaluation Report (`{report.evaluation_run_id}`)",
        "",
        f"- **Status:** `{report.status.value}`",
        f"- **Generated At:** `{report.generated_at}`",
        f"- **Code Revision:** `{report.code_revision or 'unavailable'}`",
        f"- **Offline Only:** `{report.offline_only}` | "
        f"**Live LLM Used:** `{report.live_llm_used}`",
        f"- **Datasets:** `{', '.join(f'{k}@v{v}' for k, v in report.dataset_versions.items())}`",
        f"- **Checksums (SHA-256):** `{json.dumps(report.dataset_checksums, sort_keys=True)}`",
        f"- **K Values:** `{report.k_values}`",
        (
            f"- **Cases:** `{report.passed_cases}/{report.total_cases}` "
            f"passed (`{report.case_pass_rate:.2%}`)"
        ),
        (
            f"- **Telemetry:** `trace_id={report.telemetry.trace_id}`, "
            f"`total_tokens={report.telemetry.total_tokens}` (null = unavailable), "
            f"`estimated_cost_usd={report.telemetry.estimated_cost_usd}`, "
            f"`langfuse_exported={report.telemetry.langfuse_exported}`"
        ),
        "",
    ]

    if report.threshold_failures:
        lines.append("## Threshold Failures")
        for item in report.threshold_failures:
            lines.append(f"- {item}")
        lines.append("")

    lines.extend(
        [
            "## Aggregate Metrics",
            "",
            "| Metric | Tier | Evaluated | N/A | Unknown/Skip | Mean | Pass Rate | Gate |",
            "|---|---|---:|---:|---:|---:|---:|---|",
        ]
    )
    for m in report.aggregate_metrics:
        mean_str = f"{m.mean_value:.4f}" if m.mean_value is not None else "unknown/n.a."
        pr_str = f"{m.pass_rate:.2%}" if m.pass_rate is not None else "n/a"
        gate_str = (
            "PASS"
            if m.threshold_passed is True
            else ("FAIL" if m.threshold_passed is False else "-")
        )
        lines.append(
            f"| `{m.metric_name}` | `{m.tier.value}` | {m.evaluated_count} | "
            f"{m.not_applicable_count} | {m.unknown_count + m.skipped_count} | "
            f"{mean_str} | {pr_str} | {gate_str} |"
        )
    lines.append("")

    failed_cases = [c for c in report.case_results if not c.passed]
    lines.append("## Failures")
    if not failed_cases:
        lines.append("- None (all evaluated cases passed).")
    else:
        for case in failed_cases:
            bad = [
                f"{m.metric_name}={m.value}"
                for m in case.metrics
                if m.passed is False
            ]
            lines.append(
                f"- `{case.case_id}` ({case.category.value}/{case.subcategory}): {', '.join(bad)}"
            )
    lines.append("")

    if report.baseline_comparison is not None:
        comp = report.baseline_comparison
        lines.extend(
            [
                "## Baseline Comparison",
                f"- **Baseline Run ID:** `{comp.baseline_run_id}`",
                f"- **Pass Rate Delta:** `{comp.pass_rate_delta:+.4f}`"
                if comp.pass_rate_delta is not None
                else "- **Pass Rate Delta:** `unknown`",
            ]
        )
        if comp.regressions:
            lines.append("- **Regressions:** " + "; ".join(comp.regressions))
        else:
            lines.append("- **Regressions:** None")
        lines.append("")

    if report.limitations:
        lines.append("## Known Limitations")
        for note in report.limitations:
            lines.append(f"- {note}")
        lines.append("")

    return "\n".join(lines)


def write_report_artifacts(
    report: EvaluationReport,
    *,
    json_path: str | Path | None = None,
    markdown_path: str | Path | None = None,
) -> tuple[Path | None, Path | None]:
    """Write deterministic JSON and Markdown evaluation reports to disk."""
    written_json: Path | None = None
    written_md: Path | None = None

    if json_path is not None:
        target = Path(json_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(report.model_dump_json(indent=2), encoding="utf-8")
        written_json = target

    if markdown_path is not None:
        target_md = Path(markdown_path)
        target_md.parent.mkdir(parents=True, exist_ok=True)
        target_md.write_text(render_markdown_report(report), encoding="utf-8")
        written_md = target_md

    return written_json, written_md
