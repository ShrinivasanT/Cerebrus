"""LiveToolGateway against a stub Composio SDK (never the network)."""

from __future__ import annotations

import logging
import uuid
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from composio_client import (
    APIConnectionError,
    APIStatusError,
    InternalServerError,
    NotFoundError,
    RateLimitError,
)

from agent.ports import (
    ToolCall,
    ToolError,
    ToolNotConnectedError,
    ToolUnavailableError,
)
from agent.tools.catalog import ALL_TOOLKITS, GITHUB, GMAIL, slugs_for
from agent.tools.live import LiveToolGateway, config_hash

USER = uuid.uuid4()
SECRET_KEY = "ak_SECRET_KEY_VALUE"
SECRET_ARG = "SECRET-ARGUMENT-TEXT"
SECRET_DATA = "SECRET-RESULT-TEXT"
SECRET_ERR = "SECRET-SDK-ERROR-TEXT"


def status_error(cls: type[APIStatusError], code: int, body: object = None) -> APIStatusError:
    request = httpx.Request("POST", "https://composio.invalid/x")
    return cls(f"{code} {SECRET_ERR}", response=httpx.Response(code, request=request), body=body)


def openai_tool(slug: str) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": slug,
            "description": f"{slug} description",
            "parameters": {"type": "object", "properties": {"x": {"type": "string"}}},
        },
    }


class StubSession:
    def __init__(self, session_id: str, connected: set[str]) -> None:
        self.session_id = session_id
        self.connected = connected
        self.executed: list[tuple[str, dict[str, Any]]] = []
        self.authorized: list[tuple[str, str | None]] = []
        self.execute_result: Any = SimpleNamespace(data={"v": SECRET_DATA}, error=None, log_id="l")
        self.execute_raises: Exception | None = None
        self.redirect_url = "https://connect.composio.invalid/abc"
        self.extra_tools = [openai_tool("COMPOSIO_SEARCH_TOOLS")]

    def tools(self) -> list[dict[str, Any]]:
        return [*self.extra_tools, *(openai_tool(s) for s in reversed(slugs_for(ALL_TOOLKITS)))]

    def toolkits(self, *, toolkits: list[str]) -> Any:
        items = [
            SimpleNamespace(
                slug=tk,
                is_no_auth=False,
                connection=SimpleNamespace(is_active=True) if tk in self.connected else None,
            )
            for tk in toolkits
        ]
        return SimpleNamespace(items=items)

    def execute(self, slug: str, *, arguments: dict[str, Any]) -> Any:
        self.executed.append((slug, arguments))
        if self.execute_raises is not None:
            raise self.execute_raises
        return self.execute_result

    def authorize(self, toolkit: str, *, callback_url: str | None = None) -> Any:
        self.authorized.append((toolkit, callback_url))
        return SimpleNamespace(redirect_url=self.redirect_url, id="ca_1")


class StubAccounts:
    def __init__(self) -> None:
        self.items = [SimpleNamespace(id="ca_1"), SimpleNamespace(id="ca_2")]
        self.listed: list[dict[str, Any]] = []
        self.deleted: list[tuple[str, dict[str, Any]]] = []

    def list(self, **kwargs: Any) -> Any:
        self.listed.append(kwargs)
        return SimpleNamespace(items=self.items)

    def delete(self, nanoid: str, **kwargs: Any) -> Any:
        self.deleted.append((nanoid, kwargs))
        return SimpleNamespace(success=True)


class StubComposio:
    def __init__(self) -> None:
        self.created: list[dict[str, Any]] = []
        self.used: list[str] = []
        self.sessions_by_id: dict[str, StubSession] = {}
        self.connected: set[str] = set()
        self.use_raises: Exception | None = None
        self.create_raises: Exception | None = None
        self.connected_accounts = StubAccounts()
        self.sessions = SimpleNamespace(create=self._create, use=self._use)

    def _create(self, **kwargs: Any) -> StubSession:
        if self.create_raises is not None:
            raise self.create_raises
        self.created.append(kwargs)
        session = StubSession(f"sess_{len(self.created)}", self.connected)
        self.sessions_by_id[session.session_id] = session
        return session

    def _use(self, session_id: str) -> StubSession:
        self.used.append(session_id)
        if self.use_raises is not None:
            raise self.use_raises
        return self.sessions_by_id[session_id]

    @property
    def last(self) -> StubSession:
        return list(self.sessions_by_id.values())[-1]


