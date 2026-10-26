"""Internal config endpoints without a database: auth order, status codes, ETag/304."""

from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from pydantic import SecretStr

from control_plane.deps import get_session
from control_plane.main import create_app
from control_plane.routers.internal import _matches
from control_plane.settings import ControlPlaneSettings

AGENT_TOKEN = "agent-token-unit"
BRAIN_TOKEN = "brain-token-unit"


class FakeSession:
    """Just enough of AsyncSession for get_revision, payload_for and the status upsert."""

    def __init__(self, revision: int) -> None:
        self.revision = revision
        self.executed: list[Any] = []
        self.committed = False

    async def scalar(self, stmt: Any) -> int:
        return self.revision

    async def scalars(self, stmt: Any) -> list[Any]:
        return []

    async def execute(self, stmt: Any) -> None:
        self.executed.append(stmt)

    async def commit(self) -> None:
        self.committed = True


@pytest.fixture
def fake_session() -> FakeSession:
    return FakeSession(revision=7)


@pytest.fixture
def unit_app(unit_settings: ControlPlaneSettings, fake_session: FakeSession) -> FastAPI:
    cfg = unit_settings.model_copy(
        update={
            "config_token_agent": SecretStr(AGENT_TOKEN),
            "config_token_brain": SecretStr(BRAIN_TOKEN),
        }
    )
    app = create_app(cfg)
    app.dependency_overrides[get_session] = lambda: fake_session
    return app


@pytest.fixture
async def http(unit_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=unit_app), base_url="http://test"
    ) as c:
        yield c


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def test_unknown_service_is_404(http: httpx.AsyncClient) -> None:
    resp = await http.get("/internal/v1/config/nope", headers=_bearer(AGENT_TOKEN))
    assert resp.status_code == 404


async def test_service_without_a_token_is_503(http: httpx.AsyncClient) -> None:
    resp = await http.get("/internal/v1/config/llm-gateway", headers=_bearer(AGENT_TOKEN))
    assert resp.status_code == 503


@pytest.mark.parametrize(
    "headers",
    [{}, {"Authorization": "Bearer"}, _bearer("wrong"), {"Authorization": f"Basic {AGENT_TOKEN}"}],
)
async def test_bad_or_missing_token_is_401(
    http: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    resp = await http.get("/internal/v1/config/agent", headers=headers)
    assert resp.status_code == 401
    assert AGENT_TOKEN not in resp.text


async def test_a_token_is_scoped_to_its_service(http: httpx.AsyncClient) -> None:
    assert (
        await http.get("/internal/v1/config/brain", headers=_bearer(AGENT_TOKEN))
    ).status_code == 401
    assert (
        await http.get("/internal/v1/config/agent", headers=_bearer(BRAIN_TOKEN))
    ).status_code == 401
    assert (
        await http.get("/internal/v1/config/brain", headers=_bearer(BRAIN_TOKEN))
    ).status_code == 200


async def test_config_returns_payload_and_etag(http: httpx.AsyncClient) -> None:
    resp = await http.get("/internal/v1/config/agent", headers=_bearer(AGENT_TOKEN))
    assert resp.status_code == 200
    assert resp.headers["etag"] == '"7"'
    assert resp.headers["cache-control"] == "no-store"
    assert resp.json() == {"service": "agent", "revision": 7, "values": {}}


@pytest.mark.parametrize("tag", ['"7"', 'W/"7"', '"3", "7"'])
async def test_if_none_match_current_revision_is_304(http: httpx.AsyncClient, tag: str) -> None:
    headers = {**_bearer(AGENT_TOKEN), "If-None-Match": tag}
    resp = await http.get("/internal/v1/config/agent", headers=headers)
    assert resp.status_code == 304
    assert resp.headers["etag"] == '"7"'
    assert resp.content == b""


@pytest.mark.parametrize("tag", ['"6"', "7", "*", ""])
async def test_if_none_match_other_revision_is_200(http: httpx.AsyncClient, tag: str) -> None:
    headers = {**_bearer(AGENT_TOKEN), "If-None-Match": tag}
    assert (await http.get("/internal/v1/config/agent", headers=headers)).status_code == 200


def test_matches_helper() -> None:
    assert _matches('"12"', 12)
    assert not _matches('"12"', 13)
    assert not _matches(None, 0)


async def test_status_upserts_and_returns_204(
    http: httpx.AsyncClient, fake_session: FakeSession
) -> None:
    resp = await http.post(
        "/internal/v1/status/agent",
        headers=_bearer(AGENT_TOKEN),
        json={"revision": 7, "ok": False, "error_code": "composio_key_missing"},
    )
    assert resp.status_code == 204
    assert len(fake_session.executed) == 1
    assert fake_session.committed


async def test_status_authenticates_before_validating_the_body(
    http: httpx.AsyncClient, fake_session: FakeSession
) -> None:
    unauthorised = await http.post("/internal/v1/status/agent", json={})
    assert unauthorised.status_code == 401
    invalid = await http.post(
        "/internal/v1/status/agent",
        headers=_bearer(AGENT_TOKEN),
        json={"revision": 1, "ok": True, "error_code": "Not A Code"},
    )
    assert invalid.status_code == 422
    assert fake_session.executed == []
