"""Control-plane configuration (env-driven, fails fast on missing or invalid values)."""

from pydantic import SecretStr, field_validator
from pydantic_settings import SettingsConfigDict

from cb_common.settings import CommonSettings, load_settings


class ControlPlaneSettings(CommonSettings):
    model_config = SettingsConfigDict(extra="ignore")

    public_base_url: str = "http://localhost:8000"
    secrets_encryption_key: SecretStr
    jwt_secret: SecretStr
    access_token_ttl_minutes: int = 15

    bootstrap_admin_email: str
    bootstrap_admin_password: SecretStr

    oidc_issuer: str = "https://accounts.google.com"
    oidc_client_id: str | None = None
    oidc_client_secret: SecretStr | None = None
    google_workspace_domain: str

    litellm_control_plane_key: SecretStr | None = None

    # --- Phase 6: dashboard ---------------------------------------------------------------
    # Browser origin of the dashboard (nginx proxies /api/* here). Google sign-in redirects to
    # {dashboard_url}/api/auth/google/callback and then back to the dashboard.
    dashboard_url: str = "http://localhost:3000"
    # Path the refresh cookie is scoped to, as the browser sees it (behind the /api proxy).
    session_cookie_path: str = "/api/auth/session"
    # Per-service tokens for GET /internal/v1/config/{service} (cb_common.config_keys.TOKEN_ENV).
    config_token_llm_gateway: SecretStr | None = None
    config_token_channel_gateway: SecretStr | None = None
    config_token_event_receiver: SecretStr | None = None
    config_token_agent: SecretStr | None = None
    config_token_brain: SecretStr | None = None
    # Read-only login to the litellm database (cb_obs views). None = usage views answer 503.
    obs_database_url: str | None = None
    obs_span_retention_days: int = 14
    # Env fallbacks for the signup.* settings (cb_common.config_keys).
    signup_password_enabled: bool = True
    signup_allowed_domains: str = ""

    # --- Phase 7: user portal -------------------------------------------------------------
    # The agent's internal tools API (Composio connections) and its bearer token.
    agent_internal_url: str = "http://agent:8004"
    agent_internal_token: SecretStr | None = None
    # The channel gateway serves the bot's public username (Telegram getMe) for link buttons.
    channel_gateway_url: str = "http://channel-gateway:8003"
    # Env fallback for the drive.user_connect_enabled setting.
    drive_user_connect_enabled: bool = False

    @field_validator("bootstrap_admin_password")
    @classmethod
    def _password_long_enough(cls, value: SecretStr) -> SecretStr:
        if len(value.get_secret_value()) < 12:
            raise ValueError("must be at least 12 characters")
        return value

    @field_validator("jwt_secret")
    @classmethod
    def _jwt_secret_not_empty(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value():
            raise ValueError("must not be empty")
        return value

    @field_validator(
        "oidc_client_id",
        "oidc_client_secret",
        "litellm_control_plane_key",
        "config_token_llm_gateway",
        "config_token_channel_gateway",
        "config_token_event_receiver",
        "config_token_agent",
        "config_token_brain",
        "obs_database_url",
        "agent_internal_token",
        mode="before",
    )
    @classmethod
    def _blank_is_unset(cls, value: object) -> object:
        # Compose passes unset optional variables as empty strings.
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @property
    def google_configured(self) -> bool:
        return bool(self.oidc_client_id and self.oidc_client_secret)

    @property
    def drive_redirect_uri(self) -> str:
        """Where Google sends the browser back after a user connects their own Drive."""
        return f"{self.dashboard_url.rstrip('/')}/api/me/connections/google_drive/callback"

    def config_token(self, service: str) -> SecretStr | None:
        """The polling token of ``service`` (a cb_common.config_keys.SERVICES name)."""
        value: SecretStr | None = getattr(self, "config_token_" + service.replace("-", "_"), None)
        return value


def load_control_plane_settings() -> ControlPlaneSettings:
    return load_settings(ControlPlaneSettings)
