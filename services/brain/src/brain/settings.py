"""Brain settings: the common ones plus everything ingestion needs (MinIO, embeddings, Drive)."""

from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import SettingsConfigDict

from cb_common.settings import CommonSettings, SettingsError, load_settings


class BrainSettings(CommonSettings):
    """Env-driven settings for the worker, scheduler and CLI.

    Blank values for optional strings, paths and secrets mean "unset" (compose passes empty
    strings for variables the operator did not define).
    """

    model_config = SettingsConfigDict(extra="ignore")

    # --- MinIO (TODO(phase-7): a dedicated MinIO user instead of the root credentials) ---------
    minio_endpoint: str = "minio:9000"
    minio_root_user: str
    minio_root_password: SecretStr
    minio_bucket: str = "company-brain"
    minio_secure: bool = False

    # --- embeddings and entity extraction -------------------------------------------------------
    # `fake` costs nothing; `gateway` spends the brain key's budget (a deliberate user choice).
    embeddings_backend: Literal["fake", "gateway"] = "fake"
    litellm_brain_key: SecretStr | None = None
    embedding_model: str = ""
    embedding_dim: int = Field(default=1536, ge=1)
    entity_extraction_enabled: bool = False
    entity_max_chunks_per_doc: int = Field(default=20, ge=0)

    # --- Google Drive ---------------------------------------------------------------------------
    google_drive_mode: Literal["fake", "oauth", "service_account"] = "fake"
    demo_drive_manifest: Path | None = Path("/app/infra/demo/drive/manifest.json")
    demo_drive_state: Path | None = Path("/var/lib/brain/demo-drive-state.json")
    google_oauth_token_file: Path | None = None
    google_service_account_file: Path | None = None
    google_admin_email: str | None = None
    google_max_concurrency: int = Field(default=4, ge=1)
    google_drive_webhook_token: SecretStr | None = None

    # --- sync scheduling ------------------------------------------------------------------------
    drive_sync_trigger: Literal["poll", "push"] = "poll"
    drive_poll_interval_seconds: int = Field(default=60, ge=1)
    reconcile_interval_hours: float = Field(default=24, gt=0)
    group_sync_interval_minutes: float = Field(default=60, gt=0)
    # Public base URL of the event receiver (push mode only), e.g. https://hooks.example.com.
    event_receiver_public_url: str | None = None

    # --- pipeline limits ------------------------------------------------------------------------
    max_file_bytes: int = Field(default=26_214_400, ge=1)
    chunk_target_tokens: int = Field(default=500, ge=1)
    chunk_overlap_tokens: int = Field(default=50, ge=0)
    parse_timeout_seconds: float = Field(default=60, gt=0)

    @field_validator(
        "demo_drive_manifest",
        "demo_drive_state",
        "google_oauth_token_file",
        "google_service_account_file",
        "google_admin_email",
        "event_receiver_public_url",
        "litellm_brain_key",
        "google_drive_webhook_token",
        mode="before",
    )
    @classmethod
    def _blank_is_none(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("embedding_model", mode="before")
    @classmethod
    def _model_blank(cls, value: object) -> object:
        return "" if value is None else value

    def gateway_key(self) -> str:
        """The brain's gateway key, or raise ``SettingsError`` (names the variable only)."""
        if self.litellm_brain_key is None:
            raise SettingsError(
                "LITELLM_BRAIN_KEY is required for gateway embeddings or entity extraction"
            )
        return self.litellm_brain_key.get_secret_value()


def load_brain_settings() -> BrainSettings:
    return load_settings(BrainSettings)


__all__ = ["BrainSettings", "SettingsError", "load_brain_settings"]
