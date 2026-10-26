import asyncio
import io
import json
from pathlib import Path
from typing import Any

import pytest

from cb_common.chat import INBOUND_MESSAGES_QUEUE, parse_inbound
from channel_gateway import cli
from channel_gateway.testing import FakeQueue, StubAdapter, make_settings, read_jsonl


class AutoReplyQueue(FakeQueue):
    """Writes a reply to the outbox as soon as a message is published."""

    def __init__(self, outbox: Path, *, reply_to_offset: int = 0) -> None:
        super().__init__()
        self.outbox = outbox
        self.offset = reply_to_offset

    async def publish(self, queue: str, message: Any) -> None:
        await super().publish(queue, message)
        msg = parse_inbound(message)
        assert msg is not None
        records = [
            {"chat_id": "999", "text": "other chat", "reply_to": msg.message_id},
            {"chat_id": msg.conversation_ref, "text": "wrong reply", "reply_to": "0"},
            {
                "chat_id": msg.conversation_ref,
                "text": "the answer",
                "reply_to": str(int(msg.message_id) + self.offset),
            },
        ]
        with self.outbox.open("a") as f:
            for r in records:
                f.write(json.dumps(r) + "\n")


async def test_say_prints_matching_reply(tmp_path: Path) -> None:
    outbox = tmp_path / "outbox.jsonl"
    queue = AutoReplyQueue(outbox)
    out = io.StringIO()
    code = await cli.run_say(
        publisher=queue,
        outbox_path=outbox,
        from_id=1001,
        text="hi",
        wait_seconds=2,
        adapter=StubAdapter(),
        read=read_jsonl,
        out=out,
        poll_interval=0.01,
    )
    assert code == 0
    assert out.getvalue() == "the answer\n"
    name, envelope = queue.published[0]
    assert name == INBOUND_MESSAGES_QUEUE
    msg = parse_inbound(envelope)
    assert msg is not None
    assert msg.conversation_ref == "1001" and msg.external_user_id == "1001"
    assert msg.dedupe_key.startswith("telegram:")


async def test_say_json_output(tmp_path: Path) -> None:
    outbox = tmp_path / "o.jsonl"
    out = io.StringIO()
    code = await cli.run_say(
        publisher=AutoReplyQueue(outbox),
        outbox_path=outbox,
        from_id=5,
        text="hi",
        wait_seconds=2,
        as_json=True,
        adapter=StubAdapter(),
        read=read_jsonl,
        out=out,
        poll_interval=0.01,
    )
    assert code == 0
    assert json.loads(out.getvalue()) == {
        "text": "the answer",
        "message_id": None,
        "buttons": None,
    }


async def test_say_json_includes_message_id_and_buttons(tmp_path: Path) -> None:
    outbox = tmp_path / "o.jsonl"
    kb = [[{"text": "Approve", "callback_data": "a:1"}]]

    class Q(AutoReplyQueue):
        async def publish(self, queue: str, message: Any) -> None:
            await FakeQueue.publish(self, queue, message)
            msg = parse_inbound(message)
            assert msg is not None
            rec = {
                "op": "send",
                "chat_id": msg.conversation_ref,
                "text": "preview",
                "reply_to": msg.message_id,
                "message_id": 77,
                "buttons": kb,
            }
            outbox.write_text(json.dumps(rec) + "\n")

    out = io.StringIO()
    code = await cli.run_say(
        publisher=Q(outbox),
        outbox_path=outbox,
        from_id=5,
        text="hi",
        wait_seconds=2,
        as_json=True,
        adapter=StubAdapter(),
        read=read_jsonl,
        out=out,
        poll_interval=0.01,
    )
    assert code == 0
    assert json.loads(out.getvalue()) == {"text": "preview", "message_id": 77, "buttons": kb}


async def test_say_times_out_when_reply_does_not_match(tmp_path: Path) -> None:
    outbox = tmp_path / "o.jsonl"
    code = await cli.run_say(
        publisher=AutoReplyQueue(outbox, reply_to_offset=1),
        outbox_path=outbox,
        from_id=5,
        text="hi",
        wait_seconds=0.1,
        adapter=StubAdapter(),
        read=read_jsonl,
        out=io.StringIO(),
        poll_interval=0.01,
    )
    assert code == 1


def test_main_non_fake_mode_exits_2(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RABBITMQ_URL", "amqp://x@127.0.0.1:1/")
    monkeypatch.setenv("TELEGRAM_MODE", "polling")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "tok")
    assert cli.main(["say", "--from", "1", "hi"]) == 2


