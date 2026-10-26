"""ChannelAdapter ABC and InboundMessage."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Mapping
from datetime import datetime
from typing import Any, ClassVar

from pydantic import BaseModel, Field

from cb_common.chat import Button


class InboundMessage(BaseModel):
    channel: str
    external_user_id: str
    conversation_ref: str
    message_id: str
    text: str
    received_at: datetime
    raw: dict[str, Any] = Field(default_factory=dict)


class ChannelAdapter(ABC):
    """A chat channel plug-in. Instances are created only for enabled channels."""

    name: ClassVar[str]

    def __init__(self, config: Mapping[str, Any] | None = None) -> None:
        self.config: Mapping[str, Any] = config or {}

    @abstractmethod
    def parse_incoming(self, raw: Mapping[str, Any]) -> InboundMessage:
        """Turn the channel's webhook payload into an InboundMessage."""

    @abstractmethod
    async def send_reply(
        self,
        conversation_ref: str,
        text: str,
        reply_to: str | None,
        buttons: list[list[Button]] | None = None,
    ) -> str | None:
        """Send text to a conversation, optionally as a reply to a message id and with an inline
        keyboard. Returns the id of the last message sent, if the channel reports one."""

    @abstractmethod
    def external_user_id(self, msg: InboundMessage) -> str:
        """The channel-specific id used to link this sender to a user."""