class MemoryStore:
    def __init__(self) -> None:
        self.rows: dict[uuid.UUID, tuple[str, str]] = {}

    async def get(self, user_id: uuid.UUID) -> tuple[str, str] | None:
        return self.rows.get(user_id)

    async def put(self, user_id: uuid.UUID, session_id: str, config_hash: str) -> None:
        self.rows[user_id] = (session_id, config_hash)


def make(
    toolkits: tuple[str, ...] = ALL_TOOLKITS,
    *,
    callback_url: str | None = None,
    timeout: float = 5.0,
) -> tuple[LiveToolGateway, StubComposio, MemoryStore]:
    composio = StubComposio()
    gw = LiveToolGateway(
        SECRET_KEY,
        toolkits,
        lambda: None,  # type: ignore[arg-type, return-value]
        callback_url=callback_url,
        composio=composio,
        timeout=timeout,
    )
    store = MemoryStore()
    gw._store = store  # type: ignore[assignment]
    return gw, composio, store


# --- sessions ------------------------------------------------------------------------------


async def test_first_use_creates_session_with_direct_tools_and_stores_it() -> None:
    gw, composio, store = make()
    await gw.tools(USER, ALL_TOOLKITS)
    assert len(composio.created) == 1
    kwargs = composio.created[0]
    assert kwargs["user_id"] == str(USER)
    assert kwargs["toolkits"] == list(ALL_TOOLKITS)
    assert kwargs["tools"] == {tk: {"enable": slugs_for([tk])} for tk in ALL_TOOLKITS}
    assert kwargs["session_preset"] == "direct_tools"
    assert kwargs["sandbox"] == {"enable": False}
    assert store.rows[USER][0] == "sess_1"


async def test_second_call_reuses_session() -> None:
    gw, composio, _ = make()
    await gw.tools(USER, ALL_TOOLKITS)
    await gw.tools(USER, ALL_TOOLKITS)
    assert len(composio.created) == 1
    assert composio.used == ["sess_1"]


async def test_hash_change_recreates_session() -> None:
    gw, composio, store = make()
    await gw.tools(USER, ALL_TOOLKITS)
    store.rows[USER] = ("sess_old", "different-hash")
    await gw.tools(USER, ALL_TOOLKITS)
    assert len(composio.created) == 2
    assert composio.used == []
    assert store.rows[USER][0] == "sess_2"


async def test_unknown_session_is_recreated_once() -> None:
    gw, composio, store = make()
    store.rows[USER] = ("sess_gone", gw._hash)
    composio.use_raises = status_error(NotFoundError, 404)
    await gw.tools(USER, ALL_TOOLKITS)
    assert composio.used == ["sess_gone"]
    assert len(composio.created) == 1
    assert store.rows[USER][0] == "sess_1"


def test_config_hash_depends_on_toolkits_slugs_and_preset() -> None:
    base = config_hash(["a", "b"], ["X", "Y"], "p")
    assert base == config_hash(["b", "a"], ["Y", "X"], "p")
    assert base != config_hash(["a"], ["X", "Y"], "p")
    assert base != config_hash(["a", "b"], ["X"], "p")
    assert base != config_hash(["a", "b"], ["X", "Y"], "q")


# --- tools ---------------------------------------------------------------------------------


async def test_tools_keeps_catalog_slugs_only_in_catalog_order() -> None:
    gw, _, _ = make()
    specs = await gw.tools(USER, [GITHUB, GMAIL])
    assert [s.slug for s in specs] == slugs_for([GMAIL, GITHUB])
    assert all(s.description.endswith("description") for s in specs)
    assert specs[0].parameters["type"] == "object"
    assert [s.write for s in specs if s.slug == "GMAIL_SEND_EMAIL"] == [True]


async def test_tools_for_disabled_toolkit_is_empty_without_sdk_call() -> None:
    gw, composio, _ = make((GMAIL,))
    assert await gw.tools(USER, [GITHUB]) == []
    assert composio.created == []


# --- execute -------------------------------------------------------------------------------


async def test_non_catalog_slug_refused_before_any_sdk_call() -> None:
    gw, composio, store = make()
    for slug in ("GMAIL_DELETE_EMAIL", "COMPOSIO_MULTI_EXECUTE_TOOL", ""):
        with pytest.raises(ToolError) as exc:
            await gw.execute(USER, ToolCall(slug=slug))
        assert not isinstance(exc.value, (ToolNotConnectedError, ToolUnavailableError))
    assert composio.created == [] and composio.used == [] and store.rows == {}


async def test_slug_of_disabled_toolkit_refused_before_any_sdk_call() -> None:
    gw, composio, _ = make((GMAIL,))
    with pytest.raises(ToolError):
        await gw.execute(USER, ToolCall(slug="GITHUB_LIST_PULL_REQUESTS"))
    assert composio.created == []


