"""Drive push-notification channels: ids, tokens and stateless verification.

The channel id embeds the source id, and the channel token is ``HMAC-SHA256(secret, channel_id)``,
so the Event Receiver can verify a notice without reading the database.
"""

from __future__ import annotations

import hmac
import re
import secrets
import uuid
from collections.abc import Mapping
from hashlib import sha256

from cb_connectors.base import WebhookNotice

_CHANNEL_RE = re.compile(
    r"^cb-([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})-[0-9a-f]+$"
)


def new_channel_id(source_id: uuid.UUID) -> str:
    return f"cb-{source_id}-{secrets.token_hex(8)}"


def channel_token(secret: str, channel_id: str) -> str:
    return hmac.new(secret.encode(), channel_id.encode(), sha256).hexdigest()


def source_id_from_channel(channel_id: str) -> uuid.UUID | None:
    match = _CHANNEL_RE.match(channel_id)
    return uuid.UUID(match.group(1)) if match else None


def verify_webhook(headers: Mapping[str, str], secret: str) -> WebhookNotice | None:
    """Return the notice if the headers are well formed and the token matches, else None."""
    if not secret:
        return None
    lowered = {k.lower(): v for k, v in headers.items()}
    channel_id = lowered.get("x-goog-channel-id")
    token = lowered.get("x-goog-channel-token")
    state = lowered.get("x-goog-resource-state")
    number = lowered.get("x-goog-message-number")
    if not (channel_id and token and state and number):
        return None
    if not hmac.compare_digest(token.encode(), channel_token(secret, channel_id).encode()):
        return None
    source_id = source_id_from_channel(channel_id)
    if source_id is None:
        return None
    try:
        message_number = int(number)
    except ValueError:
        return None
    # state "sync" is the channel handshake: a valid notice the receiver acknowledges only.
    return WebhookNotice(
        source_id=source_id, channel_id=channel_id, message_number=message_number, state=state
    )
