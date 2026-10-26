"""Polling client for dashboard settings (Phase 6, track S1).

``HttpRemoteConfig`` fetches ``GET {CONTROL_PLANE_URL}/internal/v1/config/{service}`` with
``If-None-Match``, keeps the last known good snapshot when the control plane is unreachable, tells
the subscribers about each new revision and reports the outcome. It logs only the service, the
revision and a status: never a value.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import random
import re
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

import httpx
from pydantic import ValidationError

from cb_common import config_keys
from cb_common.logging import get_logger
from cb_common.remote_config import (
    CONFIG_PATH,
    DEFAULT_POLL_SECONDS,
    STATUS_PATH,
    ConfigPayload,
    ConfigSnapshot,
    OnChange,
    RemoteConfig,
    StaticRemoteConfig,
    StatusReport,
)

log = get_logger(__name__)

REQUEST_TIMEOUT_SECONDS = 10.0
MAX_BACKOFF_SECONDS = 300.0
APPLY_FAILED = "apply_failed"
_CODE = re.compile(r"^[a-z0-9_]{1,64}$")


class ConfigApplyError(Exception):
    """Raised by a subscriber that could not apply a revision. ``error_code`` is the short
    machine code reported to the control plane (never include values in it)."""

    def __init__(self, error_code: str) -> None:
        super().__init__(error_code)
        self.error_code = error_code


def error_code_of(exc: BaseException) -> str:
    """The reportable code for a callback failure (``apply_failed`` unless it names a valid one)."""
    code = getattr(exc, "error_code", None)
    return code if isinstance(code, str) and _CODE.match(code) else APPLY_FAILED


class HttpRemoteConfig:
    """``RemoteConfig`` backed by the control plane's internal config API."""

    def __init__(
        self,
        service: str,
        *,
        base_url: str,
        token: str,
        env: Mapping[str, str] = os.environ,
        poll_seconds: float = DEFAULT_POLL_SECONDS,
        http: httpx.AsyncClient | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        jitter: Callable[[], float] = random.random,
    ) -> None:
        self.service = service
        self._base_url = base_url.rstrip("/")
        self._token = token
        self._env = env
        self._poll_seconds = max(float(poll_seconds), 0.0)
        self._owns_http = http is None
        self._http = http or httpx.AsyncClient(timeout=REQUEST_TIMEOUT_SECONDS)
        self._sleep = sleep
        self._jitter = jitter
        self._snapshot = ConfigSnapshot(
            revision=-1, values=config_keys.resolve(service, {}, self._env)
        )
        self._etag: str | None = None
        self._callbacks: list[OnChange] = []
        self._failures = 0
        self._lock = asyncio.Lock()
        self._task: asyncio.Task[None] | None = None

    # --- RemoteConfig -----------------------------------------------------------------------

    @property
    def snapshot(self) -> ConfigSnapshot:
        return self._snapshot

    def subscribe(self, callback: OnChange) -> None:
        self._callbacks.append(callback)

    async def start(self) -> None:
        if self._task is not None:
            return
        await self._safe_refresh()
        self._task = asyncio.create_task(self._poll_loop(), name=f"remote-config-{self.service}")

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        if self._owns_http:
            with contextlib.suppress(Exception):
                await self._http.aclose()

    async def refresh(self) -> bool:
        """One poll. True if a new revision was applied. Never raises."""
        async with self._lock:
            try:
                return await self._fetch_and_apply()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._failures += 1
                log.warning(
                    "remote_config_failed", service=self.service, error_type=type(exc).__name__
                )
                return False

    async def report(self, *, ok: bool, error_code: str | None = None) -> None:
        """POST the status for the current revision. Never raises. Nothing is reported while only
        the env snapshot (revision -1) is in use."""
        revision = self._snapshot.revision
        if revision < 0:
            return
        try:
            body = StatusReport(
                revision=revision,
                ok=ok,
                error_code=None
                if ok
                else (error_code if error_code and _CODE.match(error_code) else APPLY_FAILED),
            )
            response = await self._http.post(
                self._url(STATUS_PATH),
                headers=self._headers(),
                json=body.model_dump(mode="json"),
            )
            if response.status_code >= 300:
                log.warning(
                    "remote_config_status_rejected",
                    service=self.service,
                    revision=revision,
                    status=response.status_code,
                )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning(
                "remote_config_status_failed",
                service=self.service,
                revision=revision,
                error_type=type(exc).__name__,
            )

    # --- internals --------------------------------------------------------------------------

    def _url(self, path: str) -> str:
        return self._base_url + path.format(service=self.service)

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._token}"}

    def next_delay(self) -> float:
        """Seconds until the next poll: the interval, or jittered exponential backoff after
        consecutive failures (capped at five minutes)."""
        if self._failures == 0:
            return self._poll_seconds
        base = max(self._poll_seconds, 1.0)
        capped = min(base * float(2 ** min(self._failures, 10)), MAX_BACKOFF_SECONDS)
        return capped * (0.5 + self._jitter() / 2)

    async def _safe_refresh(self) -> None:
        await self.refresh()

    async def _poll_loop(self) -> None:
        while True:
            await self._sleep(self.next_delay())
            await self.refresh()

    async def _fetch_and_apply(self) -> bool:
        headers = self._headers()
        if self._etag is not None:
            headers["If-None-Match"] = self._etag
        response = await self._http.get(self._url(CONFIG_PATH), headers=headers)
        status = response.status_code
        if status == 304:
            self._failures = 0
            return False
        if status >= 500:
            self._failures += 1
            log.warning("remote_config_unavailable", service=self.service, status=status)
            return False
        if status != 200:
            # 401/404/other 4xx: a misconfiguration. Keep the snapshot; no tight retry loop.
            self._failures += 1
            log.warning("remote_config_rejected", service=self.service, status=status)
            return False
        try:
            payload = ConfigPayload.model_validate(response.json())
        except (ValueError, ValidationError):
            self._failures += 1
            log.warning("remote_config_invalid", service=self.service)
            return False
        self._failures = 0
        etag = response.headers.get("ETag") or f'"{payload.revision}"'
        if payload.revision == self._snapshot.revision:
            self._etag = etag
            return False
        allowed = {spec.key for spec in config_keys.keys_for(self.service)}
        db_values: dict[str, Any] = {k: v for k, v in payload.values.items() if k in allowed}
        self._snapshot = ConfigSnapshot(
            revision=payload.revision,
            values=config_keys.resolve(self.service, db_values, self._env),
        )
        self._etag = etag
        log.info("remote_config_applied", service=self.service, revision=payload.revision)
        await self._notify()
        return True

    async def _notify(self) -> None:
        snapshot = self._snapshot
        for callback in list(self._callbacks):
            try:
                await callback(snapshot)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                code = error_code_of(exc)
                log.warning(
                    "remote_config_apply_failed",
                    service=self.service,
                    revision=snapshot.revision,
                    error_code=code,
                )
                await self.report(ok=False, error_code=code)
                return
        await self.report(ok=True)


def build_remote_config(service: str, env: Mapping[str, str] = os.environ) -> RemoteConfig:
    """``HttpRemoteConfig`` when ``CONTROL_PLANE_URL`` and the service's token are set, else a
    ``StaticRemoteConfig`` that resolves from env only."""
    base_url = (env.get("CONTROL_PLANE_URL") or "").strip()
    token_var = config_keys.TOKEN_ENV.get(service)
    token = (env.get(token_var) or "").strip() if token_var else ""
    if not base_url or not token:
        log.info("remote_config_disabled", service=service)
        return StaticRemoteConfig(service, env=env)
    try:
        poll = float(env.get("CONFIG_POLL_SECONDS") or DEFAULT_POLL_SECONDS)
    except ValueError:
        poll = float(DEFAULT_POLL_SECONDS)
    return HttpRemoteConfig(
        service, base_url=base_url, token=token, env=env, poll_seconds=max(poll, 1.0)
    )


__all__ = ["ConfigApplyError", "HttpRemoteConfig", "build_remote_config", "error_code_of"]
