"""Health endpoints for the worker and scheduler (internal port 8001)."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Iterator

import uvicorn
from fastapi import FastAPI
from minio import Minio
from sqlalchemy.ext.asyncio import AsyncEngine

from brain.settings import BrainSettings
from cb_common.health import Check, build_health_router, db_check, gateway_check, queue_check
from cb_common.logging import TraceIdMiddleware

HEALTH_PORT = 8001


def minio_check(settings: BrainSettings) -> Check:
    def probe() -> None:
        client = Minio(
            settings.minio_endpoint,
            access_key=settings.minio_root_user,
            secret_key=settings.minio_root_password.get_secret_value(),
            secure=settings.minio_secure,
        )
        # The bucket is created lazily on first write, so only reachability matters here.
        client.bucket_exists(settings.minio_bucket)

    async def check() -> None:
        await asyncio.to_thread(probe)

    return check


def readiness_checks(
    settings: BrainSettings, engine: AsyncEngine, *, include_minio: bool = True
) -> dict[str, Check]:
    checks: dict[str, Check] = {
        "db": db_check(engine),
        "queue": queue_check(settings.rabbitmq_url),
    }
    if include_minio:
        checks["minio"] = minio_check(settings)
    if settings.embeddings_backend == "gateway":
        checks["gateway"] = gateway_check(settings.litellm_url)
    return checks


def build_health_app(checks: dict[str, Check]) -> FastAPI:
    # No docs: this port serves probes only.
    app = FastAPI(
        title="Company Brain worker health", docs_url=None, redoc_url=None, openapi_url=None
    )
    app.add_middleware(TraceIdMiddleware)
    app.include_router(build_health_router(checks))
    return app


class HealthServer(uvicorn.Server):
    """A uvicorn server that runs inside the caller's event loop and leaves signals alone.

    The worker and scheduler own SIGTERM/SIGINT handling; uvicorn must not replace it.
    """

    @contextlib.contextmanager
    def capture_signals(self) -> Iterator[None]:
        yield


def make_health_server(
    app: FastAPI, port: int = HEALTH_PORT, host: str = "0.0.0.0"
) -> HealthServer:
    config = uvicorn.Config(app, host=host, port=port, log_config=None, access_log=False)
    return HealthServer(config)