async def test_execute_once_with_arguments_and_maps_result() -> None:
    gw, composio, _ = make()
    composio.connected.add(GITHUB)
    result = await gw.execute(
        USER, ToolCall(slug="GITHUB_CREATE_AN_ISSUE", arguments={"title": SECRET_ARG})
    )
    assert result.ok and result.data == {"v": SECRET_DATA} and result.error is None
    assert composio.last.executed == [("GITHUB_CREATE_AN_ISSUE", {"title": SECRET_ARG})]


async def test_not_connected_is_detected_before_execute() -> None:
    gw, composio, _ = make()
    with pytest.raises(ToolNotConnectedError) as exc:
        await gw.execute(USER, ToolCall(slug="GMAIL_SEND_EMAIL", arguments={"a": 1}))
    assert exc.value.toolkit == GMAIL
    assert composio.last.executed == []


async def test_not_connected_http_error_during_execute_is_mapped() -> None:
    gw, composio, _ = make()
    composio.connected.add(GMAIL)
    await gw.tools(USER, [GMAIL])
    body = {
        "error": {"message": "m", "slug": "ConnectedAccount_NotFound", "code": 1, "status": 400}
    }
    composio.last.execute_raises = status_error(APIStatusError, 400, body)
    with pytest.raises(ToolNotConnectedError):
        await gw.execute(USER, ToolCall(slug="GMAIL_FETCH_EMAILS"))
    assert len(composio.last.executed) == 1


async def test_tool_reported_error_is_ok_false_without_sdk_text() -> None:
    gw, composio, _ = make()
    composio.connected.add(GITHUB)
    await gw.tools(USER, [GITHUB])
    composio.last.execute_result = SimpleNamespace(data={}, error=SECRET_ERR, log_id="l")
    result = await gw.execute(USER, ToolCall(slug="GITHUB_CREATE_AN_ISSUE"))
    assert result.ok is False and SECRET_ERR not in (result.error or "")


async def test_no_active_connection_error_text_maps_to_not_connected() -> None:
    gw, composio, _ = make()
    composio.connected.add(GITHUB)
    await gw.tools(USER, [GITHUB])
    composio.last.execute_result = SimpleNamespace(
        data={}, error="No active connection found for toolkit", log_id="l"
    )
    with pytest.raises(ToolNotConnectedError):
        await gw.execute(USER, ToolCall(slug="GITHUB_LIST_PULL_REQUESTS"))


@pytest.mark.parametrize(
    "error",
    [
        status_error(RateLimitError, 429),
        status_error(InternalServerError, 503),
        status_error(APIStatusError, 401),
        APIConnectionError(request=httpx.Request("POST", "https://composio.invalid/x")),
        httpx.ConnectError(SECRET_ERR),
        RuntimeError(SECRET_ERR),
    ],
)
async def test_unavailable_mapping_hides_sdk_message_and_never_retries(error: Exception) -> None:
    gw, composio, _ = make()
    composio.connected.add(GITHUB)
    await gw.tools(USER, [GITHUB])
    composio.last.execute_raises = error
    with pytest.raises(ToolUnavailableError) as exc:
        await gw.execute(USER, ToolCall(slug="GITHUB_CREATE_AN_ISSUE", arguments={"t": SECRET_ARG}))
    assert SECRET_ERR not in str(exc.value) and SECRET_ARG not in str(exc.value)
    assert exc.value.__cause__ is None and exc.value.__suppress_context__
    assert len(composio.last.executed) == 1


async def test_client_error_on_execute_is_ok_false() -> None:
    gw, composio, _ = make()
    composio.connected.add(GITHUB)
    await gw.tools(USER, [GITHUB])
    composio.last.execute_raises = status_error(APIStatusError, 422)
    result = await gw.execute(USER, ToolCall(slug="GITHUB_CREATE_AN_ISSUE"))
    assert result.ok is False and SECRET_ERR not in (result.error or "")
    assert len(composio.last.executed) == 1


async def test_sdk_timeout_is_unavailable() -> None:
    gw, composio, _ = make(timeout=0.05)
    composio.connected.add(GITHUB)
    await gw.tools(USER, [GITHUB])

    def slow(slug: str, *, arguments: dict[str, Any]) -> Any:
        import time

        time.sleep(0.5)

    composio.last.execute = slow  # type: ignore[method-assign]
    with pytest.raises(ToolUnavailableError):
        await gw.execute(USER, ToolCall(slug="GITHUB_CREATE_AN_ISSUE"))


