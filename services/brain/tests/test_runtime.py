"""Connector wiring and the embedder choice (no services needed)."""

import asyncio
import json
import signal
import socket
import uuid
from pathlib import Path

import httpx
import pytest

from brain.embedding import FakeEmbedder, GatewayEmbedder
from brain.health import build_health_app, make_health_server
from brain.pipeline import SourceInfo
from brain.runtime import ConnectorFactory, make_embedder
from brain.settings import BrainSettings, SettingsError
from cb_common.remote_config import StaticRemoteConfig
from cb_connectors import UnknownConnectorError, registry
from cb_connectors.fake import FakeConnector
from cb_connectors.google_drive import (
    DriveCredentialsMissingError,
    FakeDriveClient,
    GoogleDriveConnector,
    HttpDriveClient,
)

MANIFEST = Path(__file__).resolve().parents[3] / "infra" / "demo" / "drive" / "manifest.json"


def settings(**kw: object) -> BrainSettings:
    values: dict[str, object] = {
        "database_url": "postgresql+asyncpg://u:p@h/db",
        "rabbitmq_url": "amqp://u:p@h/",
        "minio_root_user": "u",
        "minio_root_password": "p",
        "demo_drive_manifest": MANIFEST,
        "demo_drive_state": None,
    }
    values.update(kw)
    return BrainSettings(**values)  # type: ignore[arg-type]


def source(type_: str, config: dict[str, object] | None = None) -> SourceInfo:
    return SourceInfo(id=uuid.uuid4(), type=type_, name="s", config=config or {})


def test_drive_sources_get_a_cached_fake_client_and_the_size_limit() -> None:
    factory = ConnectorFactory(settings(max_file_bytes=1234))
    first = factory(source("google_drive", {"default_level": "internal"}))
    second = factory(source("google_drive", {}))
    assert isinstance(first, GoogleDriveConnector) and isinstance(second, GoogleDriveConnector)
    assert isinstance(first.credentials, FakeDriveClient)
    assert first.credentials is second.credentials  # built once per process
    assert first.max_bytes == 1234


def test_other_types_get_no_credentials() -> None:
    if "fake" not in registry.available():
        registry.register(FakeConnector)
    connector = ConnectorFactory(settings())(source("fake", {"default_level": "internal"}))
    assert isinstance(connector, FakeConnector)
    assert connector.credentials is None


def test_unknown_type_raises_the_registry_error() -> None:
    with pytest.raises(UnknownConnectorError):
        ConnectorFactory(settings())(source("sharepoint"))


def test_fake_embedder_is_the_default() -> None:
    embedder, http = make_embedder(settings())
    assert isinstance(embedder, FakeEmbedder) and http is None


async def test_gateway_embedder_needs_the_brain_key() -> None:
    with pytest.raises(SettingsError, match="LITELLM_BRAIN_KEY"):
        make_embedder(settings(embeddings_backend="gateway"))
    embedder, http = make_embedder(
        settings(embeddings_backend="gateway", litellm_brain_key="sk-x", embedding_model="")
    )
    try:
        assert isinstance(embedder, GatewayEmbedder)
        assert embedder.model == "text-embedding-3-small"
        assert http is not None
        assert http.headers["authorization"] == "Bearer sk-x"
    finally:
        assert http is not None
        await http.aclose()


async def test_health_server_serves_probes_and_leaves_signals_alone() -> None:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    before = signal.getsignal(signal.SIGTERM)
    server = make_health_server(build_health_app({}), port=port, host="127.0.0.1")
    task = asyncio.create_task(server.serve())
    try:
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}") as client:
            for _ in range(50):
                try:
                    resp = await client.get("/healthz")
                    break
                except httpx.ConnectError:
                    await asyncio.sleep(0.1)
            else:
                pytest.fail("health server did not start")
        assert resp.status_code == 200
        assert signal.getsignal(signal.SIGTERM) is before
    finally:
        server.should_exit = True
        await task


# --- dashboard-driven Drive config ---------------------------------------------------------------

