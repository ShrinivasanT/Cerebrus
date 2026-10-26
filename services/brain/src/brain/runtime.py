"""Wiring: build the connector for a source and the production ``PipelineContext``."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncEngine

from brain.db import make_engine, make_session_factory
from brain.embedding import Embedder, build_embedder
from brain.extraction import Extractor, GatewayExtractor
from brain.pipeline import ConnectorResolver, PipelineContext, Publisher, SourceInfo
from brain.settings import BrainSettings
from brain.storage import MinioStore, ObjectStore
from brain.user_drives import CredentialsClient, UserDriveClients, current_fetcher
from cb_common.jobs import INGESTION_QUEUE
from cb_common.logging import get_logger
from cb_common.queue import MessageEnvelope, QueueClient
from cb_common.remote_config import ConfigSnapshot, RemoteConfig
from cb_common.spans import SpanRecorder
from cb_connectors import Connector, registry
from cb_connectors.google_drive import (  # importing the package registers `google_drive`
    DriveAuthError,
    DriveClient,
    DriveCredentialsMissingError,
    FakeDriveClient,
    GoogleDriveConnector,
    UserDrivesConnector,
    build_drive_client,
)

GATEWAY_TIMEOUT_SECONDS = 60.0
DEFAULT_EMBEDDING_MODEL = "text-embedding-3-small"


log = get_logger(__name__)

# Error codes reported to the control plane when a Drive config change cannot be applied.
DRIVE_CREDENTIALS_MISSING = "drive_credentials_missing"
DRIVE_CREDENTIALS_INVALID = "drive_credentials_invalid"


def _apply_error(code: str) -> Exception:
    from cb_common.config_client import ConfigApplyError

    return ConfigApplyError(code)


class ConnectorFactory:
    """Builds a connector per source. The Drive client is created once and cached.

    With a ``RemoteConfig`` the Drive settings come from its snapshot (``drive.*``, set in the
    dashboard); each value that is not set there falls back to ``BrainSettings`` (env). Stored
    credential JSON wins over the credential files. ``on_config_change`` drops the cached client
    so the next job rebuilds it from the new snapshot.
    """

    def __init__(self, settings: BrainSettings, remote: RemoteConfig | None = None) -> None:
        self._settings = settings
        self._remote = remote
        self._drive_client: DriveClient | None = None
        self._fake_drive: DriveClient | None = None
        # Phase 7: users' own Drives, each read with that user's credentials.
        self.user_drives = UserDriveClients(
            CredentialsClient.from_env(),
            self.fake_drive_client,
            max_concurrency=settings.google_max_concurrency,
        )

    def fake_drive_client(self) -> DriveClient:
        """The demo corpus (one shared state file), sliced per persona for user Drives."""
        if self._fake_drive is None:
            s = self._settings
            if s.demo_drive_manifest is None:
                raise DriveAuthError("DEMO_DRIVE_MANIFEST is not set")
            self._fake_drive = FakeDriveClient(s.demo_drive_manifest, s.demo_drive_state)
        return self._fake_drive

    def _value(self, key: str) -> Any:
        return self._remote.snapshot.get(key) if self._remote is not None else None

    def drive_mode(self) -> str:
        """The effective ``drive.mode`` (dashboard value, else env)."""
        return str(self._value("drive.mode") or self._settings.google_drive_mode)

    def invalidate(self) -> None:
        self._drive_client = None

    def drive_client(self) -> DriveClient:
        if self._drive_client is None:
            s = self._settings
            self._drive_client = build_drive_client(
                self.drive_mode(),  # type: ignore[arg-type]
                manifest_path=s.demo_drive_manifest,
                state_path=s.demo_drive_state,
                oauth_token_file=s.google_oauth_token_file,
                service_account_file=s.google_service_account_file,
                admin_email=self._value("drive.admin_email") or s.google_admin_email,
                max_concurrency=s.google_max_concurrency,
                oauth_token_info=self._value("drive.oauth_token_json"),
                service_account_info=self._value("drive.service_account_json"),
            )
        return self._drive_client

    async def on_config_change(self, snapshot: ConfigSnapshot) -> None:
        """``RemoteConfig`` callback: drop the cached client; report unusable credentials."""
        self.invalidate()
        if self.drive_mode() == "fake":
            return
        try:
            self.drive_client()  # builds credentials only: no network
        except DriveCredentialsMissingError:
            raise _apply_error(DRIVE_CREDENTIALS_MISSING) from None
        except DriveAuthError:
            raise _apply_error(DRIVE_CREDENTIALS_INVALID) from None

    def __call__(self, source: SourceInfo) -> Connector:
        cls = registry.get(source.type)  # UnknownConnectorError for unregistered types
        if cls is UserDrivesConnector:
            user_id = current_fetcher.get()
            if user_id is None:
                raise DriveAuthError("User Drives jobs run per connected user")
            return UserDrivesConnector(
                source.config,
                self.user_drives.prepared(user_id),
                max_bytes=self._settings.max_file_bytes,
            )
        if cls is GoogleDriveConnector:
            return GoogleDriveConnector(
                source.config, self.drive_client(), max_bytes=self._settings.max_file_bytes
            )
        return cls(source.config, None)


class QueuePublisher(Publisher):
    def __init__(self, queue: QueueClient) -> None:
        self._queue = queue

    async def publish(self, envelope: MessageEnvelope) -> None:
        await self._queue.publish(INGESTION_QUEUE, envelope)


def gateway_client(settings: BrainSettings) -> httpx.AsyncClient:
    """An HTTP client for the LLM gateway, authenticated with the brain's scoped key."""
    return httpx.AsyncClient(
        base_url=settings.litellm_url.rstrip("/"),
        headers={"Authorization": f"Bearer {settings.gateway_key()}"},
        timeout=GATEWAY_TIMEOUT_SECONDS,
    )


