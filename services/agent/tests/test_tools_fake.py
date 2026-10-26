"""FakeToolGateway: deterministic data, instant connect, logged writes."""

from __future__ import annotations

import json
import uuid
from pathlib import Path

import pytest

from agent.ports import ToolCall, ToolError, ToolNotConnectedError
from agent.tools.catalog import ALL_TOOLKITS, CATALOG, GITHUB, GMAIL, is_write
from agent.tools.fake import FakeToolGateway

USER = uuid.uuid4()
OTHER = uuid.uuid4()


async def test_tools_cover_enabled_toolkits_in_catalog_order() -> None:
    gw = FakeToolGateway([GMAIL, GITHUB])
    specs = await gw.tools(USER, ALL_TOOLKITS)
    expected = [e.slug for e in CATALOG if e.toolkit in (GMAIL, GITHUB)]
    assert [s.slug for s in specs] == expected
    for spec in specs:
        assert spec.write == is_write(spec.slug)
        assert spec.description
        assert spec.parameters["type"] == "object"


async def test_tools_limited_to_requested_toolkits() -> None:
    gw = FakeToolGateway(ALL_TOOLKITS)
    specs = await gw.tools(USER, [GITHUB])
    assert {s.toolkit for s in specs} == {GITHUB}


async def test_connect_is_instant_and_per_user() -> None:
    gw = FakeToolGateway(ALL_TOOLKITS)
    assert [c.connected for c in await gw.connections(USER, [GMAIL, GITHUB])] == [False, False]
    assert await gw.connect(USER, GITHUB) is None
    conns = await gw.connections(USER, [GMAIL, GITHUB])
    assert [(c.toolkit, c.connected) for c in conns] == [(GMAIL, False), (GITHUB, True)]
    assert (await gw.connections(OTHER, [GITHUB]))[0].connected is False
    assert await gw.disconnect(USER, GITHUB) is True
    assert await gw.disconnect(USER, GITHUB) is False


async def test_connect_disabled_toolkit_raises() -> None:
    gw = FakeToolGateway([GMAIL])
    with pytest.raises(ToolError):
        await gw.connect(USER, GITHUB)


async def test_execute_requires_connection() -> None:
    gw = FakeToolGateway(ALL_TOOLKITS)
    with pytest.raises(ToolNotConnectedError) as exc:
        await gw.execute(USER, ToolCall(slug="GITHUB_LIST_PULL_REQUESTS"))
    assert exc.value.toolkit == GITHUB


async def test_unknown_slug_and_disabled_toolkit_raise_tool_error() -> None:
    gw = FakeToolGateway([GMAIL])
    gw.connect_now(USER, GMAIL)
    gw.connect_now(USER, GITHUB)
    for slug in ("NOPE", "GITHUB_LIST_PULL_REQUESTS"):
        with pytest.raises(ToolError) as exc:
            await gw.execute(USER, ToolCall(slug=slug))
        assert not isinstance(exc.value, ToolNotConnectedError)


async def test_reads_return_fixed_fake_data() -> None:
    gw = FakeToolGateway(ALL_TOOLKITS)
    for tk in ALL_TOOLKITS:
        gw.connect_now(USER, tk)
    mail = await gw.execute(USER, ToolCall(slug="GMAIL_FETCH_EMAILS"))
    assert mail.ok and len(mail.data["messages"]) == 3
    events = await gw.execute(USER, ToolCall(slug="GOOGLECALENDAR_EVENTS_LIST"))
    assert len(events.data["items"]) == 2
    issues = await gw.execute(USER, ToolCall(slug="GITHUB_LIST_REPOSITORY_ISSUES"))
    assert len(issues.data["issues"]) == 2
    prs = await gw.execute(USER, ToolCall(slug="GITHUB_LIST_PULL_REQUESTS"))
    assert len(prs.data["pull_requests"]) == 1
    assert gw.executed == []


async def test_write_is_logged_without_arguments(tmp_path: Path) -> None:
    log = tmp_path / "sub" / "fake.jsonl"
    gw = FakeToolGateway(ALL_TOOLKITS, log_path=log)
    gw.connect_now(USER, GITHUB)
    secret = "SENTINEL-ARGUMENT"
    result = await gw.execute(
        USER, ToolCall(slug="GITHUB_CREATE_AN_ISSUE", arguments={"title": secret})
    )
    assert result.ok and result.data["id"] and result.data["url"].startswith("https://")
    assert [(e["user_id"], e["slug"]) for e in gw.executed] == [
        (str(USER), "GITHUB_CREATE_AN_ISSUE")
    ]
    lines = log.read_text().splitlines()
    assert len(lines) == 1
    record = json.loads(lines[0])
    assert set(record) == {"ts", "user_id", "slug"}
    assert secret not in log.read_text()


async def test_fail_next_execute_raises_once() -> None:
    gw = FakeToolGateway(ALL_TOOLKITS)
    gw.connect_now(USER, GITHUB)
    gw.fail_next_execute = RuntimeError("boom")
    with pytest.raises(RuntimeError):
        await gw.execute(USER, ToolCall(slug="GITHUB_CREATE_AN_ISSUE"))
    assert gw.executed == []
    assert (await gw.execute(USER, ToolCall(slug="GITHUB_CREATE_AN_ISSUE"))).ok
    assert len(gw.executed) == 1
