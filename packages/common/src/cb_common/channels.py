"""Chat channels a user can link (Phase 7). Link codes, the Connections page and onboarding all
take this list; a channel that is not ``available`` shows as "coming soon" and its link codes
are refused. WhatsApp is designed for here and built later as a second ``ChannelAdapter``.
"""

from __future__ import annotations

from dataclasses import dataclass

TELEGRAM = "telegram"
WHATSAPP = "whatsapp"


@dataclass(frozen=True)
class Channel:
    id: str
    label: str
    available: bool


CHANNELS: tuple[Channel, ...] = (
    Channel(TELEGRAM, "Telegram", available=True),
    Channel(WHATSAPP, "WhatsApp", available=False),
)

BY_ID: dict[str, Channel] = {c.id: c for c in CHANNELS}


def get(channel_id: str) -> Channel | None:
    return BY_ID.get(channel_id)


def available_ids() -> tuple[str, ...]:
    return tuple(c.id for c in CHANNELS if c.available)


__all__ = ["BY_ID", "CHANNELS", "TELEGRAM", "WHATSAPP", "Channel", "available_ids", "get"]
