"""Health check endpoint verifying PostgreSQL and Redis availability."""

from fastapi import APIRouter, Depends, Request, Response, status
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.db.redis import RedisManager, get_redis_manager
from app.db.session import get_db
from app.llm.gateway import is_litellm_loaded
from app.llm.readiness import AIRuntimeReadinessManager, AIRuntimeState
from app.schemas.common import DependencyHealth, HealthResponse, ReadinessResponse

router = APIRouter(tags=["health"])


@router.get(
    "/health",
    response_model=HealthResponse,
    summary="Check application, PostgreSQL, and Redis health",
)
async def health_check(
    response: Response,
    db: AsyncSession = Depends(get_db),
    redis_manager: RedisManager = Depends(get_redis_manager),
    settings: Settings = Depends(get_settings),
) -> HealthResponse:
    """Verify required backend dependencies without exposing internal infrastructure details."""
    db_ok = False
    try:
        await db.execute(text("SELECT 1"))
        db_ok = True
    except Exception:
        db_ok = False

    redis_ok = await redis_manager.ping()
    all_healthy = db_ok and redis_ok

    if not all_healthy:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE

    return HealthResponse(
        status="healthy" if all_healthy else "unhealthy",
        environment=settings.app_env,
        dependencies=DependencyHealth(
            database="ok" if db_ok else "unavailable",
            redis="ok" if redis_ok else "unavailable",
        ),
    )


@router.get(
    "/readiness",
    response_model=ReadinessResponse,
    summary="Report AI inference runtime readiness without invoking external APIs",
)
async def ai_readiness_check(
    request: Request,
    response: Response,
    settings: Settings = Depends(get_settings),
) -> ReadinessResponse:
    """Expose initializing/ready/degraded/unavailable AI state safely without secrets."""
    manager: AIRuntimeReadinessManager | None = getattr(request.app.state, "ai_readiness", None)
    if manager is None:
        manager = AIRuntimeReadinessManager(settings)
    snap = manager.snapshot(litellm_loaded=is_litellm_loaded())
    if snap.status == AIRuntimeState.UNAVAILABLE.value:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return ReadinessResponse(
        status=snap.status,
        litellm_loaded=snap.litellm_loaded,
        primary_configured=snap.primary_configured,
        fallback_configured=snap.fallback_configured,
        research_configured=snap.research_configured,
        last_error_category=snap.last_error_category,
        updated_at=snap.updated_at,
    )
