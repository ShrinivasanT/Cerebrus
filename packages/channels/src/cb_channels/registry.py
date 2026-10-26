"""Registry of available channel adapters; only enabled ones are instantiated."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from cb_channels.base import ChannelAdapter


class UnknownChannelError(LookupError):
    """Raised when a channel name is not registered."""


class ChannelRegistry:
    def __init__(self) -> None:
        self._classes: dict[str, type[ChannelAdapter]] = {}

    def register[C: type[ChannelAdapter]](self, cls: C) -> C:
        """Register an adapter class. Usable as a decorator."""
        self._classes[cls.name] = cls
        return cls

    def get(self, name: str) -> type[ChannelAdapter]:
        try:
            return self._classes[name]
        except KeyError:
            raise UnknownChannelError(
                f"Unknown channel {name!r}; available: {', '.join(self.available()) or 'none'}"
            ) from None

    def available(self) -> list[str]:
        return sorted(self._classes)

    def load_enabled(
        self, enabled: Iterable[str], config: Mapping[str, Mapping[str, Any]]
    ) -> dict[str, ChannelAdapter]:
        """Instantiate only the enabled channels, each with its own config."""
        return {name: self.get(name)(config.get(name, {})) for name in enabled}


registry = ChannelRegistry()
