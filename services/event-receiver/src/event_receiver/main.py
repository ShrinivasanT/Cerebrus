"""Event receiver application factory: public webhook endpoint that verifies, dedupes and
publishes a ``source.poll_changes`` job. It never touches document data."""

import contextlib
import json
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from slowapi import Limiter
from slowapi.errors import RateLimitExceeded
from slowapi.util import get_remote_address
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from cb_channels.telegram import IgnoreUpdate, TelegramAdapter, verify_webhook
from cb_common.chat import INBOUND_MESSAGES_QUEUE, inbound_envelope
from cb_common.config_client import build_remote_config
from cb_common.health import build_health_router, queue_check
from cb_common.jobs import INGESTION_QUEUE, JobType, SourceJob, job_envelope
from cb_common.logging import TraceIdMiddleware, configure_logging, get_logger
from cb_common.remote_config import ConfigSnapshot, RemoteConfig
from cb_connectors.registry import UnknownConnectorError, registry
from event_receiver.publisher import Publisher, QueuePublisher
from event_receiver.receipts import PostgresReceiptStore, ReceiptStore
from event_receiver.settings import EventReceiverSettings, load_event_receiver_settings

# Importing the Drive connector registers it. It is built in parallel, so tolerate its absence;
# without it `google_drive` is simply an unknown connector (404).
with contextlib.suppress(ImportError):
    import cb_connectors.google_drive  # noqa: F401

SERVICE = "event-receiver"
MAX_BODY_BYTES = 64 * 1024
RATE_LIMIT = "120/minute"


@dataclass
class TelegramState:
    """Mutable Telegram webhook settings. ``RemoteConfig`` updates it; the route reads it on
    every request. The secret is never logged."""

    mode: str = "fake"
    secret: str = ""

    @property
    def enabled(self) -> bool:
        return self.mode == "webhook" and bool(self.secret)

    def update(self, snapshot: ConfigSnapshot) -> None:
        mode = snapshot.get("telegram.mode")
        secret = snapshot.get("telegram.webhook_secret")
        self.mode = mode if isinstance(mode, str) else "off"
        self.secret = secret.strip() if isinstance(secret, str) else ""


class _BodyTooLarge(Exception):
    pass


class BodySizeLimitMiddleware:
    """Pure ASGI: reject by Content-Length up front, and count streamed bytes as a backstop."""

    def __init__(self, app: ASGIApp, max_bytes: int = MAX_BODY_BYTES) -> None:
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        for key, value in scope.get("headers", []):
            if key == b"content-length":
                try:
                    too_large = int(value) > self.max_bytes
                except ValueError:
                    too_large = True
                if too_large:
                    await self._reject(scope, receive, send)
                    return
                break

        received = 0
        started = False

        async def counting_receive() -> Message:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > self.max_bytes:
                    raise _BodyTooLarge
            return message

        async def tracking_send(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, counting_receive, tracking_send)
        except _BodyTooLarge:
            if started:
                raise
            await self._reject(scope, receive, send)

    async def _reject(self, scope: Scope, receive: Receive, send: Send) -> None:
        await Response(status_code=413)(scope, receive, send)


