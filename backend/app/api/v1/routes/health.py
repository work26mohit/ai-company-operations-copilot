"""Health check endpoint verifying PostgreSQL and Redis availability."""

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.db.redis import RedisManager, get_redis_manager
from app.db.session import get_db
from app.schemas.common import DependencyHealth, HealthResponse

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
