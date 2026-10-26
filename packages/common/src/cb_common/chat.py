"""Chat messages carried between the channel gateway and the agent.

``inbound_messages``: producers are the channel gateway (Telegram long-polling, fake CLI) and the
event receiver (Telegram webhook); the consumer is the agent. ``outbound_replies``: the agent
produces, the channel gateway consumes and sends. Both are ``MessageEnvelope``s whose ``type`` is
one of ``ChatMessageType`` and whose ``payload`` validates against the matching model.

Message text is user content: never log it.
"""

from datetime import datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from cb_common.queue import MessageEnvelope

INBOUND_MESSAGES_QUEUE = "inbound_messages"
OUTBOUND_REPLIES_QUEUE = "outbound_replies"

# Telegram's hard limit for one message; longer replies are split by the adapter.
MAX_INBOUND_TEXT = 4000
# Telegram's limit for inline button callback_data, in bytes.
MAX_CALLBACK_DATA = 64


class ChatMessageType(StrEnum):
    INBOUND = "chat.inbound"
    OUTBOUND = "chat.outbound"


class InboundChatMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    channel: str
    # Channel user id (Telegram: from.id as a string). Linked to a user via control.identities.
    external_user_id: str
    # Where to reply (Telegram: chat.id). DMs only, so it equals the user's private chat.
    conversation_ref: str
    message_id: str
    text: str = Field(max_length=MAX_INBOUND_TEXT)
    received_at: datetime
    # Globally unique per delivered update (Telegram: f"telegram:{update_id}").
    dedupe_key: str
    # "callback": an inline button press. message_id is then the message the button was on,
    # text is empty and callback_data carries the button's data.
    kind: Literal["message", "callback"] = "message"
    callback_data: str | None = Field(default=None, max_length=MAX_CALLBACK_DATA)

    @model_validator(mode="after")
    def _callback_has_data(self) -> "InboundChatMessage":
        if (self.kind == "callback") != (self.callback_data is not None):
            raise ValueError("callback_data is required for callbacks and only for callbacks")
        return self


class Button(BaseModel):
    """One inline button: exactly one of callback_data (pressed → inbound callback) or url."""

    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1, max_length=64)
    callback_data: str | None = Field(default=None, max_length=MAX_CALLBACK_DATA)
    url: str | None = None

    @model_validator(mode="after")
    def _one_action(self) -> "Button":
        if (self.callback_data is None) == (self.url is None):
            raise ValueError("a button needs exactly one of callback_data or url")
        if self.url is not None and not self.url.startswith("https://"):
            raise ValueError("button urls must be https")
        return self


class OutboundReply(BaseModel):
    model_config = ConfigDict(extra="forbid")

    channel: str
    conversation_ref: str
    # Message id to reply to; None sends a plain message. Ignored when editing.
    reply_to: str | None
    text: str
    # "approval": a write-action preview carrying Approve/Reject buttons.
    kind: Literal["answer", "system", "approval"] = "answer"
    # Inline keyboard rows. Only sent with a message that fits in one part (≤4096 chars).
    buttons: list[list[Button]] | None = None
    # Edit this earlier bot message (text and keyboard) instead of sending a new one. The
    # edited message keeps only ``buttons`` (None removes its keyboard).
    edit_message_id: str | None = None


def inbound_envelope(msg: InboundChatMessage, trace_id: str | None = None) -> MessageEnvelope:
    return MessageEnvelope.new(
        ChatMessageType.INBOUND.value, msg.model_dump(mode="json"), trace_id=trace_id
    )


def outbound_envelope(reply: OutboundReply, trace_id: str | None = None) -> MessageEnvelope:
    return MessageEnvelope.new(
        ChatMessageType.OUTBOUND.value, reply.model_dump(mode="json"), trace_id=trace_id
    )


def parse_inbound(envelope: MessageEnvelope) -> InboundChatMessage | None:
    """None for another message type. Raises ValidationError on a bad payload."""
    if envelope.type != ChatMessageType.INBOUND:
        return None
    return InboundChatMessage.model_validate(envelope.payload)


def parse_outbound(envelope: MessageEnvelope) -> OutboundReply | None:
    """None for another message type. Raises ValidationError on a bad payload."""
    if envelope.type != ChatMessageType.OUTBOUND:
        return None
    return OutboundReply.model_validate(envelope.payload)


__all__ = [
    "INBOUND_MESSAGES_QUEUE",
    "MAX_CALLBACK_DATA",
    "MAX_INBOUND_TEXT",
    "OUTBOUND_REPLIES_QUEUE",
    "Button",
    "ChatMessageType",
    "InboundChatMessage",
    "OutboundReply",
    "inbound_envelope",
    "outbound_envelope",
    "parse_inbound",
    "parse_outbound",
]
