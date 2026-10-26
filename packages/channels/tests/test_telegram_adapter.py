from typing import Any

import pytest

from cb_channels import registry
from cb_channels.telegram import (
    FakeTelegramClient,
    IgnoreUpdate,
    TelegramAdapter,
    split_message,
    to_reply_markup,
    verify_webhook,
)
from cb_common.chat import MAX_INBOUND_TEXT, Button


def make_update(**message_overrides: Any) -> dict[str, Any]:
    message: dict[str, Any] = {
        "message_id": 77,
        "date": 1_700_000_000,
        "from": {"id": 4242, "is_bot": False, "first_name": "A"},
        "chat": {"id": 4242, "type": "private"},
        "text": "hello",
    }
    message.update(message_overrides)
    message = {k: v for k, v in message.items() if v is not None}
    return {"update_id": 900, "message": message}


def make_callback(**overrides: Any) -> dict[str, Any]:
    query: dict[str, Any] = {
        "id": "cb-1",
        "from": {"id": 4242, "is_bot": False, "first_name": "A"},
        "message": {"message_id": 55, "chat": {"id": 4242, "type": "private"}},
        "data": "a:abc",
    }
    query.update(overrides)
    query = {k: v for k, v in query.items() if v is not None}
    return {"update_id": 901, "callback_query": query}


def test_registered() -> None:
    assert registry.get("telegram") is TelegramAdapter


def test_parse_private_text() -> None:
    msg = TelegramAdapter().parse_incoming(make_update())
    assert msg.channel == "telegram"
    assert msg.external_user_id == "4242"
    assert msg.conversation_ref == "4242"
    assert msg.message_id == "77"
    assert msg.text == "hello"
    assert msg.received_at.timestamp() == 1_700_000_000
    assert msg.raw["update_id"] == 900


@pytest.mark.parametrize(
    "update",
    [
        make_update(chat={"id": -1, "type": "group"}),
        make_update(chat={"id": -1, "type": "supergroup"}),
        {"update_id": 1, "channel_post": make_update()["message"]},
        {"update_id": 1, "edited_message": make_update()["message"]},
        make_update(text=None),
        make_update(text=None, photo=[{"file_id": "x"}]),
        make_update(**{"from": {"id": 5, "is_bot": True}}),
        make_update(**{"from": None}),
        {"message": make_update()["message"]},
    ],
)
def test_ignored_updates(update: dict[str, Any]) -> None:
    with pytest.raises(IgnoreUpdate):
        TelegramAdapter().parse_incoming(update)


def test_truncates_text() -> None:
    msg = TelegramAdapter().parse_incoming(make_update(text="x" * (MAX_INBOUND_TEXT + 500)))
    assert len(msg.text) == MAX_INBOUND_TEXT


def test_to_chat_message_dedupe_key() -> None:
    chat = TelegramAdapter().to_chat_message(make_update())
    assert chat.dedupe_key == "telegram:900"
    assert chat.text == "hello"
    with pytest.raises(IgnoreUpdate):
        TelegramAdapter().to_chat_message(make_update(text=None))


def test_callback_query_parsed() -> None:
    adapter = TelegramAdapter()
    chat = adapter.to_chat_message(make_callback())
    assert chat.kind == "callback"
    assert chat.callback_data == "a:abc"
    assert chat.text == ""
    assert chat.message_id == "55"
    assert chat.conversation_ref == "4242"
    assert chat.external_user_id == "4242"
    assert chat.dedupe_key == "telegram:901"
    assert adapter.callback_query_id(make_callback()) == "cb-1"
    assert adapter.callback_query_id(make_update()) is None


@pytest.mark.parametrize(
    "update",
    [
        make_callback(message={"message_id": 5, "chat": {"id": -1, "type": "group"}}),
        make_callback(**{"from": {"id": 5, "is_bot": True}}),
        make_callback(**{"from": None}),
        make_callback(data=None),
        make_callback(data=""),
        make_callback(data="x" * 65),
        make_callback(data="é" * 33),
        make_callback(message=None),
        make_callback(message={"chat": {"id": 1, "type": "private"}}),
        make_callback(id=None),
        {"callback_query": make_callback()["callback_query"]},
    ],
)
def test_ignored_callbacks(update: dict[str, Any]) -> None:
    with pytest.raises(IgnoreUpdate):
        TelegramAdapter().to_chat_message(update)


def test_callback_data_exactly_64_bytes_ok() -> None:
    chat = TelegramAdapter().to_chat_message(make_callback(data="x" * 64))
    assert chat.callback_data == "x" * 64


