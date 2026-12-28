"""FastAPI application factory, lifecycle management, middleware, and error handlers."""

import asyncio
import logging
import sys
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, nullcontext, suppress

import httpx
from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.middleware.base import RequestResponseEndpoint
from starlette.responses import Response

from app.api.v1.routes import (
    admin_users,
    agents,
    approvals,
    auth,
    conversations,
    documents,
    evaluations,
    health,
    operations,
    research,
    retrieval,
    security,
    users,
)
from app.core.config import Settings, get_settings
from app.core.exceptions import AppError
from app.core.logging import configure_logging, correlation_id_ctx
from app.core.runtime import configure_numerical_threads
from app.core.test_isolation import (
    assert_test_runtime_settings_isolated,
    verify_connected_test_database,
)
from app.db.checkpointer import CheckpointManager
from app.db.redis import RedisManager
from app.db.session import build_async_engine, build_session_factory
from app.llm.readiness import AIRuntimeReadinessManager
from app.observability import (
    ObservabilityTracer,
    PostgresTelemetrySink,
    SpanKind,
    SpanStatus,
    bind_active_tracer,
    set_default_tracer,
)
from app.schemas.common import ErrorResponse
from app.security.exceptions import RateLimitExceededError
from app.services.approval_service import ApprovalService
from app.services.evaluation_persistence_service import (
    EvaluationPersistenceService,
    shutdown_active_evaluation_tasks,
)

logger = logging.getLogger(__name__)


