"""Hot reload: dashboard settings rebuild the answerer, planner and tool gateway atomically."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import asyncio
import uuid
from collections.abc import Sequence
from typing import Any

import pytest
from _fakes_graph import FakeBrain, make_chunk

from agent.answer import FakeAnswerer, GatewayAnswerer
from agent.handler import HandlerConfig, LiveParts, MessageHandler
from agent.planner import FakePlanner, GatewayPlanner
from agent.ports import Draft, HistoryTurn, RetrievedChunk
from agent.reload import build_parts, make_subscriber
from agent.settings import AgentSettings
from agent.testing import FakeSessionFactory, FakeStores, Recorder, make_msg
from agent.tools.fake import FakeToolGateway
from agent.tools.routing import OrgRoutingGateway
from cb_common.config_client import ConfigApplyError
from cb_common.remote_config import StaticRemoteConfig

BASE: dict[str, Any] = {
    "database_url": "postgresql+asyncpg://u:p@db/x",
    "rabbitmq_url": "amqp://x",
    "brain_api_token": "s3cr3t-value",
}


def cfg(**extra: Any) -> AgentSettings:
    return AgentSettings(**{**BASE, **extra})


def snap(db: dict[str, Any], env: dict[str, str] | None = None) -> Any:
    return StaticRemoteConfig("agent", db, env or {}, revision=1).snapshot


# --- build_parts ---------------------------------------------------------------------------


def test_defaults_are_fake_with_all_toolkits() -> None:
    parts, error = build_parts(cfg(), snap({}), None)
    assert error is None
    assert isinstance(parts.answerer, FakeAnswerer)
    assert isinstance(parts.planner, FakePlanner)
    assert isinstance(parts.gateway, OrgRoutingGateway)
    assert isinstance(parts.gateway.inner, FakeToolGateway)
    assert parts.toolkits == ("gmail", "googlecalendar", "github")
    assert parts.approval_ttl_minutes == 10


def test_gateway_backend_builds_llm_objects() -> None:
    parts, error = build_parts(
        cfg(litellm_agent_key="k"), snap({"agent.llm_backend": "gateway"}), None
    )
    assert error is None
    assert isinstance(parts.answerer, GatewayAnswerer)
    assert isinstance(parts.planner, GatewayPlanner)


def test_gateway_backend_without_key_is_an_apply_error() -> None:
    with pytest.raises(ConfigApplyError) as exc:
        build_parts(cfg(), snap({"agent.llm_backend": "gateway"}), None)
    assert exc.value.error_code == "llm_key_missing"


def test_live_without_key_turns_tools_off() -> None:
    parts, error = build_parts(cfg(), snap({"composio.mode": "live"}), None)
    assert error == "composio_key_missing"
    assert parts.gateway is None and parts.planner is None and parts.toolkits == ()
    assert isinstance(parts.answerer, FakeAnswerer)


def test_live_with_key_from_the_dashboard_builds_the_live_gateway(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, Any] = {}

    def fake_build(mode: str, **kw: Any) -> Any:
        seen.update(mode=mode, **kw)
        return FakeToolGateway(kw["toolkits"])

    monkeypatch.setattr("agent.reload.build_tool_gateway", fake_build)
    parts, error = build_parts(
        cfg(),
        snap(
            {
                "composio.mode": "live",
                "composio.api_key": "ak_dashboard",
                "composio.toolkits": ["github"],
                "composio.callback_url": "https://x.test/cb",
                "tools.approval_ttl_minutes": 5,
            }
        ),
        None,
    )
    assert error is None
    assert (seen["mode"], seen["api_key"], seen["toolkits"]) == (
        "live",
        "ak_dashboard",
        ("github",),
    )
    assert seen["callback_url"] == "https://x.test/cb"
    assert parts.toolkits == ("github",)
    assert parts.approval_ttl_minutes == 5


def test_empty_toolkit_list_means_tools_off() -> None:
    parts, error = build_parts(cfg(), snap({"composio.toolkits": []}), None)
    assert error is None
    assert parts.gateway is None and parts.toolkits == ()


def test_env_with_empty_toolkits_keeps_tools_off() -> None:
    parts, _ = build_parts(cfg(composio_toolkits=""), snap({}), None)
    assert parts.gateway is None


# --- hot swap ------------------------------------------------------------------------------


def _handler(stores: FakeStores, answerer: Any) -> MessageHandler:
    return MessageHandler(
        session_factory=FakeSessionFactory(),
        brain=FakeBrain([make_chunk("Refunds take 14 days.")]),
        answerer=answerer,
        config=HandlerConfig(),
        stores_factory=stores.factory,
    )


class Tagged:
    """An answerer that cites chunk 1 and records its tag; optionally waits for a gate."""

    def __init__(self, tag: str, gate: asyncio.Event | None = None) -> None:
        self.tag = tag
        self.gate = gate
        self.started = asyncio.Event()

    async def answer(
        self,
        question: str,
        history: Sequence[HistoryTurn],
        chunks: Sequence[RetrievedChunk],
        user_id: uuid.UUID | None = None,
    ) -> Draft:
        self.started.set()
        if self.gate is not None:
            await self.gate.wait()
        return Draft(text=f"{self.tag} [1]")


async def test_in_flight_message_finishes_on_the_old_answerer() -> None:
    gate = asyncio.Event()
    old, new = Tagged("old", gate), Tagged("new")
    stores, rec = FakeStores(), Recorder()
    handler = _handler(stores, old)

    first = asyncio.create_task(handler.handle(make_msg("q1"), rec.publish))
    await old.started.wait()
    handler.apply(LiveParts(answerer=new))
    gate.set()
    await first
    await handler.handle(make_msg("q2"), rec.publish)

    assert rec.replies[0].text.startswith("old")
    assert rec.replies[1].text.startswith("new")


async def test_subscriber_swaps_and_reports_through_remote_config() -> None:
    stores = FakeStores()
    handler = _handler(stores, Tagged("old"))
    rc = StaticRemoteConfig("agent")
    rc.subscribe(make_subscriber(handler, cfg(), None))
    assert handler.parts.gateway is None

    await rc.push({"composio.toolkits": ["github"]})

    assert isinstance(handler.parts.gateway, OrgRoutingGateway)
    assert isinstance(handler.parts.gateway.inner, FakeToolGateway)
    assert handler.parts.toolkits == ("github",)
    assert rc.reports[-1] == (0, True, None)


async def test_subscriber_error_still_swaps_to_tools_off_and_raises_code() -> None:
    handler = _handler(FakeStores(), Tagged("old"))
    on_change = make_subscriber(handler, cfg(), None)
    with pytest.raises(ConfigApplyError) as exc:
        await on_change(snap({"composio.mode": "live"}))
    assert exc.value.error_code == "composio_key_missing"
    assert handler.parts.gateway is None
    assert isinstance(handler.parts.answerer, FakeAnswerer)


async def test_llm_error_keeps_the_previous_objects() -> None:
    old = Tagged("old")
    handler = _handler(FakeStores(), old)
    on_change = make_subscriber(handler, cfg(), None)
    with pytest.raises(ConfigApplyError):
        await on_change(snap({"agent.llm_backend": "gateway"}))
    assert handler.parts.answerer is old


async def test_secrets_are_not_logged(capsys: pytest.CaptureFixture[str]) -> None:
    handler = _handler(FakeStores(), Tagged("old"))
    on_change = make_subscriber(handler, cfg(), None)
    await on_change(snap({"composio.api_key": "ak_super_secret_value"}))
    captured = capsys.readouterr()
    assert "ak_super_secret_value" not in captured.out + captured.err
