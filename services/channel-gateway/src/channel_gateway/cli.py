"""Fake-mode CLI: ``python -m channel_gateway.cli say --from 1001 "text"``.

``say`` builds a private-chat Telegram update, publishes it as an inbound message and waits for
the agent's reply to show up in the fake outbox. ``press`` does the same for an inline button on
the latest message that carried buttons. Fake mode only.
"""

import argparse
import asyncio
import json
import secrets
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, Protocol, TextIO

from cb_channels.telegram import TelegramAdapter, read_outbox
from cb_common.chat import INBOUND_MESSAGES_QUEUE, InboundChatMessage, inbound_envelope
from cb_common.queue import MessageEnvelope, QueueClient
from channel_gateway.settings import GatewaySettings, load_gateway_settings

EXIT_OK = 0
EXIT_TIMEOUT = 1
EXIT_USAGE = 2
POLL_INTERVAL = 0.25


class Publisher(Protocol):
    async def publish(self, queue: str, message: MessageEnvelope) -> None: ...


class ChatConverter(Protocol):
    def to_chat_message(self, update: Mapping[str, Any]) -> InboundChatMessage: ...


def build_callback_update(from_id: int, message_id: int, data: str) -> dict[str, Any]:
    """A private-chat ``callback_query`` Update: ``from_id`` pressed ``data`` on a message."""
    return {
        "update_id": secrets.randbelow(2**31) + 1,
        "callback_query": {
            "id": str(secrets.randbelow(2**62) + 1),
            "from": {"id": from_id, "is_bot": False, "first_name": "CLI User"},
            "message": {
                "message_id": message_id,
                "chat": {"id": from_id, "type": "private"},
            },
            "data": data,
        },
    }


def build_update(from_id: int, text: str, name: str = "CLI User") -> dict[str, Any]:
    """A private-chat Telegram Update (chat id = from id) with random update/message ids."""
    return {
        "update_id": secrets.randbelow(2**31) + 1,
        "message": {
            "message_id": secrets.randbelow(2**31) + 1,
            "date": int(time.time()),
            "from": {"id": from_id, "is_bot": False, "first_name": name},
            "chat": {"id": from_id, "type": "private", "first_name": name},
            "text": text,
        },
    }


async def run_say(
    *,
    publisher: Publisher,
    outbox_path: Path,
    from_id: int,
    text: str,
    wait_seconds: float = 30.0,
    as_json: bool = False,
    name: str = "CLI User",
    adapter: ChatConverter | None = None,
    read: Callable[[Path], list[dict[str, Any]]] = read_outbox,
    out: TextIO | None = None,
    poll_interval: float = POLL_INTERVAL,
) -> int:
    out = out or sys.stdout
    converter: ChatConverter = adapter or TelegramAdapter()
    update = build_update(from_id, text, name)
    msg = converter.to_chat_message(update)
    await publisher.publish(INBOUND_MESSAGES_QUEUE, inbound_envelope(msg))

    deadline = time.monotonic() + wait_seconds
    while True:
        for record in read(outbox_path):
            if (
                record.get("op", "send") == "send"
                and str(record.get("chat_id")) == msg.conversation_ref
                and str(record.get("reply_to")) == str(msg.message_id)
            ):
                if as_json:
                    shown = {
                        "text": record.get("text", ""),
                        "message_id": record.get("message_id"),
                        "buttons": record.get("buttons"),
                    }
                    out.write(json.dumps(shown) + "\n")
                else:
                    out.write(f"{record.get('text', '')}\n")
                return EXIT_OK
        if time.monotonic() >= deadline:
            print("timed out waiting for a reply", file=sys.stderr)
            return EXIT_TIMEOUT
        await asyncio.sleep(poll_interval)


def find_button(
    records: Sequence[Mapping[str, Any]],
    chat_id: str,
    *,
    label: str | None,
    data: str | None,
) -> tuple[str, str] | None:
    """The (message_id, callback_data) to press: the latest send to ``chat_id`` with buttons,
    then the button titled ``label`` or whose data equals ``data``."""
    for record in reversed(records):
        if (
            record.get("op", "send") != "send"
            or str(record.get("chat_id")) != chat_id
            or not record.get("buttons")
        ):
            continue
        for row in record["buttons"]:
            for button in row:
                callback_data = button.get("callback_data")
                if callback_data is None:
                    continue
                if (label is not None and button.get("text") == label) or (
                    data is not None and callback_data == data
                ):
                    return str(record["message_id"]), str(callback_data)
        return None
    return None