async def test_session_create_failure_is_unavailable() -> None:
    gw, composio, store = make()
    composio.create_raises = status_error(InternalServerError, 500)
    with pytest.raises(ToolUnavailableError):
        await gw.tools(USER, ALL_TOOLKITS)
    assert store.rows == {}


# --- connect / connections / disconnect -------------------------------------------------------


async def test_connect_returns_https_url_with_callback() -> None:
    gw, composio, _ = make(callback_url="https://app.example.invalid/done")
    url = await gw.connect(USER, GITHUB)
    assert url == "https://connect.composio.invalid/abc"
    assert composio.last.authorized == [(GITHUB, "https://app.example.invalid/done")]


@pytest.mark.parametrize("bad", ["http://connect.composio.invalid/abc", "javascript:alert(1)", ""])
async def test_connect_rejects_non_https_url(bad: str) -> None:
    gw, composio, _ = make()
    await gw.connections(USER, [GITHUB])  # creates the session
    composio.last.redirect_url = bad
    with pytest.raises(ToolUnavailableError):
        await gw.connect(USER, GITHUB)


async def test_connect_when_already_connected_returns_none() -> None:
    gw, composio, _ = make()
    composio.connected.add(GITHUB)
    assert await gw.connect(USER, GITHUB) is None
    assert composio.last.authorized == []


async def test_connect_disabled_toolkit_raises_before_sdk() -> None:
    gw, composio, _ = make((GMAIL,))
    with pytest.raises(ToolError):
        await gw.connect(USER, GITHUB)
    assert composio.created == []


async def test_connections_reflect_session_toolkits() -> None:
    gw, composio, _ = make()
    composio.connected.add(GMAIL)
    conns = await gw.connections(USER, [GITHUB, GMAIL])
    assert [(c.toolkit, c.connected) for c in conns] == [(GITHUB, False), (GMAIL, True)]


async def test_disconnect_deletes_users_accounts_for_toolkit() -> None:
    gw, composio, _ = make()
    assert await gw.disconnect(USER, GITHUB) is True
    accounts = composio.connected_accounts
    assert accounts.listed[0]["user_ids"] == [str(USER)]
    assert accounts.listed[0]["toolkit_slugs"] == [GITHUB]
    assert [d[0] for d in accounts.deleted] == ["ca_1", "ca_2"]
    assert all(d[1] == {"revoke_on_delete": True} for d in accounts.deleted)


async def test_disconnect_without_accounts_returns_false() -> None:
    gw, composio, _ = make()
    composio.connected_accounts.items = []
    assert await gw.disconnect(USER, GITHUB) is False
    assert composio.connected_accounts.deleted == []


# --- logging ---------------------------------------------------------------------------------


async def test_logs_never_contain_keys_arguments_results_or_sdk_text(
    caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    caplog.set_level(logging.DEBUG)
    gw, composio, _ = make()
    composio.connected.add(GITHUB)
    await gw.tools(USER, ALL_TOOLKITS)
    args = {"title": SECRET_ARG}
    await gw.execute(USER, ToolCall(slug="GITHUB_CREATE_AN_ISSUE", arguments=args))
    composio.last.execute_raises = status_error(InternalServerError, 500)
    with pytest.raises(ToolUnavailableError):
        await gw.execute(USER, ToolCall(slug="GITHUB_CREATE_AN_ISSUE", arguments=args))
    composio.last.execute_raises = status_error(APIStatusError, 422)
    await gw.execute(USER, ToolCall(slug="GITHUB_CREATE_AN_ISSUE", arguments=args))
    composio.last.execute_raises = None
    composio.last.execute_result = SimpleNamespace(data={}, error=SECRET_ERR, log_id="l")
    await gw.execute(USER, ToolCall(slug="GITHUB_CREATE_AN_ISSUE", arguments=args))
    out = capsys.readouterr()
    text = caplog.text + out.out + out.err
    for secret in (SECRET_KEY, SECRET_ARG, SECRET_DATA, SECRET_ERR):
        assert secret not in text
    assert "tool_executed" in text or "tool_sdk_failed" in text


def test_default_composio_client_has_retries_off(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    class Recorder:
        def __init__(self, **kwargs: Any) -> None:
            seen.update(kwargs)

    monkeypatch.setattr("composio.Composio", Recorder)
    LiveToolGateway(SECRET_KEY, ALL_TOOLKITS, lambda: None)  # type: ignore[arg-type, return-value]
    assert seen["api_key"] == SECRET_KEY and seen["max_retries"] == 0


def test_unknown_toolkit_rejected() -> None:
    with pytest.raises(ValueError):
        LiveToolGateway("k", ["slack"], lambda: None, composio=object())  # type: ignore[arg-type, return-value]
