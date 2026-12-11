"""FastAPI application factory, lifecycle management, middleware, and error handlers."""

import logging
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.middleware.base import RequestResponseEndpoint
from starlette.responses import Response

from app.api.v1.routes import agents, auth, documents, health, retrieval, users
from app.core.config import Settings, get_settings
from app.core.exceptions import AppError
from app.core.logging import configure_logging, correlation_id_ctx
from app.db.redis import RedisManager
from app.db.session import build_async_engine, build_session_factory
from app.schemas.common import ErrorResponse

logger = logging.getLogger(__name__)


def create_app(settings: Settings | None = None) -> FastAPI:
    """Create and configure the FastAPI application instance."""
    resolved_settings = settings or get_settings()
    configure_logging(resolved_settings.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine = build_async_engine(resolved_settings)
        app.state.db_engine = engine
        app.state.db_session_factory = build_session_factory(engine)
        app.state.redis_manager = RedisManager(resolved_settings.redis_url)
        logger.info("Application started", extra={"app_env": resolved_settings.app_env})
        try:
            yield
        finally:
            await app.state.redis_manager.close()
            await engine.dispose()
            logger.info("Application shutdown complete")

    docs_url = "/docs" if resolved_settings.app_env != "production" else None
    redoc_url = "/redoc" if resolved_settings.app_env != "production" else None

    app = FastAPI(
        title=resolved_settings.app_name,
        version="0.1.0",
        docs_url=docs_url,
        redoc_url=redoc_url,
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=resolved_settings.backend_cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "X-CSRF-Token", "X-Request-ID"],
    )

    @app.middleware("http")
    async def correlation_id_middleware(
        request: Request,
        call_next: RequestResponseEndpoint,
    ) -> Response:
        req_id = request.headers.get("X-Request-ID") or str(uuid.uuid4())
        token = correlation_id_ctx.set(req_id)
        try:
            response = await call_next(request)
            response.headers["X-Request-ID"] = req_id
            return response
        finally:
            correlation_id_ctx.reset(token)

    @app.exception_handler(AppError)
    async def app_error_handler(_request: Request, exc: AppError) -> JSONResponse:
        payload = ErrorResponse(
            detail=exc.message,
            code=exc.error_code,
            request_id=correlation_id_ctx.get(),
        )
        return JSONResponse(status_code=exc.status_code, content=payload.model_dump())

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(
        _request: Request,
        exc: RequestValidationError,
    ) -> JSONResponse:
        first_err = exc.errors()[0] if exc.errors() else {}
        field_loc = ".".join(str(part) for part in first_err.get("loc", []) if part != "body")
        msg = first_err.get("msg", "Invalid request payload")
        detail = f"{field_loc}: {msg}" if field_loc else msg
        payload = ErrorResponse(
            detail=detail,
            code="validation_error",
            request_id=correlation_id_ctx.get(),
        )
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content=payload.model_dump(),
        )

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(_request: Request, exc: Exception) -> JSONResponse:
        logger.exception("Unhandled server exception", extra={"error_type": type(exc).__name__})
        payload = ErrorResponse(
            detail="An unexpected internal error occurred",
            code="internal_error",
            request_id=correlation_id_ctx.get(),
        )
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content=payload.model_dump(),
        )

    app.include_router(health.router, prefix="/api/v1")
    app.include_router(auth.router, prefix="/api/v1")
    app.include_router(users.router, prefix="/api/v1")
    app.include_router(documents.router, prefix="/api/v1")
    app.include_router(retrieval.router, prefix="/api/v1")
    app.include_router(agents.router, prefix="/api/v1")

    return app


app = create_app()
