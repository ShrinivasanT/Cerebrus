"""Dashboard settings: storage, effective values and service payloads (track CB).

Non-secret values live in control.settings, secrets in the vault as
``config_keys.secret_name(key)``; every write bumps control.config_revision in the caller's
transaction. Functions here never commit: the caller (a router) audits and commits. Values are
secrets or admin data: never log them, only key names and the revision.
"""

import json
import os
import time
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from cb_common import config_keys
from cb_common.config_keys import ConfigKey
from cb_common.logging import get_logger
from cb_common.models import ConfigRevision, Secret, Setting
from cb_common.remote_config import ConfigPayload
from control_plane.schemas.settings import SettingsOut, SettingView
from control_plane.secrets_service import delete_secret, put_secret
from control_plane.security import DecryptionError, EncryptedSecret, SecretsCipher
from control_plane.settings import ControlPlaneSettings

log = get_logger(__name__)

CACHE_SECONDS = 3.0


@dataclass(frozen=True)
class _Stored:
    """A stored value. ``readable`` is False for a vault entry that cannot be decrypted."""

    value: Any
    updated_at: datetime | None
    updated_by: uuid.UUID | None
    readable: bool = True


class _Cache:
    """Stored values of the control plane's own keys, for a few seconds."""

    def __init__(self) -> None:
        self.at = 0.0
        self.values: dict[str, Any] | None = None


_cache = _Cache()


def invalidate_cache() -> None:
    """Forget cached values (called after every write)."""
    _cache.values = None


async def _load_stored(
    session: AsyncSession, cipher: SecretsCipher, specs: Iterable[ConfigKey]
) -> dict[str, _Stored]:
    """Stored values of ``specs`` by key (secrets decrypted). Two queries at most."""
    plain = [s.key for s in specs if not s.secret]
    secret_specs = {config_keys.secret_name(s.key): s for s in specs if s.secret}
    out: dict[str, _Stored] = {}
    if plain:
        for row in await session.scalars(select(Setting).where(Setting.key.in_(plain))):
            out[row.key] = _Stored(row.value, row.updated_at, row.updated_by)
    if secret_specs:
        for secret in await session.scalars(
            select(Secret).where(Secret.name.in_(list(secret_specs)))
        ):
            spec = secret_specs[secret.name]
            try:
                text = cipher.decrypt(
                    EncryptedSecret(secret.ciphertext, secret.nonce, secret.key_version),
                    aad=secret.name,
                )
                value: Any = json.loads(text) if spec.type == "json" else text
            except (DecryptionError, ValueError):
                log.error("config_secret_unreadable", setting=spec.key)
                out[spec.key] = _Stored(None, secret.updated_at, None, readable=False)
                continue
            out[spec.key] = _Stored(value, secret.updated_at, None)
    return out


def _env_value(spec: ConfigKey, settings: ControlPlaneSettings) -> Any:
    """The env fallback of ``spec`` as this process sees it, or None.

    The control plane's own keys come from its parsed settings (which may have read a .env
    file); everything else from ``os.environ``.
    """
    raw: str | None
    match spec.key:
        case "oidc.client_id":
            raw = settings.oidc_client_id
        case "oidc.client_secret":
            raw = (
                settings.oidc_client_secret.get_secret_value()
                if settings.oidc_client_secret
                else None
            )
        case "oidc.workspace_domain":
            raw = settings.google_workspace_domain
        case "signup.allowed_domains":
            raw = settings.signup_allowed_domains
        case "signup.password_enabled":
            # The settings field defaults to the registry default: count it as env only when it
            # differs or the variable is really set.
            unchanged = settings.signup_password_enabled == spec.default
            raw = (
                None
                if unchanged and spec.env not in os.environ
                else str(settings.signup_password_enabled)
            )
        case _:
            raw = os.environ.get(spec.env) if spec.env else None
    return config_keys.parse_env(spec.key, raw)


async def get_revision(session: AsyncSession) -> int:
    """The current config revision (0 before the first write)."""
    value = await session.scalar(select(ConfigRevision.revision).where(ConfigRevision.id == 1))
    return int(value or 0)


async def bump_revision(session: AsyncSession) -> int:
    """Increment control.config_revision in the caller's transaction; returns the new value."""
    stmt = (
        pg_insert(ConfigRevision)
        .values(id=1, revision=1)
        .on_conflict_do_update(
            index_elements=[ConfigRevision.id],
            set_={"revision": ConfigRevision.revision + 1, "updated_at": func.now()},
        )
        .returning(ConfigRevision.revision)
    )
    return int((await session.execute(stmt)).scalar_one())


