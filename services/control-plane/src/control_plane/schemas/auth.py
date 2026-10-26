from typing import Literal

from pydantic import BaseModel, Field


class LoginRequest(BaseModel):
    # Plain str on purpose: a strict email validator could lock out an admin whose
    # bootstrap address uses a reserved domain such as ".local".
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=1, max_length=1024)


class RefreshRequest(BaseModel):
    refresh_token: str = Field(min_length=1, max_length=512)


class LogoutRequest(BaseModel):
    refresh_token: str = Field(min_length=1, max_length=512)


class TokenPair(BaseModel):
    access_token: str
    refresh_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int


class GoogleLoginResponse(TokenPair):
    user_status: str
    created: bool
