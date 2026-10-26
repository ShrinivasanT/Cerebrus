"""422 responses must not echo submitted values (passwords, secret values)."""

import secrets

import pytest
from httpx import AsyncClient

pytestmark = pytest.mark.integration


async def test_422_does_not_echo_short_password(
    client: AsyncClient, admin_headers: dict[str, str]
) -> None:
    short = "pw" + secrets.token_hex(3)  # < 12 chars, so validation fails
    resp = await client.post(
        "/admin/users",
        json={"email": f"v-{secrets.token_hex(4)}@example.com", "name": "V", "password": short},
        headers=admin_headers,
    )
    assert resp.status_code == 422
    assert short not in resp.text
    assert resp.json()["detail"][0]["loc"][-1] == "password"


async def test_422_does_not_echo_login_body(client: AsyncClient) -> None:
    marker = "leak-" + secrets.token_hex(6)
    resp = await client.post("/auth/login", json={"email": marker})  # password missing
    assert resp.status_code == 422
    assert marker not in resp.text
