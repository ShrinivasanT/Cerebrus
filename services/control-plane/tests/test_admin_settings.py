"""Admin settings API against a real Postgres: storage, masking, revision, audit, secrets guard."""

import secrets as pysecrets
from collections.abc import AsyncIterator

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

from cb_common.models import AuditLog, Secret, Setting
from control_plane.config_service import get_revision

pytestmark = pytest.mark.integration
KEYS = ("llm.default_chat_model", "llm.openai_api_key", "drive.oauth_token_json")


@pytest.fixture(autouse=True)
async def clean(client: httpx.AsyncClient, admin_headers: dict[str, str]) -> AsyncIterator[None]:
    yield
    for key in KEYS:
        await client.delete(f"/admin/settings/{key}", headers=admin_headers)


async def _revision(app: FastAPI) -> int:
    async with app.state.session_factory() as session:
        return await get_revision(session)


async def test_plain_setting_round_trip_bumps_revision(
    app: FastAPI, client: httpx.AsyncClient, admin_headers: dict[str, str]
) -> None:
    before = await _revision(app)
    resp = await client.put(
        "/admin/settings/llm.default_chat_model",
        json={"value": "openai/gpt-4o-mini"},
        headers=admin_headers,
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["source"] == "db" and body["value"] == "openai/gpt-4o-mini"
    assert await _revision(app) == before + 1
    listing = (await client.get("/admin/settings?group=llm", headers=admin_headers)).json()
    assert listing["revision"] == before + 1
    assert {i["group"] for i in listing["items"]} == {"llm"}
    item = next(i for i in listing["items"] if i["key"] == "llm.default_chat_model")
    assert item["value"] == "openai/gpt-4o-mini"
    assert (
        await client.delete("/admin/settings/llm.default_chat_model", headers=admin_headers)
    ).status_code == 204
    assert await _revision(app) == before + 2
    again = await client.delete("/admin/settings/llm.default_chat_model", headers=admin_headers)
    assert again.status_code == 404
    assert await _revision(app) == before + 2


async def test_secret_goes_to_the_vault_and_is_masked(
    app: FastAPI, client: httpx.AsyncClient, admin_headers: dict[str, str]
) -> None:
    value = "sk-test-" + pysecrets.token_urlsafe(24)
    before = await _revision(app)
    resp = await client.put(
        "/admin/settings/llm.openai_api_key", json={"value": value}, headers=admin_headers
    )
    assert resp.status_code == 200
    assert value not in resp.text
    assert resp.json()["value"] is None and resp.json()["hint"] == f"…{value[-4:]}"
    listing = await client.get("/admin/settings", headers=admin_headers)
    assert value not in listing.text
    async with app.state.session_factory() as session:
        assert await session.get(Setting, "llm.openai_api_key") is None
        row = await session.scalar(select(Secret).where(Secret.name == "config.llm.openai_api_key"))
        assert row is not None and value.encode() not in row.ciphertext
    assert await _revision(app) == before + 1
    secrets_list = await client.get("/admin/secrets", headers=admin_headers)
    assert value not in secrets_list.text
    assert (
        await client.delete("/admin/settings/llm.openai_api_key", headers=admin_headers)
    ).status_code == 204


async def test_json_secret_accepts_text_or_object(
    client: httpx.AsyncClient, admin_headers: dict[str, str]
) -> None:
    resp = await client.put(
        "/admin/settings/drive.oauth_token_json",
        json={"value": '{"refresh_token": "r-abcdefghijkl"}'},
        headers=admin_headers,
    )
    assert resp.status_code == 200 and resp.json()["hint"] == "set"
    assert "abcdefghijkl" not in resp.text


async def test_unknown_key_and_invalid_values(
    client: httpx.AsyncClient, admin_headers: dict[str, str]
) -> None:
    unknown = await client.put(
        "/admin/settings/nope.key", json={"value": "x"}, headers=admin_headers
    )
    assert unknown.status_code == 404
    assert (
        await client.delete("/admin/settings/nope.key", headers=admin_headers)
    ).status_code == 404
    bad = await client.put(
        "/admin/settings/llm.default_chat_model",
        json={"value": "not a model"},
        headers=admin_headers,
    )
    assert bad.status_code == 422 and "not a model" not in bad.text
    null = await client.put(
        "/admin/settings/llm.default_chat_model", json={"value": None}, headers=admin_headers
    )
    assert null.status_code == 422
    assert (await client.get("/admin/settings?group=zzz", headers=admin_headers)).status_code == 422


async def test_audit_rows_never_hold_the_value(
    app: FastAPI, client: httpx.AsyncClient, admin_headers: dict[str, str]
) -> None:
    value = "sk-audit-" + pysecrets.token_urlsafe(16)
    await client.put(
        "/admin/settings/llm.openai_api_key", json={"value": value}, headers=admin_headers
    )
    await client.delete("/admin/settings/llm.openai_api_key", headers=admin_headers)
    async with app.state.session_factory() as session:
        rows = (
            await session.scalars(
                select(AuditLog)
                .where(AuditLog.target_id == "llm.openai_api_key")
                .order_by(AuditLog.created_at.desc())
                .limit(2)
            )
        ).all()
    assert {r.action for r in rows} == {"setting.update", "setting.delete"}
    assert all(value not in str(r.meta) for r in rows)
    assert all(r.meta.get("stored_in") == "vault" for r in rows)


async def test_admin_secrets_api_refuses_config_names(
    client: httpx.AsyncClient, admin_headers: dict[str, str]
) -> None:
    put = await client.put(
        "/admin/secrets/config.llm.openai_api_key", json={"value": "x"}, headers=admin_headers
    )
    assert put.status_code == 409 and put.json()["detail"] == "managed by /admin/settings"
    delete = await client.delete("/admin/secrets/config.llm.openai_api_key", headers=admin_headers)
    assert delete.status_code == 409