def test_main_fake_mode_runs_say(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("RABBITMQ_URL", "amqp://x@127.0.0.1:1/")
    seen: list[tuple[int, str]] = []

    async def fake_say(args: Any, settings: Any) -> int:
        seen.append((args.from_id, args.text))
        assert settings.telegram_mode == "fake"
        return 0

    monkeypatch.setattr(cli, "_say", fake_say)
    assert cli.main(["say", "--from", "42", "--timeout", "1", "hello"]) == 0
    assert seen == [(42, "hello")]


def test_build_update_is_private_chat() -> None:
    u = cli.build_update(77, "x")
    assert u["message"]["chat"] == {"id": 77, "type": "private", "first_name": "CLI User"}
    assert u["message"]["from"]["id"] == 77 and u["message"]["from"]["is_bot"] is False
    assert make_settings().telegram_mode == "fake"
    assert asyncio.iscoroutinefunction(cli.run_say)


KB = [[{"text": "Approve", "callback_data": "a:1"}, {"text": "Reject", "callback_data": "r:1"}]]


def send_rec(
    chat: str, mid: int, buttons: Any = None, reply_to: str | None = "1"
) -> dict[str, Any]:
    return {
        "op": "send",
        "chat_id": chat,
        "text": f"msg{mid}",
        "reply_to": reply_to,
        "message_id": mid,
        "buttons": buttons,
    }


class PressQueue(FakeQueue):
    """Appends the bot's edit (and optionally a reply) to the outbox once a press arrives."""

    def __init__(self, outbox: Path, *, edit: bool = True, reply: bool = True) -> None:
        super().__init__()
        self.outbox, self.edit, self.reply = outbox, edit, reply

    async def publish(self, queue: str, message: Any) -> None:
        await super().publish(queue, message)
        msg = parse_inbound(message)
        assert msg is not None
        recs: list[dict[str, Any]] = []
        if self.edit:
            recs.append(
                {
                    "op": "edit",
                    "chat_id": msg.conversation_ref,
                    "message_id": msg.message_id,
                    "text": "Approved - done.",
                    "buttons": None,
                }
            )
        if self.reply:
            recs.append(
                {
                    "op": "send",
                    "chat_id": msg.conversation_ref,
                    "text": "result",
                    "reply_to": msg.message_id,
                    "message_id": 90,
                    "buttons": None,
                }
            )
        with self.outbox.open("a") as f:
            for r in recs:
                f.write(json.dumps(r) + "\n")


def seed(outbox: Path) -> None:
    recs = [
        send_rec("5", 10, KB),
        {"op": "edit", "chat_id": "5", "message_id": "10", "text": "stale edit", "buttons": None},
        send_rec("5", 11, None),
        send_rec("6", 12, KB),
    ]
    outbox.write_text("".join(json.dumps(r) + "\n" for r in recs))


async def press(outbox: Path, queue: FakeQueue, **kwargs: Any) -> tuple[int, str]:
    out = io.StringIO()
    code = await cli.run_press(
        publisher=queue,
        outbox_path=outbox,
        from_id=5,
        wait_seconds=kwargs.pop("wait_seconds", 2),
        adapter=StubAdapter(),
        read=read_jsonl,
        out=out,
        poll_interval=0.01,
        **kwargs,
    )
    return code, out.getvalue()


@pytest.mark.parametrize(("label", "data"), [("Approve", "a:1"), ("Reject", "r:1")])
async def test_press_publishes_callback_and_prints_edit_and_reply(
    tmp_path: Path, label: str, data: str
) -> None:
    outbox = tmp_path / "o.jsonl"
    seed(outbox)
    queue = PressQueue(outbox)
    code, text = await press(outbox, queue, label=label)
    assert code == 0
    assert text == "Approved - done.\nresult\n"
    name, envelope = queue.published[0]
    assert name == INBOUND_MESSAGES_QUEUE
    msg = parse_inbound(envelope)
    assert msg is not None
    assert msg.kind == "callback" and msg.callback_data == data and msg.text == ""
    assert msg.message_id == "10" and msg.conversation_ref == "5"
    assert msg.external_user_id == "5"


async def test_press_json_and_data_match(tmp_path: Path) -> None:
    outbox = tmp_path / "o.jsonl"
    seed(outbox)
    code, text = await press(outbox, PressQueue(outbox), data="r:1", as_json=True)
    assert code == 0
    assert json.loads(text) == {"edit": "Approved - done.", "reply": "result"}


async def test_press_without_matching_button_exits_1(tmp_path: Path) -> None:
    outbox = tmp_path / "o.jsonl"
    seed(outbox)
    queue = PressQueue(outbox)
    assert (await press(outbox, queue, data="nope"))[0] == 1
    assert (await press(tmp_path / "missing.jsonl", queue, label="Approve"))[0] == 1
    assert queue.published == []


async def test_press_edit_without_reply_still_succeeds(tmp_path: Path) -> None:
    outbox = tmp_path / "o.jsonl"
    seed(outbox)
    code, text = await press(
        outbox, PressQueue(outbox, reply=False), label="Approve", wait_seconds=0.2, as_json=True
    )
    assert code == 0
    assert json.loads(text) == {"edit": "Approved - done.", "reply": None}


async def test_press_times_out_without_new_edit(tmp_path: Path) -> None:
    outbox = tmp_path / "o.jsonl"
    seed(outbox)  # holds a stale edit of message 10, which must not count
    code, text = await press(
        outbox,
        PressQueue(outbox, edit=False, reply=False),
        label="Approve",
        wait_seconds=0.1,
        as_json=True,
    )
    assert code == 1
    assert json.loads(text) == {"edit": None, "reply": None}


def test_main_press_parses_and_dispatches(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RABBITMQ_URL", "amqp://x@127.0.0.1:1/")
    seen: list[tuple[int, bool, bool, str | None, float]] = []

    async def fake_press(args: Any, settings: Any) -> int:
        seen.append((args.from_id, args.approve, args.reject, args.data, args.wait))
        return 0

    monkeypatch.setattr(cli, "_press", fake_press)
    assert cli.main(["press", "--from", "9", "--approve", "--wait", "3"]) == 0
    assert cli.main(["press", "--from", "9", "--data", "a:1"]) == 0
    assert seen == [(9, True, False, None, 3.0), (9, False, False, "a:1", 30.0)]
    with pytest.raises(SystemExit):
        cli.main(["press", "--from", "9"])
    with pytest.raises(SystemExit):
        cli.main(["press", "--from", "9", "--approve", "--reject"])


def test_main_press_non_fake_mode_exits_2(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RABBITMQ_URL", "amqp://x@127.0.0.1:1/")
    monkeypatch.setenv("TELEGRAM_MODE", "polling")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "tok")
    assert cli.main(["press", "--from", "1", "--approve"]) == 2
