from typing import Any

import httpx
import pytest

from channel_gateway.main import create_app
from channel_gateway.testing import make_settings


class FakeRunner:
    def __init__(self) -> None:
        self.events: list[str] = []

    async def start(self) -> None:
        self.events.append("start")

    async def stop(self) -> None:
        self.events.append("stop")


async def _ok() -> None:
    return None


async def _fail() -> None:
    raise ConnectionError("down")


async def test_healthz_and_lifespan() -> None:
    runner = FakeRunner()
    app = create_app(make_settings(), runner=runner, checks={"queue": _ok})
    async with app.router.lifespan_context(app):
        assert runner.events == ["start"]
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://t"
        ) as c:
            assert (await c.get("/healthz")).json() == {"status": "ok"}
            ready = await c.get("/readyz")
            assert ready.status_code == 200 and ready.json()["checks"] == {"queue": "ok"}
    assert runner.events == ["start", "stop"]


async def test_readyz_fails_when_queue_down() -> None:
    app = create_app(make_settings(), runner=FakeRunner(), checks={"queue": _fail})
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        assert (await c.get("/readyz")).status_code == 503


async def test_default_lifespan_uses_remote_config(monkeypatch: pytest.MonkeyPatch) -> None:
    import channel_gateway.main as main
    from cb_common.remote_config import StaticRemoteConfig

    class FakeQ:
        closed = False

        def __init__(self, url: str) -> None: ...

        async def connect(self) -> None: ...

        async def close(self) -> None:
            FakeQ.closed = True

        async def consume(self, queue: str, handler: Any) -> str:
            return "tag"

        async def cancel(self, queue: str, tag: str) -> None: ...

    monkeypatch.setattr(main, "QueueClient", FakeQ)
    remote = StaticRemoteConfig("channel-gateway", env={"TELEGRAM_MODE": "off"})
    app = create_app(make_settings(), checks={"queue": _ok}, remote_config=remote)
    async with app.router.lifespan_context(app):
        assert app.state.manager.mode == "off"
    assert FakeQ.closed
