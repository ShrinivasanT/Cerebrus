from typing import ClassVar

import pytest

from cb_channels import ChannelRegistry, UnknownChannelError
from cb_channels.fake import FakeChannel


def test_decorator_registration_and_get() -> None:
    reg = ChannelRegistry()

    @reg.register
    class Mine(FakeChannel):
        name: ClassVar[str] = "mine"

    assert reg.get("mine") is Mine
    assert reg.available() == ["mine"]


def test_load_enabled_only_enabled() -> None:
    reg = ChannelRegistry()

    class Other(FakeChannel):
        name: ClassVar[str] = "other"

    reg.register(FakeChannel)
    reg.register(Other)
    loaded = reg.load_enabled(["fake"], {"fake": {"x": 1}})
    assert list(loaded) == ["fake"]
    assert loaded["fake"].config == {"x": 1}


def test_unknown_name_errors() -> None:
    reg = ChannelRegistry()
    with pytest.raises(UnknownChannelError, match="nope"):
        reg.load_enabled(["nope"], {})


async def test_fake_channel() -> None:
    ch = FakeChannel()
    msg = ch.parse_incoming({"user": 7, "conversation": "c", "id": 1, "text": "hi"})
    assert msg.channel == "fake"
    assert ch.external_user_id(msg) == "7"
    await ch.send_reply("c", "yo", "1")
    assert ch.sent == [("c", "yo", "1")]
