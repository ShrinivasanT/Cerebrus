"""Services' view of dashboard settings (Phase 6). Contracts frozen in wave 0.

Wire protocol (control plane, internal network):
  GET  {CONTROL_PLANE_URL}/internal/v1/config/{service}
       Authorization: Bearer <CONFIG_TOKEN_<SERVICE>>, If-None-Match: "<revision>"
       → 200 ConfigPayload with ETag "<revision>", or 304. 401 on a bad token, 404 unknown service.
  POST {CONTROL_PLANE_URL}/internal/v1/status/{service}   body StatusReport → 204

``ConfigPayload.values`` holds only keys with a stored value (secrets decrypted); the service
resolves the rest with ``config_keys.resolve`` (env fallback, then default). Values are secrets
or admin data: never log them, only key names and the revision.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Mapping
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict, Field

from cb_common import config_keys

CONFIG_PATH = "/internal/v1/config/{service}"
STATUS_PATH = "/internal/v1/status/{service}"
DEFAULT_POLL_SECONDS = 30


class ConfigPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    service: str
    revision: int = Field(ge=0)
    values: dict[str, Any] = Field(default_factory=dict)


class StatusReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    revision: int = Field(ge=0)
    ok: bool
    # Short machine code (e.g. "telegram_unauthorized"); never an exception message.
    error_code: str | None = Field(default=None, pattern=r"^[a-z0-9_]{1,64}$")


class ConfigSnapshot(BaseModel):
    """Effective settings for one service at one revision (revision -1 = env only)."""

    model_config = ConfigDict(frozen=True)

    revision: int
    values: Mapping[str, Any]

    def get(self, key: str) -> Any:
        return self.values.get(key)


OnChange = Callable[[ConfigSnapshot], Awaitable[None]]


class RemoteConfig(Protocol):
    """Implemented by ``HttpRemoteConfig`` (track S1) and ``StaticRemoteConfig`` (tests)."""

    @property
    def snapshot(self) -> ConfigSnapshot: ...

    def subscribe(self, callback: OnChange) -> None:
        """Called after each new revision is fetched (not on 304). A raising callback is
        reported as status ok=False with its error code; it never stops the poller."""
        ...

    async def start(self) -> None:
        """First fetch (falls back to env on failure, never raises), then polls every
        ``poll_seconds`` in the background."""
        ...

    async def stop(self) -> None: ...

    async def refresh(self) -> bool:
        """One poll now. True if a new revision was applied."""
        ...

    async def report(self, *, ok: bool, error_code: str | None = None) -> None:
        """POST the status for the current revision. Never raises."""
        ...


class StaticRemoteConfig:
    """In-memory RemoteConfig for tests and for services started without a token."""

    def __init__(
        self,
        service: str,
        db_values: Mapping[str, Any] | None = None,
        env: Mapping[str, str] | None = None,
        revision: int = -1,
    ) -> None:
        self.service = service
        self._env = dict(env or {})
        self._snapshot = ConfigSnapshot(
            revision=revision, values=config_keys.resolve(service, db_values or {}, self._env)
        )
        self._callbacks: list[OnChange] = []
        self.reports: list[tuple[int, bool, str | None]] = []

    @property
    def snapshot(self) -> ConfigSnapshot:
        return self._snapshot

    def subscribe(self, callback: OnChange) -> None:
        self._callbacks.append(callback)

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None

    async def refresh(self) -> bool:
        return False

    async def report(self, *, ok: bool, error_code: str | None = None) -> None:
        self.reports.append((self._snapshot.revision, ok, error_code))

    async def push(self, db_values: Mapping[str, Any], revision: int | None = None) -> None:
        """Test helper: apply a new revision and run the callbacks like the real client."""
        rev = self._snapshot.revision + 1 if revision is None else revision
        self._snapshot = ConfigSnapshot(
            revision=rev, values=config_keys.resolve(self.service, db_values, self._env)
        )
        for cb in self._callbacks:
            try:
                await cb(self._snapshot)
            except Exception as exc:
                # Same rule as the real client: a callback's own error_code, if well formed.
                code = getattr(exc, "error_code", None)
                ok_code = isinstance(code, str) and re.fullmatch(r"[a-z0-9_]{1,64}", code)
                await self.report(ok=False, error_code=code if ok_code else "apply_failed")
                return
        await self.report(ok=True)


__all__ = [
    "CONFIG_PATH",
    "DEFAULT_POLL_SECONDS",
    "STATUS_PATH",
    "ConfigPayload",
    "ConfigSnapshot",
    "OnChange",
    "RemoteConfig",
    "StaticRemoteConfig",
    "StatusReport",
]
