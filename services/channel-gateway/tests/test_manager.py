"""GatewayManager: build/rebuild the runner from RemoteConfig, error codes, fallback to off."""

from typing import Any

import pytest

from cb_channels.telegram import TelegramApiError
from cb_common import config_keys
from cb_common.chat import OUTBOUND_REPLIES_QUEUE, OutboundReply, outbound_envelope
from cb_common.config_client import ConfigApplyError
from cb_common.remote_config import ConfigSnapshot, StaticRemoteConfig
from channel_gateway.manager import GatewayManager
from channel_gateway.runner import Runner
from channel_gateway.settings import GatewaySettings
from channel_gateway.testing import FakeQueue, StubTelegramClient, make_settings


class Rig:
    def __init__(self, env: dict[str, str] | None = None, **settings: object) -> None:
        self.queue = FakeQueue()
        self.clients: list[StubTelegramClient] = []
        self.runners: list[Runner] = []
        self.get_me_error: TelegramApiError | None = None
        self.revision = 0
        self.code: str | None = None
        self.start_error: Exception | None = None
        self.remote = StaticRemoteConfig("channel-gateway", env=env or {})
        self.manager = GatewayManager(
            make_settings(**settings),
            self.queue,
            self.remote,
            client_factory=self._client,
            runner_factory=self._runner,
        )

    def _client(self, settings: GatewaySettings) -> Any:
        client = StubTelegramClient()
        err = self.get_me_error

        async def get_me() -> dict[str, Any]:
            if err is not None:
                raise err
            return {"id": 1}

        client.get_me = get_me  # type: ignore[method-assign]
        self.clients.append(client)
        return client

    def _runner(self, settings: GatewaySettings, queue: Any, client: Any, adapter: Any) -> Runner:
        outer = self

        class _R(Runner):
            async def start(self) -> None:
                if outer.start_error is not None:
                    raise outer.start_error
                await super().start()

        runner = _R(settings, queue, client, adapter)
        self.runners.append(runner)
        return runner


async def push(rig: Rig, values: dict[str, Any]) -> None:
    """Apply a revision through the manager; True config errors are returned by ``code``."""
    rig.revision += 1
    snap = ConfigSnapshot(
        revision=rig.revision, values=config_keys.resolve("channel-gateway", values, {})
    )
    try:
        await rig.manager.apply(snap)
        rig.code = None
    except ConfigApplyError as exc:
        rig.code = exc.error_code


async def test_starts_from_env_fake_mode() -> None:
    rig = Rig()
    await rig.manager.start()
    assert rig.manager.mode == "fake"
    assert len(rig.runners) == 1
    assert rig.queue.handlers  # consuming outbound
    await rig.manager.stop()
    assert rig.queue.cancelled


async def test_change_rebuilds_runner() -> None:
    rig = Rig()
    await rig.manager.start()
    await push(rig, {"telegram.mode": "polling", "telegram.bot_token": "tok"})
    assert rig.code is None
    assert rig.manager.mode == "polling"
    assert len(rig.runners) == 2
    assert rig.clients[0].closed  # old client closed
    assert ("delete_webhook", ()) in rig.clients[1].calls
    assert rig.code is None
    assert rig.runners[1]._poll_task is not None
    await rig.manager.stop()


async def test_same_config_does_not_restart() -> None:
    rig = Rig()
    await rig.manager.start()
    await push(rig, {"telegram.mode": "fake"})
    await push(rig, {"telegram.mode": "fake"})
    assert len(rig.runners) == 1
    assert rig.code is None


async def test_token_missing_falls_back_to_off() -> None:
    rig = Rig()
    await rig.manager.start()
    await push(rig, {"telegram.mode": "polling"})
    assert rig.code == "telegram_token_missing"
    assert rig.manager.mode == "off"
    assert rig.manager.started


async def test_unauthorized_getme_falls_back_to_off() -> None:
    rig = Rig()
    await rig.manager.start()
    rig.get_me_error = TelegramApiError(401, "Unauthorized")
    await push(rig, {"telegram.mode": "polling", "telegram.bot_token": "bad"})
    assert rig.code == "telegram_unauthorized"
    assert rig.manager.mode == "off"
    assert rig.runners[-1]._settings.telegram_bot_token is None
    assert rig.runners[-1]._consumer_tag is not None
    # Recovers on a later good config.
    rig.get_me_error = None
    await push(rig, {"telegram.mode": "polling", "telegram.bot_token": "good"})
    assert rig.manager.mode == "polling"
    assert rig.code is None
    await rig.manager.stop()


