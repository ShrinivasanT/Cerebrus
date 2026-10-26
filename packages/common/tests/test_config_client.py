"""HttpRemoteConfig against httpx.MockTransport: ETag, last-known-good, backoff, status."""

import json
from typing import Any

import httpx
import pytest

from cb_common.config_client import (
    ConfigApplyError,
    HttpRemoteConfig,
    build_remote_config,
    error_code_of,
)
from cb_common.remote_config import ConfigSnapshot, StaticRemoteConfig

SECRET = "123456:SECRET-BOT-TOKEN"


class Server:
    def __init__(self) -> None:
        self.revision = 1
        self.values: dict[str, Any] = {"telegram.mode": "polling", "telegram.bot_token": SECRET}
        self.fail_status: int | None = None
        self.raise_network = False
        self.gets: list[httpx.Request] = []
        self.posts: list[dict[str, Any]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer tok"
        if request.method == "POST":
            self.posts.append(json.loads(request.content))
            return httpx.Response(204)
        self.gets.append(request)
        if self.raise_network:
            raise httpx.ConnectError("down")
        if self.fail_status:
            return httpx.Response(self.fail_status)
        etag = f'"{self.revision}"'
        if request.headers.get("If-None-Match") == etag:
            return httpx.Response(304, headers={"ETag": etag})
        body = {"service": "channel-gateway", "revision": self.revision, "values": self.values}
        return httpx.Response(200, json=body, headers={"ETag": etag})


def make(server: Server, env: dict[str, str] | None = None, **kw: Any) -> HttpRemoteConfig:
    http = httpx.AsyncClient(transport=httpx.MockTransport(server))
    return HttpRemoteConfig(
        "channel-gateway",
        base_url="http://cp:8000/",
        token="tok",
        env=env or {},
        http=http,
        **kw,
    )


async def test_initial_snapshot_is_env() -> None:
    cfg = make(Server(), {"TELEGRAM_MODE": "polling"})
    assert cfg.snapshot.revision == -1
    assert cfg.snapshot.get("telegram.mode") == "polling"


async def test_refresh_applies_then_304() -> None:
    server = Server()
    cfg = make(server)
    seen: list[ConfigSnapshot] = []

    async def cb(snap: ConfigSnapshot) -> None:
        seen.append(snap)

    cfg.subscribe(cb)
    assert await cfg.refresh() is True
    assert cfg.snapshot.revision == 1
    assert cfg.snapshot.get("telegram.bot_token") == SECRET
    assert "If-None-Match" not in server.gets[0].headers
    assert server.posts == [{"revision": 1, "ok": True, "error_code": None}]
    assert await cfg.refresh() is False
    assert server.gets[1].headers["If-None-Match"] == '"1"'
    assert len(seen) == 1 and len(server.posts) == 1
    server.revision = 2
    server.values = {"telegram.mode": "off"}
    assert await cfg.refresh() is True
    assert cfg.snapshot.get("telegram.mode") == "off"
    assert cfg.snapshot.get("telegram.bot_token") is None  # not stored, no env: default
    assert len(seen) == 2


async def test_env_fallback_for_keys_not_stored() -> None:
    server = Server()
    server.values = {}
    cfg = make(server, {"TELEGRAM_BOT_TOKEN": "from-env"})
    await cfg.refresh()
    assert cfg.snapshot.get("telegram.bot_token") == "from-env"


async def test_unknown_keys_are_dropped() -> None:
    server = Server()
    server.values = {"agent.llm_backend": "gateway", "telegram.mode": "off"}
    cfg = make(server)
    await cfg.refresh()
    assert "agent.llm_backend" not in cfg.snapshot.values


@pytest.mark.parametrize("status", [500, 503, 401, 404])
async def test_errors_keep_last_known_good(status: int) -> None:
    server = Server()
    cfg = make(server)
    await cfg.refresh()
    server.fail_status = status
    server.revision = 5
    assert await cfg.refresh() is False
    assert cfg.snapshot.revision == 1
    assert cfg.snapshot.get("telegram.mode") == "polling"


async def test_network_error_keeps_env_and_never_raises() -> None:
    server = Server()
    server.raise_network = True
    cfg = make(server, {"TELEGRAM_MODE": "fake"})
    assert await cfg.refresh() is False
    assert cfg.snapshot.revision == -1
    assert cfg.snapshot.get("telegram.mode") == "fake"
    assert server.posts == []


async def test_backoff_grows_with_jitter_and_resets() -> None:
    server = Server()
    cfg = make(server, poll_seconds=10, jitter=lambda: 1.0)
    assert cfg.next_delay() == 10
    server.fail_status = 503
    await cfg.refresh()
    first = cfg.next_delay()
    await cfg.refresh()
    second = cfg.next_delay()
    assert 10 < first < second <= 300
    low = make(server, poll_seconds=10, jitter=lambda: 0.0)
    await low.refresh()
    assert low.next_delay() == pytest.approx(10 * 2 * 0.5)
    server.fail_status = None
    await cfg.refresh()
    assert cfg.next_delay() == 10


async def test_failing_callback_reports_code() -> None:
    server = Server()
    cfg = make(server)

    async def bad(_: ConfigSnapshot) -> None:
        raise ConfigApplyError("telegram_unauthorized")

    cfg.subscribe(bad)
    assert await cfg.refresh() is True
    assert server.posts == [{"revision": 1, "ok": False, "error_code": "telegram_unauthorized"}]


async def test_unexpected_callback_error_is_apply_failed() -> None:
    server = Server()
    cfg = make(server)

    async def bad(_: ConfigSnapshot) -> None:
        raise RuntimeError(SECRET)

    cfg.subscribe(bad)
    await cfg.refresh()
    assert server.posts[0]["error_code"] == "apply_failed"
    assert SECRET not in json.dumps(server.posts)
    assert error_code_of(ConfigApplyError("Bad Code!")) == "apply_failed"


async def test_report_failure_is_swallowed() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            raise httpx.ConnectError("down")
        return httpx.Response(200, json={"service": "channel-gateway", "revision": 3, "values": {}})

    cfg = HttpRemoteConfig(
        "channel-gateway",
        base_url="http://cp",
        token="tok",
        env={},
        http=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    assert await cfg.refresh() is True
    await cfg.report(ok=True)


async def test_start_fetches_polls_and_stops() -> None:
    server = Server()
    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        if len(sleeps) == 1:
            server.revision = 2
        else:
            raise_forever = __import__("asyncio").Event()
            await raise_forever.wait()

    cfg = make(server, poll_seconds=7, sleep=fake_sleep)
    await cfg.start()
    assert cfg.snapshot.revision == 1
    for _ in range(20):
        if cfg.snapshot.revision == 2:
            break
        await __import__("asyncio").sleep(0)
    assert cfg.snapshot.revision == 2
    assert sleeps[0] == 7
    await cfg.stop()


async def test_logs_never_contain_values(capsys: pytest.CaptureFixture[str]) -> None:
    from cb_common.logging import configure_logging

    configure_logging("t")
    server = Server()
    cfg = make(server)
    await cfg.refresh()
    server.fail_status = 503
    await cfg.refresh()
    assert SECRET not in capsys.readouterr().out


def test_build_without_token_is_static() -> None:
    cfg = build_remote_config("channel-gateway", {"TELEGRAM_MODE": "polling"})
    assert isinstance(cfg, StaticRemoteConfig)
    assert cfg.snapshot.get("telegram.mode") == "polling"
    env = {"CONTROL_PLANE_URL": "http://cp:8000"}
    assert isinstance(build_remote_config("channel-gateway", env), StaticRemoteConfig)


async def test_build_with_token_is_http() -> None:
    env = {
        "CONTROL_PLANE_URL": "http://cp:8000",
        "CONFIG_TOKEN_CHANNEL_GATEWAY": "tok",
        "CONFIG_POLL_SECONDS": "5",
    }
    cfg = build_remote_config("channel-gateway", env)
    assert isinstance(cfg, HttpRemoteConfig)
    assert cfg.next_delay() == 5
    await cfg.stop()
