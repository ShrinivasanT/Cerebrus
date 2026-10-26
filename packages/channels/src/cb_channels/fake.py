"""In-memory channel for tests. Records sent replies."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any, ClassVar

from cb_channels.base import ChannelAdapter, InboundMessage
from cb_common.chat import Button


class FakeChannel(ChannelAdapter):
    name: ClassVar[str] = "fake"

    def __init__(self, config: Mapping[str, Any] | None = None) -> None:
        super().__init__(config)
        self.sent: list[tuple[str, str, str | None]] = []
        # Buttons passed with each send, parallel to ``sent``.
        self.buttons: list[list[list[Button]] | None] = []

    def parse_incoming(self, raw: Mapping[str, Any]) -> InboundMessage:
        return InboundMessage(
            channel=self.name,
            external_user_id=str(raw["user"]),
            conversation_ref=str(raw["conversation"]),
            message_id=str(raw["id"]),
            text=str(raw["text"]),
            received_at=datetime.now(UTC),
            raw=dict(raw),
        )

    async def send_reply(
        self,
        conversation_ref: str,
        text: str,
        reply_to: str | None,
        buttons: list[list[Button]] | None = None,
    ) -> None:
        self.sent.append((conversation_ref, text, reply_to))
        self.buttons.append(buttons)

    def external_user_id(self, msg: InboundMessage) -> str:
        return msg.external_user_id
