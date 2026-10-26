"""Applies the ``telegram.*`` settings: builds the client, adapter and runner for the current
configuration and rebuilds them when the dashboard changes it.

An invalid or unusable configuration raises ``ConfigApplyError`` (reported to the control plane)
after the gateway has fallen back to mode ``off``, so it never keeps running on a half-applied
state. Tokens and secrets are never logged.
"""

import asyncio
import contextlib
from collections.abc import Callable
from typing import Protocol

from cb_channels.telegram import (
    FakeTelegramClient,
    HttpTelegramClient,
    TelegramAdapter,
    TelegramApiError,
)
from cb_channels.telegram import TelegramClient as TelegramClientProtocol
from cb_common.config_client import ConfigApplyError
from cb_common.logging import get_logger
from cb_common.remote_config import ConfigSnapshot, RemoteConfig
from channel_gateway.runner import GatewayAdapter, QueueLike, Runner
from channel_gateway.settings import GatewaySettings, check_telegram, effective_settings

log = get_logger(__name__)

UNAUTHORIZED = 401


class RunnerLike(Protocol):
    async def start(self) -> None: ...

    async def stop(self) -> None: ...


ClientFactory = Callable[[GatewaySettings], TelegramClientProtocol]
RunnerFactory = Callable[
    [GatewaySettings, QueueLike, TelegramClientProtocol, GatewayAdapter], RunnerLike
]


def build_client(settings: GatewaySettings) -> TelegramClientProtocol:
    if settings.telegram_mode == "fake":
        return FakeTelegramClient(settings.fake_telegram_outbox)
    if settings.telegram_bot_token is None:  # off without a token: nothing will be called
        return FakeTelegramClient(None)
    return HttpTelegramClient(settings.telegram_bot_token.get_secret_value())


def build_runner(
    settings: GatewaySettings,
    queue: QueueLike,
    client: TelegramClientProtocol,
    adapter: GatewayAdapter,
) -> RunnerLike:
    return Runner(settings, queue, client, adapter)


class GatewayManager:
    def __init__(
        self,
        base: GatewaySettings,
        queue: QueueLike,
        remote: RemoteConfig,
        *,
        client_factory: ClientFactory = build_client,
        runner_factory: RunnerFactory = build_runner,
    ) -> None:
        self._base = base
        self._queue = queue
        self._remote = remote
        self._client_factory = client_factory
        self._runner_factory = runner_factory
        self._runner: RunnerLike | None = None
        self._mode = "off"
        self._applied: tuple[object, ...] | None = None
        self._lock = asyncio.Lock()
        # Public bot handle from getMe (polling/webhook modes), for dashboard "t.me" links.
        self.bot_username: str | None = None

    @property
    def mode(self) -> str:
        """The mode currently running (``off`` after a failed apply)."""
        return self._mode

    @property
    def started(self) -> bool:
        return self._runner is not None

    async def start(self) -> None:
        """Subscribe, take the first fetch, and make sure a runner exists (env if no fetch
        succeeded)."""
        self._remote.subscribe(self.apply)
        await self._remote.start()
        if self._runner is None:
            try:
                await self.apply(self._remote.snapshot)
            except ConfigApplyError as exc:
                await self._remote.report(ok=False, error_code=exc.error_code)

    async def stop(self) -> None:
        await self._remote.stop()
        async with self._lock:
            await self._stop_runner()

    async def apply(self, snapshot: ConfigSnapshot) -> None:
        async with self._lock:
            settings = effective_settings(self._base, snapshot)
            key = (
                settings.telegram_mode,
                settings.telegram_bot_token,
                settings.telegram_webhook_secret,
                settings.event_receiver_public_url,
            )
            if self._runner is not None and key == self._applied:
                return
            await self._stop_runner()
            try:
                await self._build_and_start(settings)
            except ConfigApplyError as exc:
                log.warning("telegram_apply_failed", error_code=exc.error_code)
                await self._fallback_off()
                raise
            except Exception as exc:
                log.warning("telegram_apply_failed", error_type=type(exc).__name__)
                await self._fallback_off()
                raise ConfigApplyError("apply_failed") from None
            self._applied = key

    async def _build_and_start(self, settings: GatewaySettings) -> None:
        check_telegram(settings)
        client = self._client_factory(settings)
        runner: RunnerLike | None = None
        try:
            if settings.telegram_mode in ("polling", "webhook"):
                await self._verify_token(client)
            adapter = TelegramAdapter(client=client)
            runner = self._runner_factory(settings, self._queue, client, adapter)
            self._runner = runner
            self._mode = settings.telegram_mode
            await runner.start()
        except TelegramApiError as exc:
            await self._discard(runner, client)
            if exc.status == UNAUTHORIZED:
                raise ConfigApplyError("telegram_unauthorized") from None
            raise
        except BaseException:
            await self._discard(runner, client)
            raise
        log.info("telegram_applied", mode=settings.telegram_mode)

    async def _verify_token(self, client: TelegramClientProtocol) -> None:
        try:
            me = await client.get_me()
            username = me.get("username") if isinstance(me, dict) else None
            self.bot_username = username if isinstance(username, str) and username else None
        except TelegramApiError as exc:
            if exc.status == UNAUTHORIZED:
                raise
            # Telegram unreachable right now: the runner retries with backoff.
            log.warning("telegram_get_me_failed", status=exc.status)

    async def _discard(self, runner: RunnerLike | None, client: TelegramClientProtocol) -> None:
        if runner is not None:
            with contextlib.suppress(Exception):
                await runner.stop()
        else:
            with contextlib.suppress(Exception):
                await client.aclose()
        self._runner = None

    async def _stop_runner(self) -> None:
        runner, self._runner = self._runner, None
        self._applied = None
        self._mode = "off"
        self.bot_username = None
        if runner is not None:
            with contextlib.suppress(Exception):
                await runner.stop()

    async def _fallback_off(self) -> None:
        """Run with Telegram off (no token, nothing sent) so the queue still drains."""
        settings = self._base.model_copy(
            update={
                "telegram_mode": "off",
                "telegram_bot_token": None,
                "telegram_webhook_secret": None,
            }
        )
        client = self._client_factory(settings)
        adapter = TelegramAdapter(client=client)
        runner = self._runner_factory(settings, self._queue, client, adapter)
        try:
            await runner.start()
        except Exception as exc:
            log.error("telegram_fallback_failed", error_type=type(exc).__name__)
            self._runner = None
            return
        self._runner = runner
        self._mode = "off"
        self._applied = None


__all__ = ["GatewayManager", "build_client", "build_runner"]
