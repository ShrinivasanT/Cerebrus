"""Telegram Bot API clients: real (httpx) and fake (in-memory, optional JSONL outbox).

The bot token is part of every Bot API URL, so no exception, log line or repr produced here may
contain a URL. ``TelegramApiError`` carries only a status, a retry hint and Telegram's description.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

import httpx

TELEGRAM_API_BASE = "https://api.telegram.org"
# Long-poll wait passed to getUpdates; the HTTP timeout must exceed it.
DEFAULT_POLL_TIMEOUT = 25
HTTP_TIMEOUT_SECONDS = 35.0
# Update kinds requested from Telegram: text messages and inline-button presses.
ALLOWED_UPDATES = ["message", "callback_query"]
NOT_MODIFIED = "message is not modified"


class IgnoreUpdate(Exception):
    """The update is not something the bot handles (group chat, edit, media, ...)."""


class TelegramApiError(Exception):
    """A Bot API call failed. Never includes the request URL (it contains the token)."""

    def __init__(self, status: int, description: str = "", retry_after: int | None = None) -> None:
        super().__init__(f"telegram api error {status}: {description}")
        self.status = status
        self.description = description
        self.retry_after = retry_after

    @property
    def retryable(self) -> bool:
        """429, 5xx and network errors (status 0) are worth retrying; 400/401/403/404 are not."""
        return self.status == 0 or self.status == 429 or self.status >= 500


class TelegramClient(Protocol):
    async def get_me(self) -> dict[str, Any]: ...

    async def get_updates(self, offset: int | None, poll_timeout: int) -> list[dict[str, Any]]:
        """``allowed_updates=ALLOWED_UPDATES``. Returns raw Update objects."""
        ...

    async def send_message(
        self,
        chat_id: str,
        text: str,
        reply_to: str | None,
        reply_markup: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Plain text (no parse_mode), link previews off, reply_parameters with
        allow_sending_without_reply. ``text`` must already fit 4096 characters. Returns the
        sent Message."""
        ...

    async def edit_message_text(
        self,
        chat_id: str,
        message_id: str,
        text: str,
        reply_markup: dict[str, Any] | None = None,
    ) -> None:
        """Plain-text edit. ``reply_markup=None`` removes the keyboard. Telegram's 400
        "message is not modified" is swallowed; other errors raise TelegramApiError."""
        ...

    async def answer_callback_query(
        self, callback_query_id: str, text: str | None = None
    ) -> None: ...

    async def send_chat_action(self, chat_id: str, action: str = "typing") -> None: ...

    async def set_webhook(self, url: str, secret_token: str) -> None: ...

    async def delete_webhook(self) -> None: ...

    async def aclose(self) -> None: ...


class HttpTelegramClient:
    """Real Bot API over httpx. The token only ever lives in the request URL."""

    def __init__(
        self,
        token: str,
        *,
        base_url: str = TELEGRAM_API_BASE,
        http: httpx.AsyncClient | None = None,
    ) -> None:
        self._prefix = f"{base_url.rstrip('/')}/bot{token}/"
        self._http = http or httpx.AsyncClient(timeout=HTTP_TIMEOUT_SECONDS)
        self._owns_http = http is None

    def __repr__(self) -> str:
        return "HttpTelegramClient(<redacted>)"

    async def _call(
        self,
        method: str,
        payload: dict[str, Any] | None = None,
        *,
        request_timeout: float | None = None,
    ) -> Any:
        try:
            if request_timeout is None:
                response = await self._http.post(self._prefix + method, json=payload or {})
            else:
                response = await self._http.post(
                    self._prefix + method, json=payload or {}, timeout=request_timeout
                )
        except httpx.HTTPError:
            # httpx errors can embed the request URL (and so the token): drop them entirely.
            raise TelegramApiError(0, "network error") from None
        try:
            body = response.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            raise TelegramApiError(response.status_code, "unparseable response")
        if body.get("ok") is not True:
            params = body.get("parameters")
            retry_after = params.get("retry_after") if isinstance(params, dict) else None
            status = body.get("error_code")
            raise TelegramApiError(
                status if isinstance(status, int) else response.status_code,
                str(body.get("description") or ""),
                retry_after if isinstance(retry_after, int) else None,
            )
        return body.get("result")

    async def get_me(self) -> dict[str, Any]:
        result = await self._call("getMe")
        return result if isinstance(result, dict) else {}

    async def get_updates(self, offset: int | None, poll_timeout: int) -> list[dict[str, Any]]:
        payload: dict[str, Any] = {"timeout": poll_timeout, "allowed_updates": ALLOWED_UPDATES}
        if offset is not None:
            payload["offset"] = offset
        result = await self._call(
            "getUpdates", payload, request_timeout=max(HTTP_TIMEOUT_SECONDS, poll_timeout + 10.0)
        )
        return [u for u in result if isinstance(u, dict)] if isinstance(result, list) else []

    async def send_message(
        self,
        chat_id: str,
        text: str,
        reply_to: str | None,
        reply_markup: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "text": text,
            "link_preview_options": {"is_disabled": True},
        }
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup
        if reply_to is not None:
            payload["reply_parameters"] = {
                "message_id": int(reply_to),
                "allow_sending_without_reply": True,
            }
        result = await self._call("sendMessage", payload)
        return result if isinstance(result, dict) else {}

    async def edit_message_text(
        self,
        chat_id: str,
        message_id: str,
        text: str,
        reply_markup: dict[str, Any] | None = None,
    ) -> None:
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "message_id": int(message_id),
            "text": text,
            "link_preview_options": {"is_disabled": True},
        }
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup
        try:
            await self._call("editMessageText", payload)
        except TelegramApiError as exc:
            if exc.status == 400 and NOT_MODIFIED in exc.description.lower():
                return
            raise

    async def answer_callback_query(self, callback_query_id: str, text: str | None = None) -> None:
        payload: dict[str, Any] = {"callback_query_id": callback_query_id}
        if text is not None:
            payload["text"] = text
        await self._call("answerCallbackQuery", payload)

    async def send_chat_action(self, chat_id: str, action: str = "typing") -> None:
        await self._call("sendChatAction", {"chat_id": chat_id, "action": action})

    async def set_webhook(self, url: str, secret_token: str) -> None:
        await self._call(
            "setWebhook",
            {"url": url, "secret_token": secret_token, "allowed_updates": ALLOWED_UPDATES},
        )

    async def delete_webhook(self) -> None:
        await self._call("deleteWebhook", {})

    async def aclose(self) -> None:
        if self._owns_http:
            await self._http.aclose()