async def test_webhook_url_missing_and_set_webhook() -> None:
    rig = Rig()
    await rig.manager.start()
    values = {
        "telegram.mode": "webhook",
        "telegram.bot_token": "tok",
        "telegram.webhook_secret": "sec",
    }
    await push(rig, values)
    assert rig.code == "telegram_webhook_url_missing"
    await push(rig, {**values, "telegram.public_url": "https://x.example"})
    assert rig.manager.mode == "webhook"
    assert ("set_webhook", ("https://x.example/webhooks/telegram", "sec")) in rig.clients[-1].calls


async def test_webhook_registration_401_is_unauthorized() -> None:
    rig = Rig()
    await rig.manager.start()
    rig.start_error = TelegramApiError(401, "Unauthorized")
    await push(
        rig,
        {
            "telegram.mode": "webhook",
            "telegram.bot_token": "t",
            "telegram.webhook_secret": "s",
            "telegram.public_url": "https://x.example",
        },
    )
    # The fallback runner's start raises too, so no runner remains; the code is still raised.
    assert rig.code == "telegram_unauthorized"


async def test_unexpected_failure_reports_apply_failed() -> None:
    rig = Rig()
    await rig.manager.start()
    rig.start_error = RuntimeError("secret-detail")
    await push(rig, {"telegram.mode": "polling", "telegram.bot_token": "t"})
    assert rig.code == "apply_failed"


async def test_off_drops_outbound_and_deletes_webhook() -> None:
    rig = Rig()
    await rig.manager.start()
    await push(rig, {"telegram.mode": "off", "telegram.bot_token": "tok"})
    assert rig.manager.mode == "off"
    assert ("delete_webhook", ()) in rig.clients[-1].calls
    handler = rig.queue.handlers[OUTBOUND_REPLIES_QUEUE]
    reply = OutboundReply(channel="telegram", conversation_ref="7", reply_to="5", text="hi")
    await handler(outbound_envelope(reply))
    assert not [c for c in rig.clients[-1].calls if c[0] == "send_message"]


async def test_off_without_token_makes_no_calls() -> None:
    rig = Rig()
    await rig.manager.start()
    await push(rig, {"telegram.mode": "off"})
    assert rig.clients[-1].calls == []


async def test_env_fallback_tokenless_polling_starts_off() -> None:
    rig = Rig(env={"TELEGRAM_MODE": "polling"})
    await rig.manager.start()
    assert rig.manager.mode == "off"
    assert rig.manager.started
    assert rig.remote.reports[-1][1:] == (False, "telegram_token_missing")


def test_apply_error_is_exported() -> None:
    assert ConfigApplyError("x").error_code == "x"


@pytest.mark.parametrize("mode", ["fake"])
async def test_fake_mode_client_writes_outbox(mode: str, tmp_path: Any) -> None:
    from channel_gateway.manager import build_client

    client = build_client(make_settings(telegram_mode=mode, fake_telegram_outbox=tmp_path / "o"))
    await client.send_message("1", "hi", None)
    assert (tmp_path / "o").exists()


async def test_end_to_end_with_http_remote_config() -> None:
    """The real client reports the manager's error code to the control plane."""
    import json

    import httpx

    from cb_common.config_client import HttpRemoteConfig

    posts: list[dict[str, Any]] = []
    revision = {"n": 1}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            posts.append(json.loads(request.content))
            return httpx.Response(204)
        body = {
            "service": "channel-gateway",
            "revision": revision["n"],
            "values": {"telegram.mode": "polling"},
        }
        return httpx.Response(200, json=body, headers={"ETag": f'"{revision["n"]}"'})

    remote = HttpRemoteConfig(
        "channel-gateway",
        base_url="http://cp",
        token="t",
        env={},
        http=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        poll_seconds=3600,
    )
    rig = Rig()
    manager = GatewayManager(
        make_settings(),
        rig.queue,
        remote,
        client_factory=rig._client,
        runner_factory=rig._runner,
    )
    await manager.start()
    assert posts == [{"revision": 1, "ok": False, "error_code": "telegram_token_missing"}]
    assert manager.mode == "off"
    await manager.stop()
