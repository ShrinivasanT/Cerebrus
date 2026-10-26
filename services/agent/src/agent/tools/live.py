"""Live tool gateway: one Composio session per user, calls executed from our code.

The SDK is synchronous, so every call runs in ``asyncio.to_thread`` under a timeout. Errors are
mapped to ``ToolError`` subclasses *without* the SDK's message, arguments or results (they can
hold user data or keys); logs carry only the operation, the exception class and the HTTP status.
Only catalog slugs are ever offered or executed, and a write is sent exactly once, never retried.
"""

from __future__ import annotations

import asyncio
import hashlib
import re
import uuid
from collections.abc import Callable, Sequence
from typing import Any

from composio import SESSION_PRESET_DIRECT_TOOLS
from composio_client import APIStatusError, NotFoundError

from agent.ports import (
    ToolCall,
    ToolError,
    ToolkitConnection,
    ToolNotConnectedError,
    ToolResult,
    ToolSpec,
    ToolUnavailableError,
)
from agent.tools.catalog import CATALOG, TOOLKIT_LABELS, entry, slugs_for
from agent.tools.routing import ORG_USER_ID, composio_user_id
from agent.tools.sessions import SessionFactory, SqlToolSessionStore
from cb_common.logging import get_logger

log = get_logger(__name__)

SDK_TIMEOUT_SECONDS = 30.0
# The SDK's own HTTP retries are off: a write must reach Composio at most once.
_SDK_MAX_RETRIES = 0
_REJECTED_ERROR = "the request was rejected"
_TOOL_ERROR = "the tool reported an error"
# The session execute API documents no "not connected" error. A connection is checked before
# every execute; these markers are only a fallback for a connection that vanished in between.
_NOT_CONNECTED_MARKERS = ("no active connection", "connected account", "not connected")
_NOT_CONNECTED_SLUG_PARTS = ("connectedaccount", "connection")


def config_hash(toolkits: Sequence[str], slugs: Sequence[str], preset: str) -> str:
    """Identifies the session config; a change makes users get a fresh session."""
    payload = "\n".join([",".join(sorted(toolkits)), ",".join(sorted(slugs)), preset])
    return hashlib.sha256(payload.encode()).hexdigest()