def create_app(settings: Settings | None = None) -> FastAPI:
    """Create and configure the FastAPI application instance."""
    resolved_settings = settings or get_settings()
    if resolved_settings.app_env == "test":
        assert_test_runtime_settings_isolated(resolved_settings)
    configure_numerical_threads(resolved_settings.faiss_num_threads)
    configure_logging(resolved_settings.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine = build_async_engine(resolved_settings)
        if resolved_settings.app_env == "test":
            await verify_connected_test_database(engine)
        session_factory = build_session_factory(engine)
        app.state.db_engine = engine
        app.state.db_session_factory = session_factory
        app.state.redis_manager = RedisManager(
            resolved_settings.redis_url,
            timeout_seconds=resolved_settings.redis_operation_timeout_seconds,
        )
        observability_tracer = ObservabilityTracer(resolved_settings)
        postgres_sink: PostgresTelemetrySink | None = None
        if (
            resolved_settings.observability_enabled
            and resolved_settings.telemetry_persistence_enabled
        ):
            postgres_sink = PostgresTelemetrySink(
                session_factory=session_factory,
                settings=resolved_settings,
            )
            observability_tracer.add_sink(postgres_sink)
            postgres_sink.start()
        app.state.observability_tracer = observability_tracer
        app.state.postgres_telemetry_sink = postgres_sink
        set_default_tracer(observability_tracer)
        readiness_manager = AIRuntimeReadinessManager(resolved_settings)
        app.state.ai_readiness = readiness_manager
        app.state.tavily_client = httpx.AsyncClient(
            timeout=httpx.Timeout(
                connect=min(4.0, float(resolved_settings.research_search_timeout_seconds)),
                read=float(resolved_settings.research_search_timeout_seconds),
                write=5.0,
                pool=5.0,
            ),
            follow_redirects=False,
            limits=httpx.Limits(max_connections=16, max_keepalive_connections=8),
        )
        checkpoint_manager = CheckpointManager(resolved_settings)
        await checkpoint_manager.startup()
        app.state.checkpoint_manager = checkpoint_manager
        app.state.checkpointer = checkpoint_manager.saver
        try:
            async with session_factory() as boot_db:
                await ApprovalService(db=boot_db, settings=resolved_settings).reconcile_on_startup()
                await EvaluationPersistenceService(
                    db=boot_db, settings=resolved_settings
                ).reconcile_interrupted_runs()
        except Exception as exc:
            logger.warning(
                "Startup reconciliation skipped",
                extra={"error_type": type(exc).__name__},
            )
        prewarm_task: asyncio.Task[bool] | None = None
        if resolved_settings.llm_prewarm_on_startup and resolved_settings.app_env != "test":
            from app.llm.gateway import _load_litellm, prewarm_litellm_runtime

            prewarm_models = [resolved_settings.llm_primary_model]
            if resolved_settings.llm_fallback_enabled and resolved_settings.llm_fallback_model:
                prewarm_models.append(resolved_settings.llm_fallback_model)

            async def _safe_prewarm() -> bool:
                try:
                    # Allow Uvicorn to bind and serve /health and /auth/login immediately.
                    await asyncio.sleep(2.0)
                    await asyncio.to_thread(_load_litellm)
                    await asyncio.sleep(0.25)
                    ok = await asyncio.to_thread(
                        prewarm_litellm_runtime, model_ids=prewarm_models
                    )
                    readiness_manager.mark_ready(litellm_loaded=ok)
                    return ok
                except Exception as exc:
                    readiness_manager.mark_degraded(reason_category=type(exc).__name__)
                    logger.warning(
                        "LLM runtime background prewarm skipped",
                        extra={"error_type": type(exc).__name__},
                    )
                    return False

            prewarm_task = asyncio.create_task(_safe_prewarm())
        logger.info("Application started", extra={"app_env": resolved_settings.app_env})
        try:
            yield
        finally:
            if prewarm_task is not None and not prewarm_task.done():
                prewarm_task.cancel()
                with suppress(asyncio.CancelledError):
                    await prewarm_task
            await app.state.checkpoint_manager.shutdown()
            await app.state.tavily_client.aclose()
            await app.state.redis_manager.close()
            await shutdown_active_evaluation_tasks(session_factory=session_factory)
            await app.state.observability_tracer.shutdown()
            set_default_tracer(None)
            await engine.dispose()
            logger.info("Application shutdown complete")

    docs_url = "/docs" if resolved_settings.app_env != "production" else None
    redoc_url = "/redoc" if resolved_settings.app_env != "production" else None
    openapi_url = "/openapi.json" if resolved_settings.app_env != "production" else None

    app = FastAPI(
        title=resolved_settings.app_name,
        version="0.1.0",
        docs_url=docs_url,
        redoc_url=redoc_url,
        openapi_url=openapi_url,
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
    async def security_and_correlation_middleware(
        request: Request,
        call_next: RequestResponseEndpoint,
    ) -> Response:
        req_id = request.headers.get("X-Request-ID") or str(uuid.uuid4())
        token = correlation_id_ctx.set(req_id)
        tracer: ObservabilityTracer | None = getattr(
            request.app.state, "observability_tracer", None
        )
        is_probe = request.url.path in ("/api/v1/health", "/api/v1/readiness")
        with bind_active_tracer(tracer):
            span_ctx = (
                tracer.start_span(
                    f"http.{request.method}",
                    kind=SpanKind.HTTP_REQUEST,
                    trace_id=req_id,
                    attributes={"method": request.method, "path": request.url.path},
                )
                if tracer is not None and not is_probe
                else nullcontext()
            )
            with span_ctx as span_scope:
                try:
                    content_len_hdr = request.headers.get("content-length")
                    if content_len_hdr and not request.url.path.endswith("/documents/upload"):
                        try:
                            content_len = int(content_len_hdr)
                        except ValueError:
                            content_len = 0
                        if content_len > resolved_settings.max_request_body_bytes:
                            payload = ErrorResponse(
                                detail="Request payload exceeds maximum allowed size.",
                                code="payload_too_large",
                                request_id=req_id,
                            )
                            if span_scope is not None:
                                span_scope.set_attribute(
                                    "status_code", status.HTTP_413_CONTENT_TOO_LARGE
                                )
                                span_scope.mark_error(
                                    status=SpanStatus.ERROR,
                                    error_category="payload_too_large",
                                )
                            return JSONResponse(
                                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                                content=payload.model_dump(),
                                headers={"X-Request-ID": req_id},
                            )

                    response = await call_next(request)
                    response.headers["X-Request-ID"] = req_id
                    if span_scope is not None:
                        span_scope.set_attribute("status_code", response.status_code)
                        if response.status_code >= 500:
                            span_scope.mark_error(
                                status=SpanStatus.ERROR,
                                error_category=f"http_{response.status_code}",
                            )
                    response.headers.setdefault("X-Content-Type-Options", "nosniff")
                    response.headers.setdefault("X-Frame-Options", "DENY")
                    response.headers.setdefault(
                        "Referrer-Policy",
                        "strict-origin-when-cross-origin",
                    )
                    response.headers.setdefault(
                        "Permissions-Policy",
                        "camera=(), microphone=(), geolocation=()",
                    )
                    if request.url.path.startswith("/api/"):
                        response.headers.setdefault("Cache-Control", "no-store")
                    return response
                finally:
                    correlation_id_ctx.reset(token)

    @app.exception_handler(RateLimitExceededError)
    async def rate_limit_error_handler(
        _request: Request,
        exc: RateLimitExceededError,
    ) -> JSONResponse:
        payload = ErrorResponse(
            detail=exc.message,
            code=exc.error_code,
            request_id=correlation_id_ctx.get(),
        )
        return JSONResponse(
            status_code=exc.status_code,
            content=payload.model_dump(),
            headers={"Retry-After": str(exc.retry_after_seconds)},
        )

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
    app.include_router(admin_users.router, prefix="/api/v1")
    app.include_router(documents.router, prefix="/api/v1")
    app.include_router(retrieval.router, prefix="/api/v1")
    app.include_router(agents.router, prefix="/api/v1")
    app.include_router(conversations.router, prefix="/api/v1")
    app.include_router(approvals.router, prefix="/api/v1")
    app.include_router(operations.router, prefix="/api/v1")
    app.include_router(research.router, prefix="/api/v1")
    app.include_router(security.router, prefix="/api/v1")
    app.include_router(evaluations.router, prefix="/api/v1")

    return app


app: FastAPI | None = create_app() if "pytest" not in sys.modules else None
