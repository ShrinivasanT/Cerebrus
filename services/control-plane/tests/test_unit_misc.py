"""Unit tests that need no database."""

import httpx
import pytest
from pydantic import SecretStr

from cb_common.settings import SettingsError, load_settings
from control_plane.audit import scrub_metadata
from control_plane.main import create_app
from control_plane.settings import ControlPlaneSettings

REQUIRED_ENV = {
    "DATABASE_URL": "postgresql+asyncpg://u:p@127.0.0.1:1/x",
    "RABBITMQ_URL": "amqp://u:p@127.0.0.1:1/",
    "SECRETS_ENCRYPTION_KEY": "AAAA",
    "JWT_SECRET": "s",
    "BOOTSTRAP_ADMIN_EMAIL": "a@example.com",
    "BOOTSTRAP_ADMIN_PASSWORD": "long-enough-password",
    "GOOGLE_WORKSPACE_DOMAIN": "example.com",
}


def test_scrub_removes_sensitive_keys_recursively() -> None:
    data = {
        "email": "a@b.c",
        "Password": "x",
        "api_key": "x",
        "nested": {"Authorization": "x", "ok": 1, "list": [{"client_secret": "x", "n": 2}]},
        "SecretValue": "x",
        "ciphertext": b"x",
        "refresh_token": "x",
    }
    assert scrub_metadata(data) == {"email": "a@b.c", "nested": {"ok": 1, "list": [{"n": 2}]}}


def test_settings_load_ok(monkeypatch: pytest.MonkeyPatch) -> None:
    for k, v in REQUIRED_ENV.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("OIDC_CLIENT_ID", "")
    cfg = load_settings(ControlPlaneSettings)
    assert cfg.oidc_client_id is None
    assert not cfg.google_configured
    assert cfg.access_token_ttl_minutes == 15


@pytest.mark.parametrize(
    "missing", ["JWT_SECRET", "SECRETS_ENCRYPTION_KEY", "BOOTSTRAP_ADMIN_EMAIL"]
)
def test_settings_fail_fast_on_missing(monkeypatch: pytest.MonkeyPatch, missing: str) -> None:
    for k, v in REQUIRED_ENV.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv(missing)
    with pytest.raises(SettingsError, match=missing):
        load_settings(ControlPlaneSettings)


def test_settings_reject_short_bootstrap_password(monkeypatch: pytest.MonkeyPatch) -> None:
    for k, v in REQUIRED_ENV.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("BOOTSTRAP_ADMIN_PASSWORD", "short")
    with pytest.raises(SettingsError, match="BOOTSTRAP_ADMIN_PASSWORD"):
        load_settings(ControlPlaneSettings)


def test_app_refuses_bad_encryption_key(unit_settings: ControlPlaneSettings) -> None:
    from control_plane.security import InvalidKeyError

    bad = unit_settings.model_copy(update={"secrets_encryption_key": SecretStr("bm90LTMyLWJ5dGVz")})
    with pytest.raises(InvalidKeyError):
        create_app(bad)


@pytest.mark.parametrize(
    ("env", "status"), [("test", 404), ("production", 404), ("development", 200)]
)
async def test_docs_only_in_development(
    unit_settings: ControlPlaneSettings, env: str, status: int
) -> None:
    cfg = unit_settings.model_copy(update={"app_env": env})
    transport = httpx.ASGITransport(app=create_app(cfg))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        for path in ("/docs", "/redoc", "/openapi.json"):
            assert (await client.get(path)).status_code == status
        assert (await client.get("/healthz")).status_code == 200


async def test_google_endpoints_503_when_unconfigured(unit_settings: ControlPlaneSettings) -> None:
    transport = httpx.ASGITransport(app=create_app(unit_settings))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        assert (await client.get("/auth/google/start")).status_code == 503
        assert (await client.get("/auth/google/callback")).status_code == 503
