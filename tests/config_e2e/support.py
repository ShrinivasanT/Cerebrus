"""Helpers shared by the config end-to-end tests."""

from __future__ import annotations

import httpx

INTERNAL = "/internal/v1"


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def put_setting(
    client: httpx.AsyncClient, headers: dict[str, str], key: str, value: object
) -> httpx.Response:
    resp = await client.put(f"/admin/settings/{key}", json={"value": value}, headers=headers)
    assert resp.status_code == 200, resp.status_code
    return resp


async def revision(client: httpx.AsyncClient, headers: dict[str, str]) -> int:
    resp = await client.get("/admin/settings", headers=headers)
    assert resp.status_code == 200
    return int(resp.json()["revision"])


async def fetch_config(
    client: httpx.AsyncClient, service: str, token: str, **headers: str
) -> httpx.Response:
    return await client.get(f"{INTERNAL}/config/{service}", headers={**bearer(token), **headers})
