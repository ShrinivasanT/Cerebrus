"""Agent settings: the common ones plus brain-api access and the answering backend."""

from pathlib import Path
from typing import Literal, Self

from pydantic import Field, SecretStr, field_validator, model_validator

from agent.tools.catalog import parse_toolkits
from cb_common.settings import CommonSettings, SettingsError, load_settings


class AgentSettings(CommonSettings):
    """``DATABASE_URL`` must connect as the ``agent_service`` role."""

    brain_api_url: str = "http://brain-api:8002"
    brain_api_token: SecretStr
    agent_llm_backend: Literal["fake", "gateway"] = "fake"
    litellm_agent_key: SecretStr | None = None
    agent_chat_model: str = "chat-default"
    agent_history_turns: int = Field(default=6, ge=0)
    agent_history_ttl_hours: int = Field(default=24, ge=1)
    agent_search_limit: int = Field(default=8, ge=1, le=20)
    agent_rate_limit_per_minute: int = Field(default=20, ge=1)
    # Tools (Phase 5). Live mode acts on the user's real accounts through Composio.
    composio_mode: Literal["fake", "live"] = "fake"
    composio_api_key: SecretStr | None = None
    composio_toolkits: str = "gmail,googlecalendar,github"  # empty disables tools
    composio_callback_url: str | None = None
    tool_approval_ttl_minutes: int = Field(default=10, ge=1, le=60)
    fake_composio_log: Path = Path("/var/lib/agent/fake-composio.jsonl")
    # Phase 7: bearer token of the internal tools API the dashboard's connections use.
    agent_internal_token: SecretStr | None = None

    @field_validator("litellm_agent_key", mode="before")
    @classmethod
    def _blank_is_none(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator(
        "composio_api_key", "composio_callback_url", "agent_internal_token", mode="before"
    )
    @classmethod
    def _blank_composio_is_none(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("composio_toolkits")
    @classmethod
    def _toolkits_known(cls, value: str) -> str:
        return ",".join(parse_toolkits(value))

    @field_validator("composio_callback_url")
    @classmethod
    def _callback_is_https(cls, value: str | None) -> str | None:
        if value is not None and not value.startswith("https://"):
            raise ValueError("must be an https url")
        return value

    @field_validator("brain_api_token")
    @classmethod
    def _token_not_blank(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value().strip():
            raise ValueError("must not be blank")
        return value

    @model_validator(mode="after")
    def _gateway_needs_key(self) -> Self:
        if self.agent_llm_backend == "gateway" and self.litellm_agent_key is None:
            raise ValueError("litellm_agent_key is required for the gateway backend")
        return self

    @model_validator(mode="after")
    def _live_needs_key(self) -> Self:
        if self.composio_mode == "live" and self.composio_api_key is None:
            raise ValueError("composio_api_key is required for live tools")
        return self

    @property
    def toolkits(self) -> tuple[str, ...]:
        return tuple(parse_toolkits(self.composio_toolkits))


def load_agent_settings() -> AgentSettings:
    return load_settings(AgentSettings)


__all__ = ["AgentSettings", "SettingsError", "load_agent_settings"]
