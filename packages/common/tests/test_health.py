import asyncio

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from cb_common.health import build_health_router


async def _ok() -> None:
    return None


async def _boom() -> None:
    raise RuntimeError("connect failed: postgresql://user:hunter2@db/brain")


async def _slow() -> None:
    await asyncio.sleep(5)


def client(checks: dict, timeout: float = 3.0) -> AsyncClient:  # type: ignore[type-arg]
    app = FastAPI()
    app.include_router(build_health_router(checks, timeout=timeout))
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://t")


async def test_healthz_always_ok() -> None:
    async with client({"db": _boom}) as c:
        r = await c.get("/healthz")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


async def test_readyz_ok() -> None:
    async with client({"db": _ok, "queue": _ok}) as c:
        r = await c.get("/readyz")
    assert r.status_code == 200
    assert r.json()["checks"] == {"db": "ok", "queue": "ok"}


async def test_readyz_failure_no_leak() -> None:
    async with client({"db": _boom, "queue": _ok}) as c:
        r = await c.get("/readyz")
    assert r.status_code == 503
    assert r.json()["checks"] == {"db": "error", "queue": "ok"}
    assert "hunter2" not in r.text


async def test_readyz_timeout() -> None:
    async with client({"slow": _slow}, timeout=0.05) as c:
        r = await c.get("/readyz")
    assert r.status_code == 503
    assert r.json()["checks"] == {"slow": "error"}


async def test_readyz_runs_concurrently() -> None:
    async def half() -> None:
        await asyncio.sleep(0.3)

    loop = asyncio.get_running_loop()
    async with client({"a": half, "b": half, "c": half}) as c:
        start = loop.time()
        r = await c.get("/readyz")
        elapsed = loop.time() - start
    assert r.status_code == 200
    assert elapsed < 0.8
