from typing import Literal

from pydantic import BaseModel, Field, SecretStr


class SignupRequest(BaseModel):
    # Plain str like LoginRequest; the domain allowlist is the real check.
    email: str = Field(min_length=3, max_length=320)
    password: SecretStr = Field(min_length=12, max_length=1024)
    name: str | None = Field(default=None, max_length=200)


class SignupOut(BaseModel):
    status: Literal["received"] = "received"
