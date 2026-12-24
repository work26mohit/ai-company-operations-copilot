"""Admin-only evaluation management and AI observability analytics API endpoints."""

from __future__ import annotations

import uuid
from datetime import date

from fastapi import APIRouter, Depends, Query, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.db.session import get_db
from app.dependencies.auth import require_admin
from app.dependencies.security import enforce_user_rate_limit
from app.models.evaluation import PersistedEvalRunStatus
from app.models.user import User
from app.schemas.evaluation import (
    AgentPerformanceAnalyticsResponse,
    EvaluationComparisonResponse,
    EvaluationDatasetListResponse,
    EvaluationReconcileResponse,
    EvaluationResultListResponse,
    EvaluationRunCreateRequest,
    EvaluationRunListResponse,
    EvaluationRunRead,
    LLMUsageAnalyticsResponse,
    LLMUsageEventListResponse,
    LLMUsageEventStatus,
    OverviewAnalyticsResponse,
    RAGQualityAnalyticsResponse,
)
from app.services.evaluation_persistence_service import EvaluationPersistenceService

router = APIRouter(prefix="/evaluations", tags=["evaluations"])


def _build_eval_service(
    *,
    request: Request,
    db: AsyncSession,
    settings: Settings,
) -> EvaluationPersistenceService:
    session_factory = getattr(request.app.state, "db_session_factory", None)
    tracer = getattr(request.app.state, "observability_tracer", None)
    return EvaluationPersistenceService(
        db=db,
        settings=settings,
        session_factory=session_factory,
        tracer=tracer,
    )


