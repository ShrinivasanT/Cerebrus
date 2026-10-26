"""Coverage guard: every write route must be listed with the audit action(s) it records.

A new POST/PUT/PATCH/DELETE route that is not in ``EXPECTED_AUDIT`` fails the unit test, and an
action that is not actually passed to ``record_audit`` in the route's module fails it too. The
integration test then drives every mapped route and checks the audit row exists.
"""

import inspect
import secrets as pysecrets
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.routing import iter_route_contexts
from sqlalchemy import delete, select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cb_common.models import AuditLog, Source, User
from control_plane.main import create_app
from control_plane.settings import ControlPlaneSettings

if TYPE_CHECKING:
    from conftest import RecordingPublisher

WRITE = {"POST", "PUT", "PATCH", "DELETE"}
Key = tuple[str, str]
MakeUser = Callable[..., Awaitable[tuple[User, dict[str, str]]]]

EXPECTED_AUDIT: dict[Key, set[str]] = {
    ("POST", "/auth/login"): {"auth.login"},
    # Rotation itself is not audited; only the replay of a revoked token is.
    ("POST", "/auth/refresh"): {"auth.refresh_reuse_detected"},
    ("POST", "/auth/logout"): {"auth.logout"},
    ("POST", "/admin/llm/test"): {"llm.test"},
    ("PUT", "/admin/secrets/{name}"): {"secret.create", "secret.update"},
    ("DELETE", "/admin/secrets/{name}"): {"secret.delete"},
    ("POST", "/admin/identities"): {"identity.create"},
    ("DELETE", "/admin/identities/{identity_id}"): {"identity.delete"},
    ("POST", "/me/link-codes"): {"link_code.create"},
    ("DELETE", "/me/identities/{provider}"): {"identity.unlink"},
    ("POST", "/admin/departments"): {"department.create"},
    ("PUT", "/admin/departments/{department_id}"): {"department.update"},
    ("DELETE", "/admin/departments/{department_id}"): {"department.delete"},
    ("POST", "/admin/policies"): {"policy.create"},
    ("PUT", "/admin/policies/{policy_id}"): {"policy.update"},
    ("PATCH", "/admin/policies/{policy_id}"): {"policy.update"},
    ("DELETE", "/admin/policies/{policy_id}"): {"policy.delete"},
    ("POST", "/admin/sources"): {"source.create"},
    ("PATCH", "/admin/sources/{source_id}"): {"source.update"},
    ("POST", "/admin/sources/{source_id}/sync"): {"source.sync"},
    ("POST", "/admin/sources/{source_id}/reconcile"): {"source.reconcile"},
    ("POST", "/admin/roles"): {"role.create"},
    ("PUT", "/admin/roles/{role_id}"): {"role.update"},
    ("DELETE", "/admin/roles/{role_id}"): {"role.delete"},
    ("POST", "/admin/users"): {"user.create"},
    ("POST", "/admin/users/{user_id}/approve"): {"user.approve"},
    ("POST", "/admin/users/{user_id}/disable"): {"user.disable"},
    ("PUT", "/admin/users/{user_id}/roles"): {"user.roles.set"},
    ("PUT", "/admin/users/{user_id}/departments"): {"user.departments.set"},
    # --- Phase 6 (frozen in wave 0; each route's own test file drives it, see NOT_DRIVEN) ---
    ("POST", "/auth/session/login"): {"auth.login"},
    # Like /auth/refresh: rotation itself is not audited; only a replayed revoked token is.
    ("POST", "/auth/session/refresh"): {"auth.refresh_reuse_detected"},
    ("POST", "/auth/session/logout"): {"auth.logout"},
    ("POST", "/auth/signup"): {"auth.signup"},
    ("POST", "/admin/users/{user_id}/reject"): {"user.reject"},
    ("POST", "/admin/users/{user_id}/enable"): {"user.enable"},
    ("PUT", "/admin/users/{user_id}/password"): {"user.password.set"},
    ("PUT", "/admin/settings/{key}"): {"setting.update"},
    ("DELETE", "/admin/settings/{key}"): {"setting.delete"},
    ("POST", "/admin/tool-policies"): {"tool_policy.create"},
    ("DELETE", "/admin/tool-policies/{policy_id}"): {"tool_policy.delete"},
    ("POST", "/admin/levels"): {"level.create"},
    ("DELETE", "/admin/levels/{name}"): {"level.delete"},
    # --- Phase 7: user portal (driven by test_user_portal.py, see NOT_DRIVEN) ---
    ("POST", "/me/connections/{provider}/connect"): {"connection.connect"},
    ("DELETE", "/me/connections/{provider}"): {"connection.disconnect"},
    ("POST", "/me/onboarding/complete"): {"user.onboarded"},
    ("POST", "/admin/org-connections/{provider}"): {"org_connection.connect"},
    ("DELETE", "/admin/org-connections/{provider}"): {"org_connection.disconnect"},
}
# Write routes that are deliberately not audited (service-to-service, high frequency).
UNAUDITED: set[Key] = {
    ("POST", "/internal/v1/status/{service}"),
    # The brain worker reporting a user's Drive token failing; not a user or admin action.
    ("POST", "/internal/v1/drive-credentials/{user_id}/status"),
}
# Read-only routes that still write an audit row: (method, path) -> action.
READ_AUDIT: dict[Key, str] = {("GET", "/admin/users/{user_id}/access"): "user.access.view"}
# Needs a configured chat model behind the gateway; covered by test_admin_llm.py.
# Phase 6 routes are driven (audit row asserted) by their owning track's test files:
# test_session.py, test_signup.py, test_admin_users_phase6.py, test_admin_settings.py,
# test_admin_tool_policies.py, test_admin_levels_phase6.py.
NOT_DRIVEN = (
    {("POST", "/admin/llm/test")}
    | {key for key in EXPECTED_AUDIT if key[1].startswith(("/auth/session/", "/auth/signup"))}
    | {
        ("POST", "/admin/users/{user_id}/reject"),
        ("POST", "/admin/users/{user_id}/enable"),
        ("PUT", "/admin/users/{user_id}/password"),
        ("PUT", "/admin/settings/{key}"),
        ("DELETE", "/admin/settings/{key}"),
        ("POST", "/admin/tool-policies"),
        ("DELETE", "/admin/tool-policies/{policy_id}"),
        ("POST", "/admin/levels"),
        ("DELETE", "/admin/levels/{name}"),
    }
    | {key for key in EXPECTED_AUDIT if key[1].startswith(("/me/connections", "/me/onboarding"))}
    | {key for key in EXPECTED_AUDIT if key[1].startswith("/admin/org-connections")}
)


