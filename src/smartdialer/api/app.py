"""FastAPI application factory and lifecycle management."""
from contextlib import asynccontextmanager
import logging
from typing import AsyncGenerator

from fastapi import FastAPI, Response, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text

from smartdialer.api.dependencies import get_container
from smartdialer.api.routers import (
    agentic,
    agents,
    approvals,
    auth,
    borrowers,
    calls,
    campaigns,
    console,
    dialer,
    ml,
    supervision,
    webhooks,
)
from smartdialer.core.config import get_settings
from smartdialer.core.logging import configure_logging
from smartdialer.metrics.registry import WORKER_UP, render_metrics

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """Application lifespan manager handling validation and optional embedded workers."""
    settings = get_settings()
    configure_logging(level=settings.log_level, log_format=settings.log_format)
    settings.validate_production_secrets()

    container = get_container()
    logger.info(
        "Initializing SmartDialer API service (env=%s, embedded_workers=%s)",
        settings.app_env,
        settings.run_workers_in_api,
    )

    if settings.run_workers_in_api:
        await container.recovery_service.start(interval_seconds=settings.recovery_interval_seconds)
        WORKER_UP.labels(worker="recovery_service").set(1)
        await container.outbox_dispatcher.start(
            interval_seconds=settings.outbox_poll_interval_seconds,
            batch_size=settings.outbox_batch_size,
        )
        if settings.enable_campaign_scheduler:
            await container.campaign_scheduler.start(
                interval_seconds=settings.scheduler_interval_seconds
            )

    yield

    if settings.run_workers_in_api:
        logger.info("Shutting down embedded SmartDialer background services...")
        await container.campaign_scheduler.stop()
        await container.outbox_dispatcher.stop()
        await container.recovery_service.stop()
        WORKER_UP.labels(worker="recovery_service").set(0)
    await container.redis_manager.close()


def create_app() -> FastAPI:
    """Create and configure the FastAPI application instance."""
    settings = get_settings()

    app = FastAPI(
        title="SmartDialer API",
        description="High-Throughput Distributed Predictive Dialing Engine with Invariant Protection",
        version="0.1.0",
        lifespan=lifespan,
    )

    # Hardened CORS Middleware (explicit origins; no wildcard in production)
    origins = settings.cors_origin_list
    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_credentials=("*" not in origins),
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "X-API-Key", "X-Provider-Signature", "X-Provider-Timestamp"],
    )

    # Mount Routers
    app.include_router(auth.router)
    app.include_router(campaigns.router)
    app.include_router(agents.router)
    app.include_router(borrowers.router)
    app.include_router(calls.router)
    app.include_router(dialer.router)
    app.include_router(ml.router)
    app.include_router(webhooks.router)
    app.include_router(supervision.router)
    app.include_router(agentic.router)
    app.include_router(approvals.router)
    app.include_router(console.router)

    @app.get("/health", status_code=status.HTTP_200_OK, tags=["Health"])
    async def health_check():
        return {"status": "HEALTHY", "service": "smartdialer"}

    @app.get("/health/ready", status_code=status.HTTP_200_OK, tags=["Health"])
    async def readiness_check():
        container = get_container()
        db_status = "ok"
        try:
            async with container.session_factory() as session:
                await session.execute(text("SELECT 1"))
        except Exception as exc:
            logger.error("Readiness DB probe failed: %s", exc)
            db_status = "error"

        redis_ok = await container.redis_manager.ping()
        redis_status = "ok" if redis_ok else "degraded"

        if db_status != "ok":
            overall = "NOT_READY"
        elif redis_status != "ok":
            overall = "DEGRADED"
        else:
            overall = "READY"

        payload = {
            "status": overall,
            "database": db_status,
            "redis": redis_status,
            "recovery_service_running": container.recovery_service.is_running,
            "outbox_dispatcher_running": container.outbox_dispatcher.is_running,
            "campaign_scheduler_running": container.campaign_scheduler.is_running,
            "registered_providers": list(container.provider_registry.list_providers().keys()),
        }
        code = status.HTTP_200_OK if db_status == "ok" else status.HTTP_503_SERVICE_UNAVAILABLE
        return JSONResponse(status_code=code, content=payload)

    @app.get("/metrics", tags=["Observability"], include_in_schema=False)
    async def metrics_endpoint():
        data, content_type = render_metrics()
        return Response(content=data, media_type=content_type)

    return app