def make_embedder(
    settings: BrainSettings, step: str = "embed_ingest"
) -> tuple[Embedder, httpx.AsyncClient | None]:
    """The configured embedder (and its HTTP client, which the caller must close)."""
    http = gateway_client(settings) if settings.embeddings_backend == "gateway" else None
    embedder = build_embedder(
        settings.embeddings_backend,
        http=http,
        dim=settings.embedding_dim,
        model_name=settings.embedding_model or DEFAULT_EMBEDDING_MODEL,
        step=step,
    )
    return embedder, http


def make_store(settings: BrainSettings) -> MinioStore:
    return MinioStore(
        settings.minio_endpoint,
        settings.minio_root_user,
        settings.minio_root_password.get_secret_value(),
        settings.minio_bucket,
        secure=settings.minio_secure,
    )


@dataclass
class Runtime:
    """Production objects shared by the worker and scheduler."""

    settings: BrainSettings
    engine: AsyncEngine
    queue: QueueClient
    ctx: PipelineContext
    connectors: ConnectorFactory
    _http: list[httpx.AsyncClient]
    remote: RemoteConfig | None = None

    async def start_config(self) -> None:
        """Start polling the control plane (first fetch falls back to env; never raises)."""
        if self.remote is not None:
            await self.remote.start()

    async def aclose(self) -> None:
        if self.remote is not None:
            await self.remote.stop()
        await self.queue.close()
        for client in self._http:
            await client.aclose()
        await self.engine.dispose()


async def build_runtime(
    settings: BrainSettings,
    remote: RemoteConfig | None = None,
    *,
    service: str = "brain-worker",
) -> Runtime:
    """Create the engine, queue client and pipeline context (connects to RabbitMQ).

    ``remote`` defaults to ``build_remote_config("brain")``: dashboard settings with env as the
    fallback. Call ``Runtime.start_config`` once the runtime is up.
    """
    from cb_common.config_client import build_remote_config
    from cb_common.span_recorder import SqlSpanRecorder

    if remote is None:
        remote = build_remote_config("brain")
    http_clients: list[httpx.AsyncClient] = []
    embedder, embed_http = make_embedder(settings, "embed_ingest")
    if embed_http is not None:
        http_clients.append(embed_http)
    extractor: Extractor | None = None
    if settings.entity_extraction_enabled:
        extract_http = gateway_client(settings)
        http_clients.append(extract_http)
        extractor = GatewayExtractor(extract_http)
    engine = make_engine(settings)
    session_factory = make_session_factory(engine)
    queue = QueueClient(settings.rabbitmq_url)
    await queue.connect()
    connectors = ConnectorFactory(settings, remote)
    remote.subscribe(connectors.on_config_change)
    resolver: ConnectorResolver = connectors
    store: ObjectStore = make_store(settings)
    spans: SpanRecorder = SqlSpanRecorder(session_factory, service)
    ctx = PipelineContext(
        session_factory=session_factory,
        engine=engine,
        resolve_connector=resolver,
        embedder=embedder,
        extractor=extractor,
        store=store,
        publisher=QueuePublisher(queue),
        settings=settings,
        spans=spans,
        drive_mode=connectors.drive_mode,
        user_drives=connectors.user_drives,
    )
    return Runtime(settings, engine, queue, ctx, connectors, http_clients, remote)
