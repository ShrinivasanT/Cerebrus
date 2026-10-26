"""Secrets vault: round-trip, access control, and the 'no value ever leaves' guarantee."""

import base64
import secrets as pysecrets
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import delete, select

from cb_common.models import AuditLog, Secret, User
from control_plane.secrets_service import get_secret_value, put_secret
from control_plane.security import SecretsCipher
from control_plane.settings import ControlPlaneSettings

pytestmark = pytest.mark.integration

MakeUser = Callable[..., Awaitable[tuple[User, dict[str, str]]]]
PREFIX = "pytest-sec-"


@pytest.fixture
async def clean_secrets(app: FastAPI) -> AsyncIterator[None]:
    yield
    async with app.state.session_factory() as session:
        await session.execute(delete(Secret).where(Secret.name.like(f"{PREFIX}%")))
        await session.commit()


def _name() -> str:
    return PREFIX + pysecrets.token_hex(4)


async def test_put_list_delete_metadata_only(
    client: httpx.AsyncClient,
    admin_headers: dict[str, str],
    app: FastAPI,
    settings: ControlPlaneSettings,
    clean_secrets: None,
) -> None:
    name = _name()
    value = "v-" + pysecrets.token_urlsafe(24)
    resp = await client.put(f"/admin/secrets/{name}", json={"value": value}, headers=admin_headers)
    assert resp.status_code == 200
    body = resp.json()
    assert set(body) == {"name", "key_version", "created_by", "created_at", "updated_at"}
    assert body["name"] == name and body["key_version"] == 1

    # Round trip through a real cipher.
    cipher = SecretsCipher(settings.secrets_encryption_key.get_secret_value())
    async with app.state.session_factory() as session:
        assert await get_secret_value(session, cipher, name) == value
        assert await get_secret_value(session, cipher, "pytest-sec-missing") is None
        row = await session.scalar(select(Secret).where(Secret.name == name))
        assert row is not None and value.encode() not in row.ciphertext

    # Upsert keeps created_at / created_by, bumps updated_at.
    again = await client.put(f"/admin/secrets/{name}", json={"value": "new"}, headers=admin_headers)
    assert again.status_code == 200
    assert again.json()["created_at"] == body["created_at"]
    assert again.json()["updated_at"] > body["updated_at"]
    async with app.state.session_factory() as session:
        assert await get_secret_value(session, cipher, name) == "new"

    listed = await client.get("/admin/secrets", headers=admin_headers)
    assert name in [s["name"] for s in listed.json()]

    assert (await client.delete(f"/admin/secrets/{name}", headers=admin_headers)).status_code == 204
    assert (await client.delete(f"/admin/secrets/{name}", headers=admin_headers)).status_code == 404

    async with app.state.session_factory() as session:
        actions = (
            await session.scalars(
                select(AuditLog.action)
                .where(AuditLog.target_id == name)
                .order_by(AuditLog.created_at)
            )
        ).all()
    assert list(actions) == ["secret.create", "secret.update", "secret.delete"]


async def test_service_put_secret_upserts(
    app: FastAPI, settings: ControlPlaneSettings, clean_secrets: None
) -> None:
    cipher = SecretsCipher(settings.secrets_encryption_key.get_secret_value())
    name = _name()
    async with app.state.session_factory() as session:
        admin_id = await session.scalar(select(User.id).limit(1))
        assert admin_id is not None
        _, created = await put_secret(session, cipher, name, "a", admin_id)
        _, created2 = await put_secret(session, cipher, name, "b", admin_id)
        await session.commit()
    assert (created, created2) == (True, False)


@pytest.mark.parametrize("bad", ["UPPER", "-lead", "has space", "x" * 129, "a/b"])
async def test_invalid_names_rejected(
    client: httpx.AsyncClient, admin_headers: dict[str, str], bad: str
) -> None:
    resp = await client.put(f"/admin/secrets/{bad}", json={"value": "x"}, headers=admin_headers)
    assert resp.status_code in (404, 422)
    if "/" not in bad:
        assert resp.status_code == 422


async def test_empty_value_rejected(
    client: httpx.AsyncClient, admin_headers: dict[str, str]
) -> None:
    resp = await client.put(
        "/admin/secrets/pytest-sec-x", json={"value": ""}, headers=admin_headers
    )
    assert resp.status_code == 422


def _admin_routes() -> list[tuple[str, str, dict[str, Any] | None]]:
    zero = "00000000-0000-0000-0000-000000000000"
    return [
        ("PUT", "/admin/secrets/pytest-sec-a", {"value": "x"}),
        ("GET", "/admin/secrets", None),
        ("DELETE", "/admin/secrets/pytest-sec-a", None),
        ("GET", "/admin/policies", None),
        ("POST", "/admin/policies", {"source_type": "s", "max_level": "public"}),
        ("GET", f"/admin/policies/{zero}", None),
        ("PUT", f"/admin/policies/{zero}", {"source_type": "s", "max_level": "public"}),
        ("PATCH", f"/admin/policies/{zero}", {"source_type": "s"}),
        ("DELETE", f"/admin/policies/{zero}", None),
        ("GET", "/admin/audit", None),
        ("POST", "/admin/llm/test", {}),
    ]


@pytest.mark.parametrize("status_", ["active", "pending"])
@pytest.mark.parametrize(("method", "path", "payload"), _admin_routes())
async def test_non_admins_forbidden(
    client: httpx.AsyncClient,
    make_user: MakeUser,
    status_: str,
    method: str,
    path: str,
    payload: dict[str, Any] | None,
) -> None:
    roles = ["member"] if status_ == "active" else []
    _, headers = await make_user(status=status_, roles=roles)
    resp = await client.request(method, path, json=payload, headers=headers)
    assert resp.status_code == 403
    no_auth = await client.request(method, path, json=payload)
    assert no_auth.status_code == 401


async def test_no_response_contains_secret_value(
    client: httpx.AsyncClient, admin_headers: dict[str, str], clean_secrets: None
) -> None:
    value = "distinct-" + pysecrets.token_urlsafe(32)
    needles = [value, base64.b64encode(value.encode()).decode()]
    name = _name()
    responses = [
        await client.put(f"/admin/secrets/{name}", json={"value": value}, headers=admin_headers)
    ]
    for path in ("/admin/secrets", "/admin/policies", "/admin/audit?limit=500", "/me"):
        responses.append(await client.get(path, headers=admin_headers))
    responses.append(await client.delete(f"/admin/secrets/{name}", headers=admin_headers))
    responses.append(  # error path: the value must not be echoed in validation errors either
        await client.put("/admin/secrets/BAD NAME", json={"value": value}, headers=admin_headers)
    )
    for resp in responses:
        blob = resp.text + str(dict(resp.headers))
        for needle in needles:
            assert needle not in blob, resp.request.url
