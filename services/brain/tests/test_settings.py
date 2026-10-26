"""BrainSettings parsing: defaults, blank-means-unset, validation errors."""

from pathlib import Path

import pytest

from brain.settings import BrainSettings, SettingsError, load_brain_settings


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in BrainSettings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)


def required(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://u:p@h/db")
    monkeypatch.setenv("RABBITMQ_URL", "amqp://u:p@h/")
    monkeypatch.setenv("MINIO_ROOT_USER", "minio")
    monkeypatch.setenv("MINIO_ROOT_PASSWORD", "secret")


def test_defaults_match_contract(monkeypatch: pytest.MonkeyPatch) -> None:
    required(monkeypatch)
    s = load_brain_settings()
    assert s.embeddings_backend == "fake"
    assert s.entity_extraction_enabled is False
    assert s.entity_max_chunks_per_doc == 20
    assert s.google_drive_mode == "fake"
    assert s.drive_sync_trigger == "poll"
    assert s.drive_poll_interval_seconds == 60
    assert s.reconcile_interval_hours == 24
    assert s.group_sync_interval_minutes == 60
    assert s.max_file_bytes == 26_214_400
    assert (s.chunk_target_tokens, s.chunk_overlap_tokens) == (500, 50)
    assert s.embedding_dim == 1536
    assert s.minio_endpoint == "minio:9000"
    assert s.minio_secure is False
    assert s.demo_drive_manifest == Path("/app/infra/demo/drive/manifest.json")
    assert s.demo_drive_state == Path("/var/lib/brain/demo-drive-state.json")
    assert s.event_receiver_public_url is None
    assert s.litellm_brain_key is None


def test_blank_values_mean_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    required(monkeypatch)
    for name in (
        "DEMO_DRIVE_MANIFEST",
        "DEMO_DRIVE_STATE",
        "GOOGLE_OAUTH_TOKEN_FILE",
        "GOOGLE_SERVICE_ACCOUNT_FILE",
        "GOOGLE_ADMIN_EMAIL",
        "EVENT_RECEIVER_PUBLIC_URL",
        "LITELLM_BRAIN_KEY",
        "GOOGLE_DRIVE_WEBHOOK_TOKEN",
    ):
        monkeypatch.setenv(name, "  ")
    monkeypatch.setenv("EMBEDDING_MODEL", "")
    s = load_brain_settings()
    assert s.demo_drive_manifest is None
    assert s.demo_drive_state is None
    assert s.google_oauth_token_file is None
    assert s.google_service_account_file is None
    assert s.google_admin_email is None
    assert s.event_receiver_public_url is None
    assert s.litellm_brain_key is None
    assert s.google_drive_webhook_token is None
    assert s.embedding_model == ""


def test_values_are_parsed(monkeypatch: pytest.MonkeyPatch) -> None:
    required(monkeypatch)
    monkeypatch.setenv("EMBEDDINGS_BACKEND", "gateway")
    monkeypatch.setenv("LITELLM_BRAIN_KEY", "sk-brain")
    monkeypatch.setenv("ENTITY_EXTRACTION_ENABLED", "true")
    monkeypatch.setenv("DRIVE_SYNC_TRIGGER", "push")
    monkeypatch.setenv("DRIVE_POLL_INTERVAL_SECONDS", "10")
    monkeypatch.setenv("GOOGLE_OAUTH_TOKEN_FILE", "/run/secrets/token.json")
    monkeypatch.setenv("EVENT_RECEIVER_PUBLIC_URL", "https://hooks.example.com")
    s = load_brain_settings()
    assert s.embeddings_backend == "gateway"
    assert s.gateway_key() == "sk-brain"
    assert s.entity_extraction_enabled is True
    assert s.drive_sync_trigger == "push"
    assert s.drive_poll_interval_seconds == 10
    assert s.google_oauth_token_file == Path("/run/secrets/token.json")
    assert s.event_receiver_public_url == "https://hooks.example.com"


def test_secrets_are_not_in_repr(monkeypatch: pytest.MonkeyPatch) -> None:
    required(monkeypatch)
    monkeypatch.setenv("LITELLM_BRAIN_KEY", "sk-very-secret")
    assert "sk-very-secret" not in repr(load_brain_settings())


def test_gateway_key_required_when_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    required(monkeypatch)
    with pytest.raises(SettingsError, match="LITELLM_BRAIN_KEY"):
        load_brain_settings().gateway_key()


def test_missing_and_invalid_variables_are_named(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://u:p@h/db")
    monkeypatch.setenv("DRIVE_SYNC_TRIGGER", "carrier-pigeon")
    with pytest.raises(SettingsError) as err:
        load_brain_settings()
    message = str(err.value)
    assert "RABBITMQ_URL" in message
    assert "MINIO_ROOT_USER" in message
    assert "MINIO_ROOT_PASSWORD" in message
    assert "DRIVE_SYNC_TRIGGER" in message
    assert "carrier-pigeon" not in message


def test_nonpositive_poll_interval_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    required(monkeypatch)
    monkeypatch.setenv("DRIVE_POLL_INTERVAL_SECONDS", "0")
    with pytest.raises(SettingsError, match="DRIVE_POLL_INTERVAL_SECONDS"):
        load_brain_settings()
