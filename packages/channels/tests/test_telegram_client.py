import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from cb_channels.telegram import (
    FakeTelegramClient,
    HttpTelegramClient,
    TelegramApiError,
    read_outbox,
)

TOKEN = "123:SECRET"


def make_client(handler: Any, requests: list[httpx.Request] | None = None) -> HttpTelegramClient:
    def wrapped(request: httpx.Request) -> httpx.Response:
        if requests is not None:
            requests.append(request)
        return handler(request)  # type: ignore[no-any-return]

    http = httpx.AsyncClient(transport=httpx.MockTransport(wrapped))
    return HttpTelegramClient(TOKEN, base_url="https://tg.test", http=http)


def ok(result: Any) -> httpx.Response:
    return httpx.Response(200, json={"ok": True, "result": result})


async def test_send_message_request() -> None:
    seen: list[httpx.Request] = []
    client = make_client(lambda r: ok({"message_id": 5}), seen)
    result = await client.send_message("42", "hi", "7")
    assert result == {"message_id": 5}
    req = seen[0]
    assert req.method == "POST"
    assert str(req.url) == f"https://tg.test/bot{TOKEN}/sendMessage"
    body = json.loads(req.content)
    assert body == {
        "chat_id": "42",
        "text": "hi",
        "link_preview_options": {"is_disabled": True},
        "reply_parameters": {"message_id": 7, "allow_sending_without_reply": True},
    }
    assert "parse_mode" not in body


async def test_send_message_without_reply() -> None:
    seen: list[httpx.Request] = []
    client = make_client(lambda r: ok({}), seen)
    await client.send_message("42", "hi", None)
    assert "reply_parameters" not in json.loads(seen[0].content)


async def test_get_updates_params() -> None:
    seen: list[httpx.Request] = []
    client = make_client(lambda r: ok([{"update_id": 1}]), seen)
    assert await client.get_updates(10, 25) == [{"update_id": 1}]
    assert json.loads(seen[0].content) == {
        "timeout": 25,
        "offset": 10,
        "allowed_updates": ["message", "callback_query"],
    }
    assert seen[0].url.path.endswith("/getUpdates")
    await client.get_updates(None, 5)
    assert "offset" not in json.loads(seen[1].content)


async def test_other_methods() -> None:
    seen: list[httpx.Request] = []
    client = make_client(lambda r: ok(True), seen)
    await client.send_chat_action("42")
    await client.set_webhook("https://x/y", "sec")
    await client.delete_webhook()
    assert [r.url.path.rsplit("/", 1)[1] for r in seen] == [
        "sendChatAction",
        "setWebhook",
        "deleteWebhook",
    ]
    assert json.loads(seen[0].content) == {"chat_id": "42", "action": "typing"}
    assert json.loads(seen[1].content)["secret_token"] == "sec"
    assert json.loads(seen[1].content)["allowed_updates"] == ["message", "callback_query"]


async def test_get_me() -> None:
    client = make_client(lambda r: ok({"id": 1, "is_bot": True}))
    assert (await client.get_me())["id"] == 1


async def test_429_retry_after() -> None:
    client = make_client(
        lambda r: httpx.Response(
            429,
            json={
                "ok": False,
                "error_code": 429,
                "description": "Too Many Requests",
                "parameters": {"retry_after": 7},
            },
        )
    )
    with pytest.raises(TelegramApiError) as ei:
        await client.send_message("1", "x", None)
    assert ei.value.status == 429
    assert ei.value.retry_after == 7
    assert ei.value.retryable


async def test_403_not_retryable() -> None:
    client = make_client(
        lambda r: httpx.Response(
            403, json={"ok": False, "error_code": 403, "description": "Forbidden: blocked"}
        )
    )
    with pytest.raises(TelegramApiError) as ei:
        await client.send_message("1", "x", None)
    assert ei.value.status == 403
    assert not ei.value.retryable
    assert ei.value.description == "Forbidden: blocked"


async def test_5xx_retryable_even_if_not_json() -> None:
    client = make_client(lambda r: httpx.Response(502, text="<html>bad gateway</html>"))
    with pytest.raises(TelegramApiError) as ei:
        await client.get_me()
    assert ei.value.status == 502
    assert ei.value.retryable


async def test_network_error_redacted() -> None:
    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"cannot connect to {request.url}", request=request)

    client = make_client(boom)
    with pytest.raises(TelegramApiError) as ei:
        await client.send_message("1", "x", None)
    err = ei.value
    assert err.status == 0
    assert err.retryable
    assert err.__cause__ is None
    assert err.__suppress_context__
    assert "SECRET" not in str(err)
    assert "SECRET" not in repr(err)
    assert "SECRET" not in repr(client)
    assert "SECRET" not in repr(HttpTelegramClient(TOKEN))


async def test_api_error_does_not_leak_token() -> None:
    client = make_client(
        lambda r: httpx.Response(
            401, json={"ok": False, "error_code": 401, "description": "Unauthorized"}
        )
    )
    with pytest.raises(TelegramApiError) as ei:
        await client.get_me()
    assert "SECRET" not in str(ei.value) + repr(ei.value) + repr(client)