def _write_routes(app: FastAPI) -> dict[Key, Callable[..., Any]]:
    found: dict[Key, Callable[..., Any]] = {}
    for route in iter_route_contexts(app.routes):
        path, methods, endpoint = route.path, route.methods, route.endpoint
        if not path or not methods or endpoint is None or path.startswith("/_test/"):
            continue
        for method in methods & WRITE:
            found[(method, path)] = endpoint
    return found


def test_every_write_route_has_an_audit_mapping(unit_settings: ControlPlaneSettings) -> None:
    routes = _write_routes(create_app(unit_settings))
    unmapped = sorted(set(routes) - set(EXPECTED_AUDIT) - UNAUDITED)
    assert not unmapped, (
        f"write routes without an audit mapping (add to EXPECTED_AUDIT): {unmapped}"
    )
    stale = sorted(set(EXPECTED_AUDIT) - set(routes))
    assert not stale, f"EXPECTED_AUDIT lists routes that no longer exist: {stale}"


def test_mapped_actions_are_recorded_in_the_route_module(
    unit_settings: ControlPlaneSettings,
) -> None:
    routes = _write_routes(create_app(unit_settings))
    problems: list[str] = []
    for key, actions in EXPECTED_AUDIT.items():
        module = inspect.getmodule(routes[key])
        assert module is not None
        source = inspect.getsource(module)
        if "record_audit(" not in source:
            problems.append(f"{key}: module {module.__name__} never calls record_audit")
        problems.extend(
            f"{key}: action {a!r} not found in {module.__name__}"
            for a in actions
            if f'"{a}"' not in source
        )
    assert not problems, "\n".join(problems)


