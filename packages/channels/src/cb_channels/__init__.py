"""Channel adapter interface and registry. Chat channels are plug-ins implementing it."""

from cb_channels.base import ChannelAdapter, InboundMessage
from cb_channels.registry import ChannelRegistry, UnknownChannelError, registry
from cb_channels.telegram.adapter import TelegramAdapter

registry.register(TelegramAdapter)

__all__ = [
    "ChannelAdapter",
    "ChannelRegistry",
    "InboundMessage",
    "UnknownChannelError",
    "registry",
]
