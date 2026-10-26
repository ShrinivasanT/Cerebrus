"""Tool policy CRUD, 409s on roles/departments in use, and audit rows."""

import secrets as pysecrets
import uuid

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

from cb_common.models import AuditLog

pytestmark = pytest.mark.integration


async def test_tool_policy_lifecycle(
    app: FastAPI, client: httpx.AsyncClient, admin_headers: dict[str, str]
) -> None:
    tag = pysecrets.token_hex(4)
    role = (
        await client.post("/admin/roles", json={"name": f"tp-{tag}"}, headers=admin_headers)
    ).json()
    dept = (
        await client.post("/admin/departments", json={"name": f"tp-{tag}"}, headers=admin_headers)
    ).json()
    body = {"toolkit": "github", "role_id": role["id"], "access": "read"}
    created = await client.post("/admin/tool-policies", json=body, headers=admin_headers)
    assert created.status_code == 201
    policy = created.json()
    assert set(policy) == {
        "id", "toolkit", "role_id", "department_id", "access", "created_by", "created_at",
    }  # fmt: skip
    assert (
        await client.post("/admin/tool-policies", json=body, headers=admin_headers)
    ).status_code == 409
    dept_rule = await client.post(
        "/admin/tool-policies",
        json={"toolkit": "gmail", "department_id": dept["id"], "access": "write"},
        headers=admin_headers,
    )
    assert dept_rule.status_code == 201

    listing = (await client.get("/admin/tool-policies", headers=admin_headers)).json()
    assert {policy["id"], dept_rule.json()["id"]} <= {p["id"] for p in listing}

    # In use: deleting the role or department is refused until the rules are gone.
    role_del = await client.delete(f"/admin/roles/{role['id']}", headers=admin_headers)
    assert role_del.status_code == 409 and role_del.json()["detail"] == "in use"
    dept_del = await client.delete(f"/admin/departments/{dept['id']}", headers=admin_headers)
    assert dept_del.status_code == 409 and dept_del.json()["detail"] == "in use"

    for rule in (policy, dept_rule.json()):
        assert (
            await client.delete(f"/admin/tool-policies/{rule['id']}", headers=admin_headers)
        ).status_code == 204
    assert (
        await client.delete(f"/admin/tool-policies/{policy['id']}", headers=admin_headers)
    ).status_code == 404
    assert (
        await client.delete(f"/admin/roles/{role['id']}", headers=admin_headers)
    ).status_code == 204
    assert (
        await client.delete(f"/admin/departments/{dept['id']}", headers=admin_headers)
    ).status_code == 204

    async with app.state.session_factory() as session:
        actions = set(
            (
                await session.scalars(
                    select(AuditLog.action).where(AuditLog.target_id == policy["id"])
                )
            ).all()
        )
    assert actions == {"tool_policy.create", "tool_policy.delete"}


@pytest.mark.parametrize(
    "body",
    [
        {"toolkit": "slack", "access": "read"},
        {"toolkit": "github", "access": "admin"},
        {"toolkit": "github", "access": "read", "role_id": str(uuid.uuid4())},
        {"toolkit": "github", "access": "read", "department_id": str(uuid.uuid4())},
    ],
)
async def test_invalid_references_are_422(
    client: httpx.AsyncClient, admin_headers: dict[str, str], body: dict[str, str]
) -> None:
    resp = await client.post("/admin/tool-policies", json=body, headers=admin_headers)
    assert resp.status_code == 422


async def test_duplicate_global_rule_is_409(
    client: httpx.AsyncClient, admin_headers: dict[str, str]
) -> None:
    body = {"toolkit": "googlecalendar", "access": "read"}
    first = await client.post("/admin/tool-policies", json=body, headers=admin_headers)
    assert first.status_code == 201
    try:
        dup = await client.post("/admin/tool-policies", json=body, headers=admin_headers)
        assert dup.status_code == 409  # NULLS NOT DISTINCT
    finally:
        await client.delete(f"/admin/tool-policies/{first.json()['id']}", headers=admin_headers)