class LiveToolGateway:
    def __init__(
        self,
        api_key: str,
        toolkits: Sequence[str],
        session_factory: SessionFactory,
        *,
        callback_url: str | None = None,
        composio: Any = None,
        timeout: float = SDK_TIMEOUT_SECONDS,
    ) -> None:
        unknown = [tk for tk in toolkits if tk not in TOOLKIT_LABELS]
        if unknown:
            raise ValueError(f"unknown toolkits: {', '.join(unknown)}")
        self._toolkits = tuple(dict.fromkeys(toolkits))
        self._slugs = slugs_for(self._toolkits)
        self._hash = config_hash(self._toolkits, self._slugs, SESSION_PRESET_DIRECT_TOOLS)
        self._callback_url = callback_url
        self._timeout = timeout
        self._store = SqlToolSessionStore(session_factory)
        # The org entity has no control.users row (agent.tool_sessions references it), so its
        # session id lives in memory only: a restart creates a fresh one.
        self._org_session: tuple[str, str] | None = None
        if composio is None:
            from composio import Composio

            composio = Composio(api_key=api_key, max_retries=_SDK_MAX_RETRIES, timeout=int(timeout))
        self._composio: Any = composio

    # --- SDK plumbing -------------------------------------------------------------------

    async def _sdk(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        """Runs a blocking SDK call off the event loop. Raises the SDK's own exceptions, or
        ``ToolUnavailableError`` on timeout."""
        try:
            return await asyncio.wait_for(
                asyncio.to_thread(fn, *args, **kwargs), timeout=self._timeout
            )
        except TimeoutError:
            raise ToolUnavailableError("composio did not answer in time") from None

    @staticmethod
    def _status(exc: BaseException) -> int | None:
        return exc.status_code if isinstance(exc, APIStatusError) else None

    @staticmethod
    def _looks_not_connected(exc: BaseException) -> bool:
        if not isinstance(exc, APIStatusError):
            return False
        details = exc.details
        slug = re.sub(r"[^a-z]", "", str(details.get("slug", "")).lower()) if details else ""
        return any(part in slug for part in _NOT_CONNECTED_SLUG_PARTS)

    def _unavailable(self, op: str, exc: BaseException) -> ToolUnavailableError:
        """Typed error for an SDK failure; logs class and status only."""
        if isinstance(exc, ToolUnavailableError):
            return exc
        log.warning("tool_sdk_failed", op=op, kind=type(exc).__name__, status=self._status(exc))
        return ToolUnavailableError(f"composio call failed: {op}")

    async def _stored_session(self, user_id: uuid.UUID) -> tuple[str, str] | None:
        if user_id == ORG_USER_ID:
            return self._org_session
        return await self._store.get(user_id)

    async def _put_session(self, user_id: uuid.UUID, session_id: str) -> None:
        if user_id == ORG_USER_ID:
            self._org_session = (session_id, self._hash)
            return
        await self._store.put(user_id, session_id, self._hash)

    async def _session(self, user_id: uuid.UUID) -> Any:
        """The entity's Composio session: reused when the stored config matches, else created.
        ``ORG_USER_ID`` is the shared org account (Composio user id ``org``)."""
        try:
            stored = await self._stored_session(user_id)
        except Exception as exc:
            raise self._unavailable("session_lookup", exc) from None
        if stored is not None and stored[1] == self._hash:
            try:
                return await self._sdk(self._composio.sessions.use, stored[0])
            except NotFoundError:
                log.info("tool_session_missing")  # recreated below, once
            except Exception as exc:
                raise self._unavailable("session_use", exc) from None
        try:
            session = await self._sdk(
                self._composio.sessions.create,
                user_id=composio_user_id(user_id),
                toolkits=list(self._toolkits),
                tools={tk: {"enable": slugs_for([tk])} for tk in self._toolkits},
                session_preset=SESSION_PRESET_DIRECT_TOOLS,
                sandbox={"enable": False},
            )
        except Exception as exc:
            raise self._unavailable("session_create", exc) from None
        try:
            await self._put_session(user_id, str(session.session_id))
        except Exception as exc:
            raise self._unavailable("session_store", exc) from None
        return session

    async def _connected_toolkits(self, session: Any, toolkits: Sequence[str]) -> set[str]:
        """Toolkits (of those asked) with an active connection, from ``session.toolkits``."""
        try:
            details = await self._sdk(session.toolkits, toolkits=list(toolkits))
        except Exception as exc:
            raise self._unavailable("toolkits", exc) from None
        connected: set[str] = set()
        for item in details.items:
            connection = item.connection
            if getattr(item, "is_no_auth", False) or (
                connection is not None and connection.is_active
            ):
                connected.add(str(item.slug))
        return connected

    # --- ToolGateway --------------------------------------------------------------------

    async def tools(self, user_id: uuid.UUID, toolkits: Sequence[str]) -> list[ToolSpec]:
        wanted = set(toolkits) & set(self._toolkits)
        if not wanted:
            return []
        session = await self._session(user_id)
        try:
            raw = await self._sdk(session.tools)
        except Exception as exc:
            raise self._unavailable("tools", exc) from None
        schemas: dict[str, dict[str, Any]] = {}
        for item in raw or []:
            function = item.get("function") if isinstance(item, dict) else None
            if isinstance(function, dict) and isinstance(function.get("name"), str):
                schemas[function["name"]] = function
        specs: list[ToolSpec] = []
        for e in CATALOG:
            function = schemas.get(e.slug)
            if e.toolkit not in wanted or function is None:
                continue
            parameters = function.get("parameters")
            specs.append(
                ToolSpec(
                    slug=e.slug,
                    toolkit=e.toolkit,
                    write=e.write,
                    description=str(function.get("description") or e.slug),
                    parameters=parameters if isinstance(parameters, dict) else {},
                )
            )
        return specs

    async def execute(self, user_id: uuid.UUID, call: ToolCall) -> ToolResult:
        found = entry(call.slug)
        if found is None or found.toolkit not in self._toolkits:
            raise ToolError("unknown tool")  # before any SDK call
        session = await self._session(user_id)
        if found.toolkit not in await self._connected_toolkits(session, [found.toolkit]):
            raise ToolNotConnectedError(found.toolkit)
        try:
            response = await self._sdk(session.execute, found.slug, arguments=call.arguments)
        except Exception as exc:
            if self._looks_not_connected(exc):
                raise ToolNotConnectedError(found.toolkit) from None
            status = self._status(exc)
            if isinstance(exc, ToolUnavailableError) or status is None or status in (401, 403):
                raise self._unavailable("execute", exc) from None
            if status == 429 or status >= 500:
                raise self._unavailable("execute", exc) from None
            log.info("tool_rejected", slug=found.slug, status=status)
            return ToolResult(ok=False, error=_REJECTED_ERROR)
        error = getattr(response, "error", None)
        if error:
            lowered = str(error).lower()
            if any(marker in lowered for marker in _NOT_CONNECTED_MARKERS):
                raise ToolNotConnectedError(found.toolkit)
            log.info("tool_failed", slug=found.slug)
            return ToolResult(ok=False, error=_TOOL_ERROR)
        log.info("tool_executed", slug=found.slug)
        return ToolResult(ok=True, data=getattr(response, "data", None))

    async def connect(
        self, user_id: uuid.UUID, toolkit: str, *, callback_url: str | None = None
    ) -> str | None:
        if toolkit not in self._toolkits:
            raise ToolError("toolkit not enabled")
        session = await self._session(user_id)
        if toolkit in await self._connected_toolkits(session, [toolkit]):
            return None
        try:
            request = await self._sdk(
                session.authorize, toolkit, callback_url=callback_url or self._callback_url
            )
        except Exception as exc:
            raise self._unavailable("authorize", exc) from None
        url = getattr(request, "redirect_url", None)
        if not isinstance(url, str) or not url.startswith("https://"):
            log.warning("tool_connect_url_rejected")
            raise ToolUnavailableError("composio returned no usable connect link")
        return url

    async def connections(
        self, user_id: uuid.UUID, toolkits: Sequence[str]
    ) -> list[ToolkitConnection]:
        wanted = [tk for tk in dict.fromkeys(toolkits) if tk in self._toolkits]
        if not wanted:
            return []
        session = await self._session(user_id)
        connected = await self._connected_toolkits(session, wanted)
        return [ToolkitConnection(toolkit=tk, connected=tk in connected) for tk in wanted]

    async def disconnect(self, user_id: uuid.UUID, toolkit: str) -> bool:
        if toolkit not in self._toolkits:
            raise ToolError("toolkit not enabled")
        accounts = self._composio.connected_accounts
        try:
            listing = await self._sdk(
                accounts.list,
                user_ids=[composio_user_id(user_id)],
                toolkit_slugs=[toolkit],
                limit=100,
            )
            ids = [str(item.id) for item in listing.items]
            for account_id in ids:
                await self._sdk(accounts.delete, account_id, revoke_on_delete=True)
        except Exception as exc:
            raise self._unavailable("disconnect", exc) from None
        return bool(ids)


__all__ = ["SDK_TIMEOUT_SECONDS", "LiveToolGateway", "config_hash"]
