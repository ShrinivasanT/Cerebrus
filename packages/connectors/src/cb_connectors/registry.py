"""Registry of available connectors; only enabled ones are instantiated."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from pydantic import BaseModel, ValidationError

from cb_connectors.base import Connector


class UnknownConnectorError(LookupError):
    """Raised when a connector name is not registered."""


class InvalidConnectorConfigError(ValueError):
    """Raised when a connector config does not match its ``config_model``.

    The message names the offending fields, never their values.
    """


class ConnectorRegistry:
    def __init__(self) -> None:
        self._classes: dict[str, type[Connector]] = {}

    def register[C: type[Connector]](self, cls: C) -> C:
        """Register a connector class. Usable as a decorator."""
        self._classes[cls.name] = cls
        return cls

    def get(self, name: str) -> type[Connector]:
        try:
            return self._classes[name]
        except KeyError:
            raise UnknownConnectorError(
                f"Unknown connector {name!r}; available: {', '.join(self.available()) or 'none'}"
            ) from None

    def available(self) -> list[str]:
        return sorted(self._classes)

    def validate_config(self, name: str, config: Mapping[str, Any]) -> BaseModel:
        """Validate ``config`` against the connector's ``config_model``."""
        cls = self.get(name)
        try:
            return cls.config_model.model_validate(dict(config))
        except ValidationError as exc:
            fields = sorted({".".join(str(p) for p in e["loc"]) or "<root>" for e in exc.errors()})
            raise InvalidConnectorConfigError(
                f"Invalid config for connector {name!r}: {', '.join(fields)}"
            ) from None

    def load_enabled(
        self,
        enabled: Iterable[str],
        config: Mapping[str, Mapping[str, Any]],
        credentials: Mapping[str, Any] | None = None,
    ) -> dict[str, Connector]:
        """Instantiate only the enabled connectors, each with its own config and credentials."""
        creds = credentials or {}
        loaded: dict[str, Connector] = {}
        for name in enabled:
            self.validate_config(name, config.get(name, {}))
            loaded[name] = self.get(name)(config.get(name, {}), creds.get(name))
        return loaded


registry = ConnectorRegistry()
