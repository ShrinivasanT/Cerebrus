"""Brain API settings: the common ones plus the bearer token and embedding configuration."""

from typing import Literal, Self

from pydantic import Field, SecretStr, field_validator, model_validator

from cb_common.settings import CommonSettings, SettingsError, load_settings


class BrainApiSettings(CommonSettings):
    """``DATABASE_URL`` must connect as the ``brain_search`` role."""

    brain_api_token: SecretStr
    embeddings_backend: Literal["fake", "gateway"] = "fake"
    embedding_model: str | None = None
    embedding_dim: int = Field(default=1536, ge=1)
    litellm_brain_key: SecretStr | None = None

    @field_validator("litellm_brain_key", "embedding_model", mode="before")
    @classmethod
    def _blank_is_none(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("brain_api_token")
    @classmethod
    def _token_not_blank(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value().strip():
            raise ValueError("must not be blank")
        return value

    @model_validator(mode="after")
    def _gateway_needs_key_and_model(self) -> Self:
        if self.embeddings_backend == "gateway":
            if self.litellm_brain_key is None:
                raise ValueError("litellm_brain_key is required for the gateway backend")
            if self.embedding_model is None:
                raise ValueError("embedding_model is required for the gateway backend")
        return self


def load_brain_api_settings() -> BrainApiSettings:
    return load_settings(BrainApiSettings)


__all__ = ["BrainApiSettings", "SettingsError", "load_brain_api_settings"]