async def run_press(
    *,
    publisher: Publisher,
    outbox_path: Path,
    from_id: int,
    label: str | None = None,
    data: str | None = None,
    wait_seconds: float = 30.0,
    as_json: bool = False,
    adapter: ChatConverter | None = None,
    read: Callable[[Path], list[dict[str, Any]]] = read_outbox,
    out: TextIO | None = None,
    poll_interval: float = POLL_INTERVAL,
) -> int:
    """Press a button as ``from_id`` and print the resulting edit and reply texts."""
    out = out or sys.stdout
    converter: ChatConverter = adapter or TelegramAdapter()
    chat_id = str(from_id)
    before = read(outbox_path)
    found = find_button(before, chat_id, label=label, data=data)
    if found is None:
        print("no matching button found", file=sys.stderr)
        return EXIT_TIMEOUT
    message_id, callback_data = found

    update = build_callback_update(from_id, int(message_id), callback_data)
    msg = converter.to_chat_message(update)
    seen = len(before)
    await publisher.publish(INBOUND_MESSAGES_QUEUE, inbound_envelope(msg))

    deadline = time.monotonic() + wait_seconds
    edit: str | None = None
    reply: str | None = None
    while True:
        for record in read(outbox_path)[seen:]:
            if str(record.get("chat_id")) != chat_id:
                continue
            op = record.get("op", "send")
            if op == "edit" and edit is None and str(record.get("message_id")) == message_id:
                edit = str(record.get("text", ""))
            elif (
                op == "send"
                and reply is None
                and edit is not None
                and str(record.get("reply_to")) == message_id
            ):
                reply = str(record.get("text", ""))
        if reply is not None or time.monotonic() >= deadline:
            break
        await asyncio.sleep(poll_interval)

    if as_json:
        out.write(json.dumps({"edit": edit, "reply": reply}) + "\n")
    else:
        for text in (edit, reply):
            if text is not None:
                out.write(f"{text}\n")
    if edit is None:
        print("timed out waiting for an edit", file=sys.stderr)
        return EXIT_TIMEOUT
    return EXIT_OK


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="channel_gateway.cli")
    sub = parser.add_subparsers(dest="command", required=True)
    say = sub.add_parser("say", help="send a message as a fake Telegram user and print the reply")
    say.add_argument("--from", dest="from_id", type=int, required=True)
    say.add_argument("--name", default="CLI User")
    say.add_argument("--timeout", type=float, default=30.0)
    say.add_argument("--json", dest="as_json", action="store_true")
    say.add_argument("text")
    press = sub.add_parser("press", help="press a button on the latest message that has buttons")
    press.add_argument("--from", dest="from_id", type=int, required=True)
    action = press.add_mutually_exclusive_group(required=True)
    action.add_argument("--approve", action="store_true")
    action.add_argument("--reject", action="store_true")
    action.add_argument("--data", help="press the button with exactly this callback data")
    press.add_argument("--wait", type=float, default=30.0)
    press.add_argument("--json", dest="as_json", action="store_true")
    return parser


async def _say(args: argparse.Namespace, settings: GatewaySettings) -> int:
    queue = QueueClient(settings.rabbitmq_url)
    await queue.connect()
    try:
        return await run_say(
            publisher=queue,
            outbox_path=settings.fake_telegram_outbox,
            from_id=args.from_id,
            text=args.text,
            wait_seconds=args.timeout,
            as_json=args.as_json,
            name=args.name,
        )
    finally:
        await queue.close()


async def _press(args: argparse.Namespace, settings: GatewaySettings) -> int:
    queue = QueueClient(settings.rabbitmq_url)
    await queue.connect()
    try:
        return await run_press(
            publisher=queue,
            outbox_path=settings.fake_telegram_outbox,
            from_id=args.from_id,
            label="Approve" if args.approve else "Reject" if args.reject else None,
            data=args.data,
            wait_seconds=args.wait,
            as_json=args.as_json,
        )
    finally:
        await queue.close()


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    settings = load_gateway_settings()
    if settings.telegram_mode != "fake":
        print(f"the {args.command} command only works with TELEGRAM_MODE=fake", file=sys.stderr)
        return EXIT_USAGE
    if args.command == "press":
        return asyncio.run(_press(args, settings))
    return asyncio.run(_say(args, settings))


if __name__ == "__main__":
    raise SystemExit(main())
