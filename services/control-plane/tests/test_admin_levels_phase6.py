"""Level create/delete rules against a real Postgres."""

import secrets as pysecrets

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

from cb_common.models import AuditLog

pytestmark = pytest.mark.integration


async def test_create_and_delete_custom_level(
    app: FastAPI, client: httpx.AsyncClient, admin_headers: dict[str, str]
) -> None:
    name = "lvl_" + pysecrets.token_hex(3)
    rank = 1000 + pysecrets.randbelow(100000)
    created = await client.post(
        "/admin/levels", json={"name": name, "rank": rank}, headers=admin_headers
    )
    assert created.status_code == 201 and created.json() == {"name": name, "rank": rank}
    dup_name = await client.post(
        "/admin/levels", json={"name": name, "rank": rank + 1}, headers=admin_headers
    )
    assert dup_name.status_code == 409
    dup_rank = await client.post(
        "/admin/levels", json={"name": name + "x", "rank": rank}, headers=admin_headers
    )
    assert dup_rank.status_code == 409
    assert (await client.delete(f"/admin/levels/{name}", headers=admin_headers)).status_code == 204
    assert (await client.delete(f"/admin/levels/{name}", headers=admin_headers)).status_code == 404
    async with app.state.session_factory() as session:
        actions = set(
            (await session.scalars(select(AuditLog.action).where(AuditLog.target_id == name))).all()
        )
    assert actions == {"level.create", "level.delete"}


@pytest.mark.parametrize("name", ["public", "internal", "confidential", "restricted"])
async def test_built_in_levels_cannot_be_deleted(
    client: httpx.AsyncClient, admin_headers: dict[str, str], name: str
) -> None:
    resp = await client.delete(f"/admin/levels/{name}", headers=admin_headers)
    assert resp.status_code == 409 and resp.json()["detail"] == "built-in"


@pytest.mark.parametrize(
    "body", [{"name": "Bad", "rank": 1}, {"name": "1x", "rank": 1}, {"name": "ok", "rank": -1}]
)
async def test_invalid_level_is_422(
    client: httpx.AsyncClient, admin_headers: dict[str, str], body: dict[str, object]
) -> None:
    assert (await client.post("/admin/levels", json=body, headers=admin_headers)).status_code == 422


async def test_level_in_use_by_a_policy_or_a_source_is_409(
    client: httpx.AsyncClient, admin_headers: dict[str, str], brain_session_factory: object
) -> None:
    tag = pysecrets.token_hex(3)
    name = f"use_{tag}"
    rank = 200000 + pysecrets.randbelow(100000)
    await client.post("/admin/levels", json={"name": name, "rank": rank}, headers=admin_headers)
    role = (
        await client.post("/admin/roles", json={"name": f"lv-{tag}"}, headers=admin_headers)
    ).json()
    policy = (
        await client.post(
            "/admin/policies",
            json={"source_type": f"lv-{tag}", "role_id": role["id"], "max_level": name},
            headers=admin_headers,
        )
    ).json()
    try:
        resp = await client.delete(f"/admin/levels/{name}", headers=admin_headers)
        assert resp.status_code == 409 and resp.json()["detail"] == "in use"
    finally:
        await client.delete(f"/admin/policies/{policy['id']}", headers=admin_headers)
        await client.delete(f"/admin/roles/{role['id']}", headers=admin_headers)
    assert (await client.delete(f"/admin/levels/{name}", headers=admin_headers)).status_code == 204
