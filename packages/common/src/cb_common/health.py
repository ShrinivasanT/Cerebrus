"""Liveness and readiness endpoints."""

import asyncio
from collections.abc import Awaitable, Callable, Mapping

import aio_pika
import httpx
from fastapi import APIRouter, Response
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from cb_common.logging import get_logger

CHECK_TIMEOUT_SECONDS = 3.0

log = get_logger(__name__)

Check = Callable[[], Awaitable[None]]


async def _run(name: str, check: Check, seconds: float) -> tuple[str, bool]:
    try:
        async with asyncio.timeout(seconds):
            await check()
    except Exception as exc:
        # Log only the exception type: messages can embed connection strings.
        log.warning("readiness_check_failed", check=name, error_type=type(exc).__name__)
        return name, False
    return name, True


def build_health_router(
    checks: Mapping[str, Check], timeout: float = CHECK_TIMEOUT_SECONDS
) -> APIRouter:
    router = APIRouter()

    @router.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @router.get("/readyz")
    async def readyz(response: Response) -> dict[str, object]:
        results = await asyncio.gather(*(_run(n, c, timeout) for n, c in checks.items()))
        ok = all(passed for _, passed in results)
        response.status_code = 200 if ok else 503
        return {
            "status": "ok" if ok else "error",
            "checks": {n: ("ok" if passed else "error") for n, passed in results},
        }

    return router


def db_check(engine: AsyncEngine) -> Check:
    async def check() -> None:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))

    return check


def queue_check(url: str) -> Check:
    async def check() -> None:
        connection = await aio_pika.connect(url, timeout=CHECK_TIMEOUT_SECONDS)
        await connection.close()

    return check


def gateway_check(litellm_url: str) -> Check:
    async def check() -> None:
        async with httpx.AsyncClient(timeout=CHECK_TIMEOUT_SECONDS) as client:
            resp = await client.get(f"{litellm_url.rstrip('/')}/health/liveliness")
            resp.raise_for_status()

    return check
