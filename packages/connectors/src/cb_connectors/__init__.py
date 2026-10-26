"""Connector interface and registry. Data sources are plug-ins that implement `Connector`.

The Google Drive connector registers itself when ``cb_connectors.google_drive`` is imported.
"""

from cb_connectors.base import (
    AclEntry,
    AclResult,
    Change,
    ChangesPage,
    Connector,
    DocumentRef,
    FetchedContent,
    GroupMembership,
    SkipDocument,
    WebhookNotice,
)
from cb_connectors.registry import (
    ConnectorRegistry,
    InvalidConnectorConfigError,
    UnknownConnectorError,
    registry,
)

__all__ = [
    "AclEntry",
    "AclResult",
    "Change",
    "ChangesPage",
    "Connector",
    "ConnectorRegistry",
    "DocumentRef",
    "FetchedContent",
    "GroupMembership",
    "InvalidConnectorConfigError",
    "SkipDocument",
    "UnknownConnectorError",
    "WebhookNotice",
    "registry",
]
