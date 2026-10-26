"""Secrets vault schemas. Responses are metadata only: never the value or ciphertext."""

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, SecretStr

SECRET_NAME_PATTERN = r"^[a-z0-9][a-z0-9_.-]{0,127}$"


class SecretPut(BaseModel):
    # SecretStr keeps the value out of reprs, validation-error echoes and accidental logs.
    value: SecretStr = Field(min_length=1)


class SecretMeta(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    name: str
    key_version: int
    created_by: uuid.UUID
    created_at: datetime
    updated_at: datetime