@router.get(
    "/datasets",
    response_model=EvaluationDatasetListResponse,
    summary="List registered versioned synthetic evaluation datasets (admin only, read-only)",
)
async def list_evaluation_datasets(
    request: Request,
    _: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> EvaluationDatasetListResponse:
    service = _build_eval_service(request=request, db=db, settings=settings)
    return await service.list_datasets()


@router.post(
    "/datasets/sync",
    response_model=EvaluationDatasetListResponse,
    summary="Explicitly register built-in versioned synthetic evaluation datasets (admin only)",
)
async def sync_evaluation_datasets(
    request: Request,
    current_user: User = Depends(
        enforce_user_rate_limit(
            "evaluation",
            lambda s: s.rate_limit_eval_per_window,
            require_admin_user=True,
        )
    ),
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> EvaluationDatasetListResponse:
    service = _build_eval_service(request=request, db=db, settings=settings)
    return await service.sync_datasets(user_id=current_user.id)


@router.post(
    "/runs",
    response_model=EvaluationRunRead,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Start or deduplicate an offline evaluation run (admin only)",
)
async def create_evaluation_run(
    request: Request,
    response: Response,
    payload: EvaluationRunCreateRequest,
    current_user: User = Depends(
        enforce_user_rate_limit(
            "evaluation",
            lambda s: s.rate_limit_eval_per_window,
            require_admin_user=True,
        )
    ),
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> EvaluationRunRead:
    service = _build_eval_service(request=request, db=db, settings=settings)
    run_read, created = await service.start_evaluation_run(
        user=current_user,
        payload=payload,
    )
    if not created:
        response.status_code = status.HTTP_200_OK
    elif (
        payload.execute_async
        and getattr(request.app.state, "db_session_factory", None) is not None
    ):
        response.status_code = status.HTTP_202_ACCEPTED
    else:
        response.status_code = status.HTTP_201_CREATED
    return run_read


@router.get(
    "/runs",
    response_model=EvaluationRunListResponse,
    summary="List persisted evaluation runs (admin only)",
)
async def list_evaluation_runs(
    request: Request,
    status_filter: PersistedEvalRunStatus | None = Query(default=None, alias="status"),
    dataset_name: str | None = Query(default=None, min_length=2, max_length=128),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    _: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> EvaluationRunListResponse:
    service = _build_eval_service(request=request, db=db, settings=settings)
    return await service.list_runs(
        status_filter=status_filter.value if status_filter is not None else None,
        dataset_name=dataset_name,
        limit=limit,
        offset=offset,
    )


@router.post(
    "/runs/reconcile",
    response_model=EvaluationReconcileResponse,
    summary="Reconcile expired-lease or interrupted evaluation runs safely (admin only)",
)
async def reconcile_evaluation_runs(
    request: Request,
    _: User = Depends(
        enforce_user_rate_limit(
            "evaluation",
            lambda s: s.rate_limit_eval_per_window,
            require_admin_user=True,
        )
    ),
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> EvaluationReconcileResponse:
    service = _build_eval_service(request=request, db=db, settings=settings)
    return await service.reconcile_interrupted_runs()


@router.get(
    "/runs/{run_id}",
    response_model=EvaluationRunRead,
    summary="Get a persisted evaluation run by ID (admin only)",
)
async def get_evaluation_run(
    run_id: uuid.UUID,
    request: Request,
    _: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> EvaluationRunRead:
    service = _build_eval_service(request=request, db=db, settings=settings)
    return await service.get_run(run_id=run_id)


@router.post(
    "/runs/{run_id}/cancel",
    response_model=EvaluationRunRead,
    summary="Cancel a pending or running evaluation run cleanly (admin only)",
)
async def cancel_evaluation_run(
    run_id: uuid.UUID,
    request: Request,
    _: User = Depends(
        enforce_user_rate_limit(
            "evaluation",
            lambda s: s.rate_limit_eval_per_window,
            require_admin_user=True,
        )
    ),
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> EvaluationRunRead:
    service = _build_eval_service(request=request, db=db, settings=settings)
    return await service.cancel_run(run_id=run_id)


@router.get(
    "/runs/{run_id}/results",
    response_model=EvaluationResultListResponse,
    summary="List case-level and metric-level evaluation results (admin only)",
)
async def list_evaluation_results(
    run_id: uuid.UUID,
    request: Request,
    category: str | None = Query(default=None, min_length=2, max_length=32),
    metric_name: str | None = Query(default=None, min_length=1, max_length=96),
    pass_fail: bool | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    _: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> EvaluationResultListResponse:
    service = _build_eval_service(request=request, db=db, settings=settings)
    return await service.list_results(
        run_id=run_id,
        category=category,
        metric_name=metric_name,
        pass_fail=pass_fail,
        limit=limit,
        offset=offset,
    )


@router.get(
    "/runs/{run_id}/compare/{baseline_run_id}",
    response_model=EvaluationComparisonResponse,
    summary="Compare an evaluation run against a persisted baseline run (admin only)",
)
async def compare_evaluation_runs(
    run_id: uuid.UUID,
    baseline_run_id: uuid.UUID,
    request: Request,
    _: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> EvaluationComparisonResponse:
    service = _build_eval_service(request=request, db=db, settings=settings)
    return await service.compare_runs(run_id=run_id, baseline_run_id=baseline_run_id)


@router.get(
    "/analytics/overview",
    response_model=OverviewAnalyticsResponse,
    summary="Get organization-wide runtime health, latency, token/cost coverage (admin only)",
)
async def get_analytics_overview(
    request: Request,
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None),
    _: User = Depends(
        enforce_user_rate_limit(
            "evaluation",
            lambda s: s.rate_limit_eval_per_window,
            require_admin_user=True,
        )
    ),
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> OverviewAnalyticsResponse:
    service = _build_eval_service(request=request, db=db, settings=settings)
    return await service.get_overview_analytics(start_date=start_date, end_date=end_date)


@router.get(
    "/analytics/llm-usage",
    response_model=LLMUsageAnalyticsResponse,
    summary="Get per-provider/model requests, retries, fallbacks, tokens, and costs (admin only)",
)
async def get_analytics_llm_usage(
    request: Request,
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None),
    _: User = Depends(
        enforce_user_rate_limit(
            "evaluation",
            lambda s: s.rate_limit_eval_per_window,
            require_admin_user=True,
        )
    ),
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> LLMUsageAnalyticsResponse:
    service = _build_eval_service(request=request, db=db, settings=settings)
    return await service.get_llm_usage_analytics(start_date=start_date, end_date=end_date)


@router.get(
    "/analytics/rag-quality",
    response_model=RAGQualityAnalyticsResponse,
    summary="Get synthetic RAG benchmark metrics separated from live retrieval stats (admin only)",
)
async def get_analytics_rag_quality(
    request: Request,
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None),
    _: User = Depends(
        enforce_user_rate_limit(
            "evaluation",
            lambda s: s.rate_limit_eval_per_window,
            require_admin_user=True,
        )
    ),
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> RAGQualityAnalyticsResponse:
    service = _build_eval_service(request=request, db=db, settings=settings)
    return await service.get_rag_quality_analytics(start_date=start_date, end_date=end_date)


@router.get(
    "/analytics/agent-performance",
    response_model=AgentPerformanceAnalyticsResponse,
    summary="Get workflow intent stats, tool outcomes, approvals, and domain evals (admin only)",
)
async def get_analytics_agent_performance(
    request: Request,
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None),
    _: User = Depends(
        enforce_user_rate_limit(
            "evaluation",
            lambda s: s.rate_limit_eval_per_window,
            require_admin_user=True,
        )
    ),
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> AgentPerformanceAnalyticsResponse:
    service = _build_eval_service(request=request, db=db, settings=settings)
    return await service.get_agent_performance_analytics(
        start_date=start_date, end_date=end_date
    )


@router.get(
    "/telemetry/events",
    response_model=LLMUsageEventListResponse,
    summary="List sanitized per-attempt LLM usage telemetry correlation records (admin only)",
)
async def list_telemetry_events(
    request: Request,
    trace_id: str | None = Query(default=None, min_length=1, max_length=64),
    request_id: str | None = Query(default=None, min_length=1, max_length=64),
    agent_run_id: uuid.UUID | None = Query(default=None),
    invocation_id: str | None = Query(default=None, min_length=1, max_length=64),
    provider: str | None = Query(default=None, min_length=1, max_length=32),
    model: str | None = Query(default=None, min_length=1, max_length=128),
    status_filter: LLMUsageEventStatus | None = Query(default=None, alias="status"),
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None),
    limit: int = Query(default=25, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=10000),
    _: User = Depends(
        enforce_user_rate_limit(
            "evaluation",
            lambda s: s.rate_limit_eval_per_window,
            require_admin_user=True,
        )
    ),
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> LLMUsageEventListResponse:
    service = _build_eval_service(request=request, db=db, settings=settings)
    return await service.list_telemetry_events(
        start_date=start_date,
        end_date=end_date,
        trace_id=trace_id,
        request_id=request_id,
        agent_run_id=agent_run_id,
        invocation_id=invocation_id,
        provider=provider,
        model=model,
        status_filter=status_filter,
        limit=limit,
        offset=offset,
    )
