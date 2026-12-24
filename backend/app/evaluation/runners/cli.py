"""CLI entrypoint for running deterministic Stage 2 evaluations offline."""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

from app.core.config import get_settings
from app.evaluation.datasets import list_available_datasets
from app.evaluation.schemas import EvalCategory, EvalRunStatus, ThresholdConfig
from app.evaluation.service import EvaluationService


def _parse_thresholds(raw_items: list[str], *, min_pass_rate: float) -> ThresholdConfig:
    metric_mins: dict[str, float] = {}
    for item in raw_items:
        if "=" not in item:
            raise ValueError(f"Invalid --threshold '{item}'; expected metric=value")
        name, raw_val = item.split("=", 1)
        metric_mins[name.strip()] = float(raw_val.strip())
    return ThresholdConfig(
        min_case_pass_rate=min_pass_rate,
        min_metric_means=metric_mins,
        fail_on_security_failure=True,
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.evaluation.runners.cli",
        description="Run Phase 9 offline deterministic evaluation suites.",
    )
    parser.add_argument(
        "--dataset",
        action="append",
        dest="datasets",
        help=(
            "Built-in dataset name or JSON file path (repeatable). "
            f"Built-in: {', '.join(list_available_datasets())}"
        ),
    )
    parser.add_argument(
        "--category",
        choices=[c.value for c in EvalCategory],
        default=None,
        help="Optional single category filter.",
    )
    parser.add_argument(
        "--k-values",
        default="3,5,10",
        help="Comma-separated K values for RAG retrieval metrics (default: 3,5,10).",
    )
    parser.add_argument(
        "--min-pass-rate",
        type=float,
        default=0.95,
        help="Minimum overall case pass rate required (default: 0.95).",
    )
    parser.add_argument(
        "--threshold",
        action="append",
        default=[],
        help="Per-metric minimum mean gate formatted as metric_name=0.90 (repeatable).",
    )
    parser.add_argument(
        "--baseline",
        default=None,
        help="Optional path to a saved JSON evaluation report for regression comparison.",
    )
    parser.add_argument(
        "--output-json",
        default=None,
        help="Path to write JSON evaluation report.",
    )
    parser.add_argument(
        "--output-md",
        default=None,
        help="Path to write Markdown evaluation report.",
    )
    parser.add_argument(
        "--allow-threshold-fail",
        action="store_true",
        help="Return exit code 0 even if threshold gates fail.",
    )
    return parser


async def _run_cli(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    k_vals = tuple(int(part.strip()) for part in args.k_values.split(",") if part.strip())
    thresholds = _parse_thresholds(args.threshold, min_pass_rate=args.min_pass_rate)
    category = EvalCategory(args.category) if args.category else None

    settings = get_settings()
    service = EvaluationService(settings=settings)
    report = await service.run_offline(
        datasets=args.datasets,
        category=category,
        k_values=k_vals,
        thresholds=thresholds,
        baseline_path=Path(args.baseline) if args.baseline else None,
        output_json_path=args.output_json,
        output_markdown_path=args.output_md,
    )
    print(
        f"[{report.status.value}] run_id={report.evaluation_run_id} "
        f"cases={report.passed_cases}/{report.total_cases} ({report.case_pass_rate:.2%})"
    )
    if report.threshold_failures:
        for msg in report.threshold_failures:
            print(f"THRESHOLD FAILURE: {msg}", file=sys.stderr)
    if report.status != EvalRunStatus.COMPLETED and not args.allow_threshold_fail:
        return 2
    return 0


def main() -> None:
    """CLI entrypoint wrapper."""
    raise SystemExit(asyncio.run(_run_cli()))


if __name__ == "__main__":
    main()