OAUTH_JSON = {"client_id": "cid", "client_secret": "csecret", "refresh_token": "rtoken"}


def remote(**db: object) -> StaticRemoteConfig:
    return StaticRemoteConfig("brain", db, env={})


def test_stored_oauth_token_builds_an_http_client_without_files() -> None:
    factory = ConnectorFactory(
        settings(), remote(**{"drive.mode": "oauth", "drive.oauth_token_json": OAUTH_JSON})
    )
    assert factory.drive_mode() == "oauth"
    assert isinstance(factory.drive_client(), HttpDriveClient)


def test_stored_json_wins_over_a_credential_file(tmp_path: Path) -> None:
    bad = tmp_path / "bad.json"
    bad.write_text("{}")  # would fail if it were used
    factory = ConnectorFactory(
        settings(google_oauth_token_file=bad),
        remote(**{"drive.mode": "oauth", "drive.oauth_token_json": OAUTH_JSON}),
    )
    assert isinstance(factory.drive_client(), HttpDriveClient)


def test_file_is_the_fallback_when_no_json_is_stored(tmp_path: Path) -> None:
    token = tmp_path / "token.json"
    token.write_text(json.dumps(OAUTH_JSON))
    factory = ConnectorFactory(
        settings(google_oauth_token_file=token), remote(**{"drive.mode": "oauth"})
    )
    assert isinstance(factory.drive_client(), HttpDriveClient)


def test_oauth_without_any_credentials_is_missing() -> None:
    factory = ConnectorFactory(settings(), remote(**{"drive.mode": "oauth"}))
    with pytest.raises(DriveCredentialsMissingError):
        factory.drive_client()


def test_env_settings_apply_without_a_remote() -> None:
    factory = ConnectorFactory(settings(google_drive_mode="oauth"))
    assert factory.drive_mode() == "oauth"


async def test_a_config_change_drops_the_cached_client() -> None:
    cfg = remote()
    factory = ConnectorFactory(settings(), cfg)
    cfg.subscribe(factory.on_config_change)
    first = factory.drive_client()
    assert isinstance(first, FakeDriveClient) and factory.drive_client() is first
    await cfg.push({"drive.admin_email": "admin@demo.test"})
    assert factory.drive_client() is not first
    assert cfg.reports[-1] == (0, True, None)


async def test_a_mode_change_switches_the_client() -> None:
    cfg = remote()
    factory = ConnectorFactory(settings(), cfg)
    cfg.subscribe(factory.on_config_change)
    assert isinstance(factory.drive_client(), FakeDriveClient)
    await cfg.push({"drive.mode": "oauth", "drive.oauth_token_json": OAUTH_JSON})
    assert isinstance(factory.drive_client(), HttpDriveClient)
    assert cfg.reports[-1] == (0, True, None)


async def test_missing_credentials_are_reported_as_an_apply_error() -> None:
    config_client = pytest.importorskip("cb_common.config_client")
    ConfigApplyError = config_client.ConfigApplyError

    cfg = remote()
    factory = ConnectorFactory(settings(), cfg)
    await cfg.push({"drive.mode": "oauth"})  # snapshot only; the callback is not subscribed
    with pytest.raises(ConfigApplyError) as ei:
        await factory.on_config_change(cfg.snapshot)
    assert ei.value.error_code == "drive_credentials_missing"
    with pytest.raises(DriveCredentialsMissingError):  # jobs fail the same way, then get acked
        factory.drive_client()


def test_scheduler_and_pipeline_see_the_dashboard_mode() -> None:
    from brain import pipeline

    factory = ConnectorFactory(settings(), remote(**{"drive.mode": "oauth"}))
    ctx = pipeline.PipelineContext.__new__(pipeline.PipelineContext)
    ctx.settings = settings()
    ctx.drive_mode = factory.drive_mode
    assert ctx.effective_drive_mode == "oauth"
    ctx.drive_mode = None
    assert ctx.effective_drive_mode == "fake"
