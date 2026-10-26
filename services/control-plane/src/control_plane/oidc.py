"""Google OIDC client built from the dashboard settings (``oidc.*``), rebuilt when they change.

Values come from ``config_service.effective_value`` (DB → env fallback); this module never logs
them. The Authlib client is cached for the current ``(issuer, client_id, client_secret)`` and
replaced as soon as any of them differs, so an admin change takes effect on the next request.
"""

from typing import Any

from authlib.integrations.starlette_client import OAuth
from sqlalchemy.ext.asyncio import AsyncSession

from control_plane import config_service
from control_plane.security import SecretsCipher
from control_plane.settings import ControlPlaneSettings

__all__ = ["GoogleNotConfiguredError", "OidcConfig", "get_google_client", "load_config"]


class GoogleNotConfiguredError(Exception):
    """Google client id, secret or workspace domain is missing."""


class OidcConfig:
    """Effective OIDC values. ``repr`` hides the secret."""

    __slots__ = ("client_id", "client_secret", "workspace_domain")

    def __init__(self, client_id: str, client_secret: str, workspace_domain: str) -> None:
        self.client_id = client_id
        self.client_secret = client_secret
        self.workspace_domain = workspace_domain

    def __repr__(self) -> str:
        return (
            f"OidcConfig(client_id={self.client_id!r}, workspace_domain={self.workspace_domain!r})"
        )


async def _value(
    session: AsyncSession | None, cipher: SecretsCipher, settings: ControlPlaneSettings, key: str
) -> Any:
    if session is None:
        return None
    return await config_service.effective_value(session, cipher, settings, key)


_cache: tuple[tuple[str, str, str], Any] | None = None


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


async def load_config(
    session: AsyncSession | None, cipher: SecretsCipher, settings: ControlPlaneSettings
) -> OidcConfig:
    """Effective OIDC values, falling back to the startup settings when a key resolves empty."""
    client_id = _text(await _value(session, cipher, settings, "oidc.client_id")) or _text(
        settings.oidc_client_id
    )
    client_secret = _text(await _value(session, cipher, settings, "oidc.client_secret")) or _text(
        settings.oidc_client_secret.get_secret_value() if settings.oidc_client_secret else ""
    )
    domain = (
        _text(await _value(session, cipher, settings, "oidc.workspace_domain"))
        or _text(settings.google_workspace_domain)
    ).lower()
    if not (client_id and client_secret and domain):
        raise GoogleNotConfiguredError
    return OidcConfig(client_id, client_secret, domain)


def _build(settings: ControlPlaneSettings, config: OidcConfig) -> Any:
    oauth = OAuth()
    oauth.register(
        name="google",
        server_metadata_url=f"{settings.oidc_issuer.rstrip('/')}/.well-known/openid-configuration",
        client_id=config.client_id,
        client_secret=config.client_secret,
        client_kwargs={"scope": "openid email profile"},
    )
    return oauth.google


def get_google_client(settings: ControlPlaneSettings, config: OidcConfig) -> Any:
    """The cached Authlib Google client for ``config``; rebuilt when the values changed."""
    global _cache
    key = (settings.oidc_issuer, config.client_id, config.client_secret)
    if _cache is None or _cache[0] != key:
        _cache = (key, _build(settings, config))
    return _cache[1]


def reset_cache() -> None:
    """Drop the cached client (tests)."""
    global _cache
    _cache = None