async def test_aclose_keeps_injected_http_open() -> None:
    http = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: ok({})))
    client = HttpTelegramClient(TOKEN, http=http)
    await client.aclose()
    assert not http.is_closed
    await http.aclose()


async def test_fake_offset_semantics() -> None:
    fake = FakeTelegramClient()
    for i in (1, 2, 3):
        fake.queue_update({"update_id": i})
    assert [u["update_id"] for u in await fake.get_updates(None, 0)] == [1, 2, 3]
    assert [u["update_id"] for u in await fake.get_updates(3, 0)] == [3]
    assert await fake.get_updates(4, 0) == []


async def test_fake_sent_and_outbox(tmp_path: Path) -> None:
    path = tmp_path / "sub" / "outbox.jsonl"
    assert read_outbox(path) == []
    fake = FakeTelegramClient(path)
    await fake.send_message("42", "one", "7")
    await fake.send_message("42", "two", None)
    assert [s["text"] for s in fake.sent] == ["one", "two"]
    assert fake.sent[0]["reply_to"] == "7"
    assert fake.sent[0]["message_id"] != fake.sent[1]["message_id"]
    assert {"op", "chat_id", "text", "reply_to", "message_id", "buttons", "sent_at"} <= set(
        fake.sent[0]
    )
    assert fake.sent[0]["op"] == "send"
    assert fake.sent[0]["buttons"] is None
    records = read_outbox(path)
    assert records == fake.sent
    assert len(path.read_text().splitlines()) == 2


MARKUP = {"inline_keyboard": [[{"text": "Approve", "callback_data": "a:1"}]]}


async def test_send_message_with_markup() -> None:
    seen: list[httpx.Request] = []
    client = make_client(lambda r: ok({"message_id": 5}), seen)
    await client.send_message("42", "hi", None, MARKUP)
    assert json.loads(seen[0].content)["reply_markup"] == MARKUP
    await client.send_message("42", "hi", None)
    assert "reply_markup" not in json.loads(seen[1].content)


async def test_edit_message_text_request() -> None:
    seen: list[httpx.Request] = []
    client = make_client(lambda r: ok(True), seen)
    await client.edit_message_text("42", "9", "new", MARKUP)
    await client.edit_message_text("42", "9", "new")
    assert seen[0].url.path.endswith("/editMessageText")
    body = json.loads(seen[0].content)
    assert body == {
        "chat_id": "42",
        "message_id": 9,
        "text": "new",
        "link_preview_options": {"is_disabled": True},
        "reply_markup": MARKUP,
    }
    assert "parse_mode" not in body
    assert "reply_markup" not in json.loads(seen[1].content)


async def test_edit_not_modified_swallowed_other_errors_raise() -> None:
    def not_modified(r: httpx.Request) -> httpx.Response:
        return httpx.Response(
            400,
            json={
                "ok": False,
                "error_code": 400,
                "description": "Bad Request: message is not modified: specified new message",
            },
        )

    await make_client(not_modified).edit_message_text("1", "2", "x")

    def other(r: httpx.Request) -> httpx.Response:
        return httpx.Response(
            400, json={"ok": False, "error_code": 400, "description": "Bad Request: no such"}
        )

    with pytest.raises(TelegramApiError) as ei:
        await make_client(other).edit_message_text("1", "2", "x")
    assert ei.value.status == 400


async def test_answer_callback_query_request() -> None:
    seen: list[httpx.Request] = []
    client = make_client(lambda r: ok(True), seen)
    await client.answer_callback_query("cb1")
    await client.answer_callback_query("cb1", "done")
    assert seen[0].url.path.endswith("/answerCallbackQuery")
    assert json.loads(seen[0].content) == {"callback_query_id": "cb1"}
    assert json.loads(seen[1].content) == {"callback_query_id": "cb1", "text": "done"}


async def test_new_methods_redact_token() -> None:
    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"cannot connect to {request.url}", request=request)

    client = make_client(boom)
    for call in (
        client.edit_message_text("1", "2", "x"),
        client.answer_callback_query("cb"),
        client.send_message("1", "x", None, MARKUP),
    ):
        with pytest.raises(TelegramApiError) as ei:
            await call
        assert ei.value.status == 0
        assert "SECRET" not in str(ei.value) + repr(ei.value)


async def test_fake_outbox_ops(tmp_path: Path) -> None:
    path = tmp_path / "outbox.jsonl"
    fake = FakeTelegramClient(path)
    sent = await fake.send_message("42", "pick", "7", MARKUP)
    await fake.edit_message_text("42", str(sent["message_id"]), "done")
    await fake.answer_callback_query("cb1")
    send, edit, answer = read_outbox(path)
    assert send["op"] == "send"
    assert send["buttons"] == MARKUP["inline_keyboard"]
    assert send["reply_to"] == "7"
    assert edit["op"] == "edit"
    assert edit["message_id"] == sent["message_id"]
    assert edit["text"] == "done"
    assert edit["buttons"] is None
    assert answer["op"] == "answer_callback"
    assert answer["callback_query_id"] == "cb1"
    assert all("sent_at" in r for r in (send, edit, answer))
    assert read_outbox(path) == fake.sent
