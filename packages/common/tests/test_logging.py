import json

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from cb_common.logging import (
    TraceIdMiddleware,
    configure_logging,
    get_logger,
    new_trace_id,
    trace_id_var,
)


def make_app() -> FastAPI:
    app = FastAPI()
    app.add_middleware(TraceIdMiddleware)

    @app.get("/ping")
    async def ping() -> dict[str, str | None]:
        get_logger("t").info("in_request")
        return {"trace": trace_id_var.get()}

    return app


async def test_echoes_incoming_trace_id(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("svc")
    async with AsyncClient(transport=ASGITransport(app=make_app()), base_url="http://t") as c:
        r = await c.get("/ping", headers={"X-Trace-Id": "abc123"})
    assert r.headers["x-trace-id"] == "abc123"
    assert r.json() == {"trace": "abc123"}
    line = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert line["trace_id"] == "abc123"
    assert line["service"] == "svc"
    assert line["event"] == "in_request"
    assert trace_id_var.get() is None


async def test_generates_trace_id() -> None:
    async with AsyncClient(transport=ASGITransport(app=make_app()), base_url="http://t") as c:
        r = await c.get("/ping")
    generated = r.headers["x-trace-id"]
    assert len(generated) == 32
    assert r.json() == {"trace": generated}


def test_new_trace_id_unique() -> None:
    assert new_trace_id() != new_trace_id()


def test_level_filtering(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("svc", "WARNING")
    log = get_logger("x")
    log.info("hidden")
    log.warning("shown")
    out = capsys.readouterr().out
    assert "shown" in out
    assert "hidden" not in out