class FakeTelegramClient:
    """In-memory Bot API. ``sent`` records every call that would reach Telegram's chat (send,
    edit, answer_callback); ``queue_update`` feeds get_updates. With ``outbox_path`` each record
    is also appended to that JSONL file (used by the fake-mode CLI). Records carry an ``op``:

    - ``{"op": "send", "chat_id", "text", "reply_to", "message_id", "buttons", "sent_at"}``
    - ``{"op": "edit", "chat_id", "message_id", "text", "buttons", "sent_at"}``
    - ``{"op": "answer_callback", "callback_query_id", "sent_at"}``

    ``buttons`` is the ``inline_keyboard`` list or None."""

    def __init__(self, outbox_path: Path | None = None) -> None:
        self.outbox_path = outbox_path
        self.sent: list[dict[str, Any]] = []
        self._updates: list[dict[str, Any]] = []
        self._next_message_id = 1

    def queue_update(self, update: dict[str, Any]) -> None:
        self._updates.append(update)

    def _record(self, record: dict[str, Any]) -> None:
        record["sent_at"] = datetime.now(UTC).isoformat()
        self.sent.append(record)
        if self.outbox_path is not None:
            self.outbox_path.parent.mkdir(parents=True, exist_ok=True)
            with self.outbox_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record) + "\n")

    @staticmethod
    def _buttons(reply_markup: dict[str, Any] | None) -> Any:
        return reply_markup.get("inline_keyboard") if reply_markup is not None else None

    async def get_me(self) -> dict[str, Any]:
        return {"id": 1, "is_bot": True, "username": "fake_bot"}

    async def get_updates(self, offset: int | None, poll_timeout: int) -> list[dict[str, Any]]:
        if offset is not None:
            # Like Telegram: an offset confirms (and discards) every earlier update.
            self._updates = [u for u in self._updates if int(u["update_id"]) >= offset]
        return list(self._updates)

    async def send_message(
        self,
        chat_id: str,
        text: str,
        reply_to: str | None,
        reply_markup: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        message_id = self._next_message_id
        self._next_message_id += 1
        self._record(
            {
                "op": "send",
                "chat_id": chat_id,
                "text": text,
                "reply_to": reply_to,
                "message_id": message_id,
                "buttons": self._buttons(reply_markup),
            }
        )
        return {"message_id": message_id, "chat": {"id": chat_id}, "text": text}

    async def edit_message_text(
        self,
        chat_id: str,
        message_id: str,
        text: str,
        reply_markup: dict[str, Any] | None = None,
    ) -> None:
        self._record(
            {
                "op": "edit",
                "chat_id": chat_id,
                "message_id": int(message_id),
                "text": text,
                "buttons": self._buttons(reply_markup),
            }
        )

    async def answer_callback_query(self, callback_query_id: str, text: str | None = None) -> None:
        self._record({"op": "answer_callback", "callback_query_id": callback_query_id})

    async def send_chat_action(self, chat_id: str, action: str = "typing") -> None:
        return None

    async def set_webhook(self, url: str, secret_token: str) -> None:
        return None

    async def delete_webhook(self) -> None:
        return None

    async def aclose(self) -> None:
        return None


def read_outbox(path: Path) -> list[dict[str, Any]]:
    """All records in a fake outbox file ([] if it does not exist)."""
    if not path.exists():
        return []
    records: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            records.append(json.loads(line))
    return records
