"""build_tool_gateway picks the gateway by mode."""

from __future__ import annotations

from pathlib import Path

import pytest

from agent.tools.catalog import ALL_TOOLKITS
from agent.tools.factory import build_tool_gateway
from agent.tools.fake import FakeToolGateway
from agent.tools.live import LiveToolGateway
from agent.tools.routing import OrgRoutingGateway


def test_fake_mode(tmp_path: Path) -> None:
    gw = build_tool_gateway(
        "fake",
        api_key=None,
        toolkits=ALL_TOOLKITS,
        session_factory=None,
        fake_log=tmp_path / "f.jsonl",
        callback_url=None,
    )
    assert isinstance(gw, OrgRoutingGateway) and isinstance(gw.inner, FakeToolGateway)
    assert gw.org_toolkits == {"github"}


def test_live_mode_builds_live_gateway(monkeypatch: pytest.MonkeyPatch) -> None:
    class Stub:
        def __init__(self, **_: object) -> None:
            pass

    monkeypatch.setattr("composio.Composio", Stub)
    gw = build_tool_gateway(
        "live",
        api_key="k",
        toolkits=ALL_TOOLKITS,
        session_factory=lambda: None,  # type: ignore[arg-type, return-value]
        fake_log=None,
        callback_url="https://x.invalid/cb",
    )
    assert isinstance(gw, OrgRoutingGateway) and isinstance(gw.inner, LiveToolGateway)


def test_live_mode_requires_key_and_factory() -> None:
    with pytest.raises(ValueError):
        build_tool_gateway(
            "live",
            api_key=None,
            toolkits=ALL_TOOLKITS,
            session_factory=lambda: None,  # type: ignore[arg-type, return-value]
            fake_log=None,
            callback_url=None,
        )
    with pytest.raises(ValueError):
        build_tool_gateway(
            "live",
            api_key="k",
            toolkits=ALL_TOOLKITS,
            session_factory=None,
            fake_log=None,
            callback_url=None,
        )