def create_app(
    settings: EventReceiverSettings | None = None,
    *,
    publisher: Publisher | None = None,
    store: ReceiptStore | None = None,
    telegram_adapter: Any = None,
    telegram_verifier: Callable[[Mapping[str, str], str], bool] | None = None,
    remote_config: RemoteConfig | None = None,
) -> FastAPI:
    """``publisher``, ``store`` and ``remote_config`` are injectable for tests; by default they
    are the queue and Postgres implementations built from ``settings`` and ``build_remote_config``.
    The Telegram mode and secret start from the env settings and follow the dashboard's
    ``telegram.*`` settings afterwards; the Drive webhook token stays in env."""
    cfg = settings or load_event_receiver_settings()
    configure_logging(SERVICE, cfg.log_level)
    log = get_logger(__name__)
    secrets = cfg.webhook_secrets()
    pub: Publisher = publisher or QueuePublisher(cfg.rabbitmq_url)
    receipts: ReceiptStore = store or PostgresReceiptStore(cfg.database_url)
    remote = remote_config or build_remote_config(SERVICE)
    telegram = TelegramState(
        mode=cfg.telegram_mode,
        secret=cfg.telegram_webhook_secret.get_secret_value()
        if cfg.telegram_webhook_secret
        else "",
    )

    async def on_config(snapshot: ConfigSnapshot) -> None:
        telegram.update(snapshot)
        log.info("telegram_config_applied", mode=telegram.mode, enabled=telegram.enabled)

    limiter = Limiter(key_func=get_remote_address, storage_uri="memory://")

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        remote.subscribe(on_config)
        await remote.start()
        if remote.snapshot.revision >= 0:
            telegram.update(remote.snapshot)
        log.info("event_receiver_started", app_env=cfg.app_env, connectors=sorted(secrets))
        try:
            yield
        finally:
            await remote.stop()
            await pub.close()
            await receipts.close()

    docs = cfg.app_env == "development"
    app = FastAPI(
        title="Company Brain event receiver",
        lifespan=lifespan,
        docs_url="/docs" if docs else None,
        redoc_url="/redoc" if docs else None,
        openapi_url="/openapi.json" if docs else None,
    )
    app.state.settings = cfg
    app.state.telegram = telegram
    app.state.remote_config = remote
    app.state.limiter = limiter

    def rate_limited(_: Request, __: Exception) -> Response:
        return Response(status_code=429, headers={"Retry-After": "60"})

    app.add_exception_handler(RateLimitExceeded, rate_limited)
    # Added last, so it runs first: oversized bodies are refused before anything else.
    app.add_middleware(TraceIdMiddleware)
    app.add_middleware(BodySizeLimitMiddleware)

    app.include_router(
        build_health_router({"db": receipts.ping, "queue": queue_check(cfg.rabbitmq_url)})
    )

    tg_verify = telegram_verifier or verify_webhook
    tg_adapter = telegram_adapter

    @app.post("/webhooks/telegram")
    @limiter.limit(RATE_LIMIT)
    async def telegram_webhook(request: Request) -> Response:
        nonlocal tg_adapter
        if not telegram.enabled:
            return JSONResponse({"detail": "Not Found"}, status_code=404)
        try:
            verified = tg_verify(dict(request.headers), telegram.secret)
        except Exception as exc:
            log.warning("telegram_verify_error", error_type=type(exc).__name__)
            verified = False
        if not verified:
            log.warning("telegram_webhook_rejected")
            return Response(status_code=401)

        try:
            update = json.loads(await request.body())
        except ValueError:
            return JSONResponse({"detail": "Invalid body"}, status_code=400)
        update_id = update.get("update_id") if isinstance(update, dict) else None
        if not isinstance(update_id, int) or isinstance(update_id, bool):
            return JSONResponse({"detail": "Invalid body"}, status_code=400)

        if tg_adapter is None:
            tg_adapter = TelegramAdapter()
        try:
            msg = tg_adapter.to_chat_message(update)
        except IgnoreUpdate:
            log.info("telegram_update_ignored", update_id=update_id)
            return JSONResponse({"ok": True})
        except Exception as exc:  # malformed shape: do not make Telegram retry forever
            log.warning("telegram_update_invalid", error_type=type(exc).__name__)
            return JSONResponse({"detail": "Invalid body"}, status_code=400)

        try:
            async with receipts.transaction() as tx:
                if not await tx.insert("telegram", update_id):
                    log.info("telegram_duplicate", update_id=update_id)
                    return JSONResponse({"ok": True})
                # Publish before commit so a failed publish leaves no receipt and Telegram's
                # retry is processed.
                await pub.publish(inbound_envelope(msg), INBOUND_MESSAGES_QUEUE)
        except Exception as exc:
            log.error(
                "telegram_publish_failed",
                update_id=update_id,
                queue=INBOUND_MESSAGES_QUEUE,
                error_type=type(exc).__name__,
            )
            return Response(status_code=503)
        log.info("telegram_accepted", update_id=update_id)
        if msg.kind == "callback":
            # Reply-in-response: Telegram answers the button's spinner for us, so the receiver
            # never needs the bot token.
            callback_id = tg_adapter.callback_query_id(update)
            if callback_id is not None:
                return JSONResponse(
                    {"method": "answerCallbackQuery", "callback_query_id": callback_id}
                )
        return JSONResponse({"ok": True})

    @app.post("/webhooks/{connector}")
    @limiter.limit(RATE_LIMIT)
    async def webhook(connector: str, request: Request) -> Response:
        try:
            connector_cls = registry.get(connector)
        except UnknownConnectorError:
            return JSONResponse({"detail": "Not Found"}, status_code=404)
        secret = secrets.get(connector)
        if secret is None:
            return JSONResponse({"detail": "Not Found"}, status_code=404)

        try:
            notice = connector_cls.verify_webhook(dict(request.headers), secret)
        except Exception as exc:  # a connector bug must not become a 500 or leak details
            log.warning("webhook_verify_error", connector=connector, error_type=type(exc).__name__)
            notice = None
        if notice is None:
            log.warning("webhook_rejected", connector=connector)
            return Response(status_code=401)

        # Drive's "sync" message only confirms a new channel; there is nothing to poll yet.
        if notice.state == "sync":
            return Response(status_code=200)

        try:
            async with receipts.transaction() as tx:
                if not await tx.insert(notice.channel_id, notice.message_number):
                    log.info("webhook_duplicate", connector=connector)
                    return Response(status_code=200)
                envelope = job_envelope(
                    JobType.SOURCE_POLL_CHANGES, SourceJob(source_id=notice.source_id)
                )
                # Publish before commit: if the publish fails the receipt is rolled back, so
                # Google's retry is not mistaken for a duplicate.
                await pub.publish(envelope)
        except Exception as exc:
            log.error(
                "webhook_publish_failed",
                connector=connector,
                queue=INGESTION_QUEUE,
                error_type=type(exc).__name__,
            )
            return Response(status_code=503)
        log.info("webhook_accepted", connector=connector, source_id=str(notice.source_id))
        return Response(status_code=200)

    return app


_app: FastAPI | None = None


def __getattr__(name: str) -> Any:
    """Build ``event_receiver.main:app`` on first access so importing the module is cheap
    and tests can call ``create_app(settings)`` without loading the environment."""
    if name == "app":
        global _app
        if _app is None:
            _app = create_app()
        return _app
    raise AttributeError(name)
