"""Settings -> revision -> internal payload, token scoping, ETag, secret hygiene."""

from __future__ import annotations

import uuid

import httpx
import pytest
from fastapi.routing import iter_route_contexts

from .support import INTERNAL, bearer, fetch_config, put_setting, revision

pytestmark = pytest.mark.integration

KEY = "tools.approval_ttl_minutes"  # agent, int, not secret
LLM_KEY = "llm.openai_api_key"  # llm-gateway, secret


async def test_setting_bumps_revision_and_reaches_the_agent(
    client: httpx.AsyncClient, admin_headers: dict[str, str], tokens: dict[str, str]
) -> None:
    before = await revision(client, admin_headers)
    await put_setting(client, admin_headers, KEY, 17)
    after = await revision(client, admin_headers)
    assert after > before

    resp = await fetch_config(client, "agent", tokens["agent"])
    assert resp.status_code == 200
    body = resp.json()
    assert body["service"] == "agent" and body["revision"] == after
    assert body["values"][KEY] == 17
    assert resp.headers["etag"] == f'"{after}"'

    # Another write bumps again and the payload follows.
    await put_setting(client, admin_headers, KEY, 18)
    again = await fetch_config(client, "agent", tokens["agent"])
    assert again.json()["revision"] > after and again.json()["values"][KEY] == 18


async def test_agent_token_cannot_read_other_services(
    client: httpx.AsyncClient, admin_headers: dict[str, str], tokens: dict[str, str]
) -> None:
    secret = f"sk-e2e-{uuid.uuid4().hex}"
    await put_setting(client, admin_headers, LLM_KEY, secret)

    # The llm-gateway token gets its key, decrypted.
    own = await fetch_config(client, "llm-gateway", tokens["llm-gateway"])
    assert own.status_code == 200 and own.json()["values"][LLM_KEY] == secret

    # The agent's payload never carries it, and its token does not open the gateway's payload.
    agent = await fetch_config(client, "agent", tokens["agent"])
    assert agent.status_code == 200 and LLM_KEY not in agent.json()["values"]
    assert secret not in agent.text
    cross = await fetch_config(client, "llm-gateway", tokens["agent"])
    assert cross.status_code == 401
    assert secret not in cross.text


@pytest.mark.parametrize("token", ["", "wrong-token", "e2e-agent-"])
async def test_bad_or_missing_token_is_401(
    client: httpx.AsyncClient, tokens: dict[str, str], token: str
) -> None:
    resp = await client.get(f"{INTERNAL}/config/agent", headers=bearer(token) if token else {})
    assert resp.status_code == 401
    status = await client.post(
        f"{INTERNAL}/status/agent",
        json={"revision": 0, "ok": True},
        headers=bearer(token) if token else {},
    )
    assert status.status_code == 401


async def test_etag_gives_304_until_the_revision_changes(
    client: httpx.AsyncClient, admin_headers: dict[str, str], tokens: dict[str, str]
) -> None:
    await put_setting(client, admin_headers, KEY, 12)
    first = await fetch_config(client, "agent", tokens["agent"])
    etag = first.headers["etag"]

    same = await fetch_config(client, "agent", tokens["agent"], **{"If-None-Match": etag})
    assert same.status_code == 304 and not same.content

    await put_setting(client, admin_headers, KEY, 13)
    changed = await fetch_config(client, "agent", tokens["agent"], **{"If-None-Match": etag})
    assert changed.status_code == 200 and changed.headers["etag"] != etag


async def test_secret_plaintext_is_never_in_an_admin_get(
    app, client: httpx.AsyncClient, admin_headers: dict[str, str]
) -> None:
    secret = f"sk-e2e-{uuid.uuid4().hex}"
    await put_setting(client, admin_headers, LLM_KEY, secret)

    # The settings view reports "set" and a hint, never the value.
    view = await client.get("/admin/settings", headers=admin_headers)
    item = next(i for i in view.json()["items"] if i["key"] == LLM_KEY)
    assert item["secret"] is True and item["is_set"] is True and item["value"] is None

    # Every parameterless GET under /admin: scan the whole response for the plaintext.
    paths = sorted(
        {
            r.path
            for r in iter_route_contexts(app.routes)
            if (r.path or "").startswith("/admin")
            and "GET" in (r.methods or set())
            and "{" not in r.path
        }
    )
    assert "/admin/settings" in paths and "/admin/secrets" in paths
    for path in paths:
        resp = await client.get(path, headers=admin_headers)
        assert secret not in resp.text, path

    # The write response and the audit trail do not leak it either.
    again = await client.put(
        f"/admin/settings/{LLM_KEY}", json={"value": secret}, headers=admin_headers
    )
    assert secret not in again.text
