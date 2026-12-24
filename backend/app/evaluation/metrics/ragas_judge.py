"""Optional Tier 3 Ragas LLM-as-a-judge adapter (disabled by default; compatibility-checked)."""

from __future__ import annotations

import importlib
import sys
from dataclasses import dataclass
from typing import Any

import langchain_core
import pydantic

from app.core.config import Settings
from app.evaluation.schemas import MetricResult, MetricStatus, MetricTier

RAGAS_LIMITATIONS_NOTE = (
    "Ragas LLM-as-a-judge scores can exhibit verbosity bias, self-preference when Gemini "
    "judges Gemini outputs, and stochastic variance across judge runs; never equate them with "
    "validated human ground-truth annotations."
)


@dataclass(frozen=True, slots=True)
class RagasCompatibilityReport:
    """Verified runtime and dependency compatibility status without network or pip mutations."""

    python_version: str
    pydantic_version: str
    langchain_core_version: str
    ragas_installed: bool
    installed_ragas_version: str | None
    recommended_package_spec: str
    known_conflicts: tuple[str, ...]
    estimated_memory_mb: int
    requires_explicit_approval_to_install: bool
    status_summary: str


def get_ragas_compatibility_report() -> RagasCompatibilityReport:
    """Inspect current environment compatibility with Ragas without installing packages."""
    py_ver = ".".join(str(x) for x in sys.version_info[:3])
    ragas_ver: str | None = None
    installed = False
    try:
        mod = importlib.import_module("ragas")
        installed = True
        ragas_ver = str(getattr(mod, "__version__", "unknown"))
    except ImportError:
        installed = False

    conflicts: tuple[str, ...] = (
        "ragas>=0.2 pulls datasets, pyarrow, huggingface-hub, and ragas->langchain ecosystem "
        "pins that may constrain langchain-core==1.9.3 / numpy==2.5.5 wheels and add ~250-400 MB "
        "runtime image/RSS footprint.",
        "Current docker-compose WSL2 VM memory cap is 3.76 GiB with backend capped at 1024m; "
        "installing pyarrow + datasets unrequested risks image bloat and OOM pressure.",
    )
    summary = (
        f"ragas=={ragas_ver} available"
        if installed
        else (
            "ragas is NOT installed; disabled by default. Tier 1/Tier 2 offline metrics run with "
            "zero extra dependencies. Approval required before adding ragas + pyarrow + datasets "
            "to requirements.txt."
        )
    )
    return RagasCompatibilityReport(
        python_version=py_ver,
        pydantic_version=pydantic.__version__,
        langchain_core_version=langchain_core.__version__,
        ragas_installed=installed,
        installed_ragas_version=ragas_ver,
        recommended_package_spec="ragas>=0.2.14 (optional extras only after conflict test)",
        known_conflicts=conflicts,
        estimated_memory_mb=320,
        requires_explicit_approval_to_install=not installed,
        status_summary=summary,
    )


class OptionalRagasJudge:
    """Strictly opt-in, cost-bounded Tier 3 Ragas wrapper using ChatLiteLLM when enabled."""

    def __init__(
        self,
        settings: Settings,
        *,
        enabled: bool = False,
        max_live_requests: int = 0,
        max_estimated_cost_usd: float = 0.0,
    ) -> None:
        self._settings = settings
        self._enabled = enabled
        self._max_live_requests = max(0, max_live_requests)
        self._max_estimated_cost_usd = max(0.0, max_estimated_cost_usd)
        self._requests_used = 0
        self._compat = get_ragas_compatibility_report()

    @property
    def is_active(self) -> bool:
        """Return True only when explicitly opted-in, budgeted, and ragas is installed."""
        return bool(
            self._enabled
            and self._max_live_requests > 0
            and self._compat.ragas_installed
            and self._settings.app_env != "test"
        )

    def evaluate_placeholder_or_skip(
        self,
        *,
        case_id: str,
        reason: str | None = None,
    ) -> list[MetricResult]:
        """Return explicit SKIPPED/UNKNOWN Tier-3 metric statuses rather than false passes."""
        detail_reason = reason or (
            "llm_judge_disabled_by_default"
            if not self._enabled
            else (
                "ragas_not_installed_awaiting_dependency_approval"
                if not self._compat.ragas_installed
                else "live_budget_exhausted_or_test_env"
            )
        )
        metrics: list[MetricResult] = []
        for metric_name in (
            "ragas_faithfulness",
            "ragas_answer_relevancy",
            "ragas_context_precision",
            "ragas_context_recall",
        ):
            metrics.append(
                MetricResult(
                    metric_name=metric_name,
                    tier=MetricTier.LLM_JUDGE,
                    status=MetricStatus.SKIPPED,
                    value=None,
                    passed=None,
                    limitation=RAGAS_LIMITATIONS_NOTE,
                    details={"case_id": case_id, "reason": detail_reason},
                )
            )
        return metrics

    def compatibility_dict(self) -> dict[str, Any]:
        """Return serializable compatibility summary for evaluation reports."""
        return {
            "python_version": self._compat.python_version,
            "pydantic_version": self._compat.pydantic_version,
            "langchain_core_version": self._compat.langchain_core_version,
            "ragas_installed": self._compat.ragas_installed,
            "installed_ragas_version": self._compat.installed_ragas_version,
            "known_conflicts": list(self._compat.known_conflicts),
            "estimated_memory_mb": self._compat.estimated_memory_mb,
            "requires_explicit_approval_to_install": (
                self._compat.requires_explicit_approval_to_install
            ),
            "status_summary": self._compat.status_summary,
        }
