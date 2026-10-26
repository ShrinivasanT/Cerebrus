"""Policies CRUD."""

import uuid
from collections.abc import AsyncIterator

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import delete, select

from cb_common.models import AuditLog, ClassificationLevel, Policy, Role

pytestmark = pytest.mark.integration
SOURCE = "pytest-source"


@pytest.fixture(autouse=True)
async def clean_policies(app: FastAPI) -> AsyncIterator[None]:
    yield
    async with app.state.session_factory() as session:
        await session.execute(delete(Policy).where(Policy.source_type.like("pytest-%")))
        await session.commit()


async def _level(app: FastAPI) -> str:
    async with app.state.session_factory() as session:
        name = await session.scalar(
            select(ClassificationLevel.name).order_by(ClassificationLevel.rank)
        )
    assert name is not None
    return str(name)


async def _role_id(app: FastAPI) -> uuid.UUID:
    async with app.state.session_factory() as session:
        rid = await session.scalar(select(Role.id).where(Role.name == "member"))
    assert rid is not None
    return uuid.UUID(str(rid))


async def _audit_actions(app: FastAPI, policy_id: str) -> list[str]:
    async with app.state.session_factory() as session:
        rows = await session.scalars(
            select(AuditLog.action)
            .where(AuditLog.target_id == policy_id)
            .order_by(AuditLog.created_at)
        )
        return list(rows)


async def test_crud_lifecycle_with_audit(
    client: httpx.AsyncClient, admin_headers: dict[str, str], app: FastAPI
) -> None:
    level = await _level(app)
    role_id = await _role_id(app)
    created = await client.post(
        "/admin/policies",
        json={"source_type": SOURCE, "role_id": str(role_id), "max_level": level},
        headers=admin_headers,
    )
    assert created.status_code == 201
    pol = created.json()
    assert pol["effect"] == "allow" and pol["department_id"] is None
    pid = pol["id"]

    got = await client.get(f"/admin/policies/{pid}", headers=admin_headers)
    assert got.json() == pol
    assert pid in [
        p["id"] for p in (await client.get("/admin/policies", headers=admin_headers)).json()
    ]

    patched = await client.patch(
        f"/admin/policies/{pid}", json={"source_type": "pytest-other"}, headers=admin_headers
    )
    assert patched.status_code == 200
    assert patched.json()["source_type"] == "pytest-other"
    assert patched.json()["role_id"] == str(role_id)
    assert patched.json()["updated_at"] > pol["updated_at"]

    put = await client.put(
        f"/admin/policies/{pid}",
        json={"source_type": SOURCE, "max_level": level},
        headers=admin_headers,
    )
    assert put.status_code == 200 and put.json()["role_id"] is None

    assert (await client.delete(f"/admin/policies/{pid}", headers=admin_headers)).status_code == 204
    assert (await client.get(f"/admin/policies/{pid}", headers=admin_headers)).status_code == 404
    assert await _audit_actions(app, pid) == [
        "policy.create",
        "policy.update",
        "policy.update",
        "policy.delete",
    ]


async def test_validation(
    client: httpx.AsyncClient, admin_headers: dict[str, str], app: FastAPI
) -> None:
    level = await _level(app)
    ok = {"source_type": SOURCE, "max_level": level}
    bad_bodies = [
        {**ok, "source_type": ""},
        {**ok, "max_level": "no-such-level"},
        {**ok, "effect": "deny"},
        {**ok, "role_id": str(uuid.uuid4())},
        {**ok, "department_id": str(uuid.uuid4())},
    ]
    for body in bad_bodies:
        resp = await client.post("/admin/policies", json=body, headers=admin_headers)
        assert resp.status_code == 422, body
    created = await client.post("/admin/policies", json=ok, headers=admin_headers)
    pid = created.json()["id"]
    for patch in ({"max_level": "nope"}, {"effect": "deny"}, {"source_type": None}):
        resp = await client.patch(f"/admin/policies/{pid}", json=patch, headers=admin_headers)
        assert resp.status_code == 422, patch


async def test_unknown_policy_404(client: httpx.AsyncClient, admin_headers: dict[str, str]) -> None:
    missing = f"/admin/policies/{uuid.uuid4()}"
    assert (await client.get(missing, headers=admin_headers)).status_code == 404
    assert (await client.delete(missing, headers=admin_headers)).status_code == 404
    assert (
        await client.patch(missing, json={"source_type": "x"}, headers=admin_headers)
    ).status_code == 404