def test_to_reply_markup() -> None:
    assert to_reply_markup(None) is None
    assert to_reply_markup([[Button(text="Approve", callback_data="a:1")]]) == {
        "inline_keyboard": [[{"text": "Approve", "callback_data": "a:1"}]]
    }
    assert to_reply_markup(
        [
            [
                Button(text="Approve", callback_data="a:1"),
                Button(text="Reject", callback_data="r:1"),
            ],
            [Button(text="Open", url="https://x.test/y")],
        ]
    ) == {
        "inline_keyboard": [
            [
                {"text": "Approve", "callback_data": "a:1"},
                {"text": "Reject", "callback_data": "r:1"},
            ],
            [{"text": "Open", "url": "https://x.test/y"}],
        ]
    }


def test_split_short_and_empty() -> None:
    assert split_message("hi") == ["hi"]
    assert split_message("") == []


def test_split_paragraph_boundary() -> None:
    assert split_message("a" * 60 + "\n\n" + "b" * 60, 100) == ["a" * 60, "b" * 60]


def test_split_line_boundary() -> None:
    assert split_message("a" * 60 + "\n" + "b" * 60, 100) == ["a" * 60, "b" * 60]


def test_split_hard() -> None:
    assert split_message("x" * 250, 100) == ["x" * 100, "x" * 100, "x" * 50]


def test_split_limits_and_content_preserved() -> None:
    text = "\n\n".join("word " * 30 + str(i) for i in range(40)) + "y" * 500
    parts = split_message(text, 200)
    assert all(0 < len(p) <= 200 for p in parts)

    def squash(s: str) -> str:
        return s.replace("\n", "").replace(" ", "")

    assert squash("".join(parts)) == squash(text)


async def test_send_reply_parts_only_first_replies() -> None:
    client = FakeTelegramClient()
    adapter = TelegramAdapter(client=client)
    await adapter.send_reply("4242", "a" * 4000 + "\n\n" + "b" * 4000, "77")
    assert [r["reply_to"] for r in client.sent] == ["77", None]
    assert all(len(r["text"]) <= 4096 for r in client.sent)
    assert all(r["chat_id"] == "4242" for r in client.sent)


async def test_send_reply_buttons_on_last_part_and_returns_last_id() -> None:
    client = FakeTelegramClient()
    adapter = TelegramAdapter(client=client)
    buttons = [[Button(text="Approve", callback_data="a:1")]]
    last = await adapter.send_reply("4242", "a" * 4000 + "\n\n" + "b" * 4000, "77", buttons)
    assert [r["buttons"] for r in client.sent] == [
        None,
        [[{"text": "Approve", "callback_data": "a:1"}]],
    ]
    assert last == str(client.sent[-1]["message_id"])
    assert await adapter.send_reply("4242", "plain", None) == str(client.sent[-1]["message_id"])
    assert client.sent[-1]["buttons"] is None
    assert await adapter.send_reply("4242", "", None) is None


async def test_edit_message_truncates_and_answer_callback() -> None:
    client = FakeTelegramClient()
    adapter = TelegramAdapter(client=client)
    await adapter.edit_message("4242", "9", "x" * 5000, [[Button(text="Go", url="https://a.test")]])
    await adapter.edit_message("4242", "9", "done")
    await adapter.answer_callback("cb-1")
    edit, bare, answer = client.sent
    assert edit["op"] == "edit"
    assert len(edit["text"]) == 4096
    assert edit["buttons"] == [[{"text": "Go", "url": "https://a.test"}]]
    assert bare["buttons"] is None
    assert answer == {
        "op": "answer_callback",
        "callback_query_id": "cb-1",
        "sent_at": answer["sent_at"],
    }


async def test_edit_and_answer_require_client() -> None:
    with pytest.raises(RuntimeError):
        await TelegramAdapter().edit_message("1", "2", "x")
    with pytest.raises(RuntimeError):
        await TelegramAdapter().answer_callback("cb")


async def test_send_reply_requires_client() -> None:
    with pytest.raises(RuntimeError):
        await TelegramAdapter().send_reply("1", "x", None)


def test_verify_webhook() -> None:
    assert verify_webhook({"x-telegram-bot-api-secret-token": "s3"}, "s3")
    assert verify_webhook({"X-TELEGRAM-BOT-API-SECRET-TOKEN": "s3"}, "s3")
    assert not verify_webhook({"X-Telegram-Bot-Api-Secret-Token": "bad"}, "s3")
    assert not verify_webhook({}, "s3")
    assert not verify_webhook({"X-Telegram-Bot-Api-Secret-Token": ""}, "")