async def effective_value(
    session: AsyncSession, cipher: SecretsCipher, settings: ControlPlaneSettings, key: str
) -> Any:
    """DB value (secrets decrypted) → env fallback → registry default. For control-plane keys
    (oidc.*, signup.*) the stored values are cached for a few seconds.

    Raises KeyError for an unknown key."""
    spec = config_keys.get(key)
    if spec.services == (config_keys.CONTROL_PLANE,):
        now = time.monotonic()
        if _cache.values is None or now - _cache.at > CACHE_SECONDS:
            stored = await _load_stored(
                session, cipher, config_keys.keys_for(config_keys.CONTROL_PLANE)
            )
            _cache.values = {k: v.value for k, v in stored.items() if v.readable}
            _cache.at = now
        db_values = _cache.values
    else:
        stored = await _load_stored(session, cipher, [spec])
        db_values = {k: v.value for k, v in stored.items() if v.readable}
    if key in db_values:
        return db_values[key]
    from_env = _env_value(spec, settings)
    return from_env if from_env is not None else spec.default


async def payload_for(session: AsyncSession, cipher: SecretsCipher, service: str) -> ConfigPayload:
    """Stored values (secrets decrypted) of the keys ``service`` receives, plus the revision.

    The revision is read first, so the values are at least as new as the revision reported."""
    revision = await get_revision(session)
    stored = await _load_stored(session, cipher, config_keys.keys_for(service))
    values = {k: v.value for k, v in stored.items() if v.readable}
    return ConfigPayload(service=service, revision=revision, values=values)


def _view(
    spec: ConfigKey, stored: _Stored | None, settings: ControlPlaneSettings | None
) -> SettingView:
    source: str
    value: Any = None
    hint: str | None = None
    if stored is not None:
        source, is_set = "db", True
        if spec.secret:
            if stored.readable:
                # A JSON credential has no meaningful tail: never show part of it.
                hint = "set" if spec.type == "json" else config_keys.mask(stored.value)
        else:
            value = stored.value
    else:
        fallback = _env_value(spec, settings) if settings is not None else None
        if fallback is not None:
            source, is_set = "env", True
            value = None if spec.secret else fallback
        elif spec.default is not None:
            source, is_set, value = "default", not spec.secret, spec.default
        else:
            source, is_set = "unset", False
    return SettingView.model_validate(
        {
            "key": spec.key,
            "group": spec.group,
            "type": spec.type,
            "label": spec.label,
            "help": spec.help,
            "choices": list(spec.choices),
            "min": spec.min,
            "max": spec.max,
            "secret": spec.secret,
            "services": list(spec.services),
            "warning": spec.warning,
            "source": source,
            "value": value,
            "is_set": is_set,
            "hint": hint,
            "updated_at": stored.updated_at if stored else None,
            "updated_by": stored.updated_by if stored else None,
        }
    )


async def settings_view(
    session: AsyncSession,
    cipher: SecretsCipher,
    settings: ControlPlaneSettings,
    group: str | None = None,
) -> SettingsOut:
    """Every registry key (optionally one group) as the dashboard shows it. Secrets are masked."""
    specs: Sequence[ConfigKey] = [
        s for s in config_keys.REGISTRY if group is None or s.group == group
    ]
    revision = await get_revision(session)
    stored = await _load_stored(session, cipher, specs)
    return SettingsOut(
        revision=revision, items=[_view(s, stored.get(s.key), settings) for s in specs]
    )


async def put_setting(
    session: AsyncSession, cipher: SecretsCipher, key: str, value: Any, actor_id: uuid.UUID
) -> SettingView:
    """Validate and store ``value`` (vault for secrets, control.settings otherwise) and bump the
    revision, all in the caller's transaction (the router audits ``setting.update`` and commits).

    Raises KeyError for an unknown key and ConfigValueError for an invalid value (the message
    never contains the value)."""
    spec = config_keys.BY_KEY.get(key)
    if spec is None:
        raise KeyError(key)
    normalised = config_keys.validate(key, value)
    if spec.secret:
        text = json.dumps(normalised) if spec.type == "json" else str(normalised)
        row, _ = await put_secret(session, cipher, config_keys.secret_name(key), text, actor_id)
        stored = _Stored(normalised, row.updated_at, None)
    else:
        stmt = (
            pg_insert(Setting)
            .values(key=key, value=normalised, updated_by=actor_id, updated_at=func.now())
            .on_conflict_do_update(
                index_elements=[Setting.key],
                set_={"value": normalised, "updated_by": actor_id, "updated_at": func.now()},
            )
            .returning(Setting.updated_at)
        )
        stored = _Stored(normalised, (await session.execute(stmt)).scalar_one(), actor_id)
    await bump_revision(session)
    invalidate_cache()
    log.info("setting_updated", setting=key)
    return _view(spec, stored, None)


async def delete_setting(session: AsyncSession, key: str) -> bool:
    """Remove a stored value (back to the env fallback) and bump the revision. False when nothing
    was stored. The router audits ``setting.delete`` and commits. Raises KeyError for an
    unknown key."""
    spec = config_keys.BY_KEY.get(key)
    if spec is None:
        raise KeyError(key)
    if spec.secret:
        deleted = await delete_secret(session, config_keys.secret_name(key))
    else:
        result = await session.execute(
            delete(Setting).where(Setting.key == key).returning(Setting.key)
        )
        deleted = result.first() is not None
    if deleted:
        await bump_revision(session)
        invalidate_cache()
        log.info("setting_deleted", setting=key)
    return deleted