@pytest.mark.integration
async def test_every_mapped_route_writes_its_audit_row(
    app: FastAPI,
    client: httpx.AsyncClient,
    admin_headers: dict[str, str],
    make_user: MakeUser,
    settings: ControlPlaneSettings,
    publisher: "RecordingPublisher",
    brain_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    start = datetime.now(UTC)
    tag = pysecrets.token_hex(4)
    adm = admin_headers

    async def call(method: str, url: str, expect: int, **kw: Any) -> httpx.Response:
        headers = kw.pop("headers", adm)
        resp = await client.request(method, url, headers=headers, **kw)
        assert resp.status_code == expect, f"{method} {url}: {resp.status_code} {resp.text}"
        return resp

    # users
    created = (
        await call(
            "POST",
            "/admin/users",
            201,
            json={"email": f"cov-{tag}@test.example", "password": "a long enough password"},
        )
    ).json()
    uid = created["id"]
    pending, _ = await make_user(status="pending")
    await call("POST", f"/admin/users/{pending.id}/approve", 200)
    await call("POST", f"/admin/users/{pending.id}/disable", 200)

    await call("GET", f"/admin/users/{uid}/access", 200)

    # roles + departments
    role = (await call("POST", "/admin/roles", 201, json={"name": f"cov-role-{tag}"})).json()
    await call("PUT", f"/admin/roles/{role['id']}", 200, json={"description": "x"})
    dept = (await call("POST", "/admin/departments", 201, json={"name": f"cov-dept-{tag}"})).json()
    await call("PUT", f"/admin/departments/{dept['id']}", 200, json={"name": f"cov-d2-{tag}"})
    await call("PUT", f"/admin/users/{uid}/roles", 200, json={"roles": [f"cov-role-{tag}"]})
    await call(
        "PUT", f"/admin/users/{uid}/departments", 200, json={"departments": [f"cov-d2-{tag}"]}
    )

    # policies
    pol_body = {"source_type": f"cov-{tag}", "role_id": role["id"], "max_level": "internal"}
    pol = (await call("POST", "/admin/policies", 201, json=pol_body)).json()
    await call("PUT", f"/admin/policies/{pol['id']}", 200, json={**pol_body, "max_level": "public"})
    await call("PATCH", f"/admin/policies/{pol['id']}", 200, json={"max_level": "internal"})
    await call("DELETE", f"/admin/policies/{pol['id']}", 204)

    # sources (jobs go to the recording publisher, not RabbitMQ)
    src = (
        await call(
            "POST",
            "/admin/sources",
            201,
            json={
                "type": "fake",
                "name": f"cov-src-{tag}",
                "config": {"default_level": "internal"},
            },
        )
    ).json()
    await call("PATCH", f"/admin/sources/{src['id']}", 200, json={"name": f"cov-src2-{tag}"})
    await call("POST", f"/admin/sources/{src['id']}/sync", 202)
    await call("POST", f"/admin/sources/{src['id']}/reconcile", 202)
    # control_plane cannot delete sources; remove the test row as brain_worker.
    async with brain_session_factory() as bsession:
        await bsession.execute(delete(Source).where(Source.id == uuid.UUID(src["id"])))
        await bsession.commit()

    # identities
    ident = (
        await call(
            "POST",
            "/admin/identities",
            201,
            json={"user_id": uid, "provider": "slack", "external_id": f"cov-{tag}"},
        )
    ).json()
    await call("DELETE", f"/admin/identities/{ident['id']}", 204)

    # secrets
    name = f"pytest-cov-{tag}"
    await call("PUT", f"/admin/secrets/{name}", 200, json={"value": "one"})
    await call("PUT", f"/admin/secrets/{name}", 200, json={"value": "two"})
    await call("DELETE", f"/admin/secrets/{name}", 204)

    # auth (the created user logs in, rotates, replays the old token, logs out)
    login = (
        await call(
            "POST",
            "/auth/login",
            200,
            headers={},
            json={"email": f"cov-{tag}@test.example", "password": "a long enough password"},
        )
    ).json()
    rotated = (
        await call(
            "POST", "/auth/refresh", 200, headers={}, json={"refresh_token": login["refresh_token"]}
        )
    ).json()
    await call(
        "POST", "/auth/refresh", 401, headers={}, json={"refresh_token": login["refresh_token"]}
    )
    again = (
        await call(
            "POST",
            "/auth/login",
            200,
            headers={},
            json={"email": f"cov-{tag}@test.example", "password": "a long enough password"},
        )
    ).json()
    await call(
        "POST", "/auth/logout", 204, headers={}, json={"refresh_token": again["refresh_token"]}
    )
    assert rotated["refresh_token"]

    # self-service linking (as the created user)
    me_user = {"Authorization": f"Bearer {login['access_token']}"}
    await call("POST", "/me/link-codes", 201, headers=me_user, json={"channel": "telegram"})
    await call(
        "POST",
        "/admin/identities",
        201,
        json={"user_id": uid, "provider": "telegram", "external_id": f"cov-tg-{tag}"},
    )
    await call("DELETE", "/me/identities/telegram", 204, headers=me_user)

    # cleanup of what the API can remove
    await call("DELETE", f"/admin/departments/{dept['id']}", 204)
    await call("DELETE", f"/admin/roles/{role['id']}", 204)

    async with app.state.session_factory() as session:
        seen = set(
            (
                await session.scalars(select(AuditLog.action).where(AuditLog.created_at >= start))
            ).all()
        )
    expected = {
        a for key, actions in EXPECTED_AUDIT.items() if key not in NOT_DRIVEN for a in actions
    }
    expected |= set(READ_AUDIT.values())
    missing = expected - seen
    assert not missing, f"audit actions never recorded: {sorted(missing)}"
    async with app.state.session_factory() as session:
        user = await session.get(User, uuid.UUID(uid))
        if user is not None:
            try:
                await session.delete(user)
                await session.commit()
            except DBAPIError:
                await session.rollback()  # referenced elsewhere; harmless test row
