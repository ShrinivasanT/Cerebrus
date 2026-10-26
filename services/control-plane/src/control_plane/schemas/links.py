from datetime import datetime

from pydantic import BaseModel, field_validator

from cb_common import channels


class LinkCodeCreate(BaseModel):
    channel: str

    @field_validator("channel")
    @classmethod
    def _available(cls, value: str) -> str:
        """Only channels in ``cb_common.channels`` that are available (not "coming soon")."""
        if value not in channels.available_ids():
            raise ValueError(f"must be one of: {', '.join(channels.available_ids())}")
        return value


class LinkCodeOut(BaseModel):
    code: str
    expires_at: datetime
    instructions: str
    # https://t.me/<bot>?start=<code> when the bot's username is known (Telegram only).
    deep_link: str | None = None


class MyIdentityOut(BaseModel):
    """The caller's own linked account. Deliberately has no ``external_id``."""

    provider: str
    created_at: datetime
