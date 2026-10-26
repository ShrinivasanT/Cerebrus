"""Every route is enumerated from the live app, so a new /admin route is covered automatically.

* ``/admin/*``: unauthenticated -> 401, pending user -> 403, active non-admin member -> 403.
  The dependency must reject before body/path validation matters (a 422 here is a bug).
* every other route except the public ones: a pending user is refused (403; 401/404 are tolerated
  for routes that resolve identity differently).
"""

import uuid
from collections.abc import Awaitable, Callable

import httpx
import pytest
from fastapi import FastAPI
from fastapi.routing import iter_route_contexts

from cb_common.models import User

pytestmark = pytest.mark.integration

MakeUser = Callable[..., Awaitable[tuple[User, dict[str, str]]]]
METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE"}
# Reachable without an active account on purpose.
PUBLIC_PREFIXES = ("/auth/", "/docs", "/redoc", "/openapi.json")
PUBLIC_PATHS = {
    "/me",
    "/healthz",
    "/readyz",
    # Phase 4: pending users may link a chat account before approval (they still get no
    # answers until an admin activates them); disabled users are rejected by the route.
    "/me/link-codes",
    "/me/identities",
    "/me/identities/{provider}",
    # Phase 7: Google's browser redirect after a user connects their own Drive. It carries no
    # bearer token; the user comes from the OAuth state cookie, and without one it redirects.
    "/me/connections/google_drive/callback",
}
TEST_ONLY_PREFIX = "/_test/"  # probe routes added by the conftest `app` fixture


def _fill(path: str) -> str:
    out = path
    for part in path.split("/"):
        if part.startswith("{") and part.endswith("}"):
            name = part[1:-1].split(":")[0]
            value = "pytest-guard" if name == "name" else str(uuid.uuid4())
            out = out.replace(part, value)
    return out


def _requests(app: FastAPI) -> list[tuple[str, str, str]]:
    found: list[tuple[str, str, str]] = []
    for route in iter_route_contexts(app.routes):
        path, methods = route.path, route.methods
        if not path or not methods or path.startswith(TEST_ONLY_PREFIX):
            continue
        for method in sorted(methods & METHODS):
            found.append((method, path, _fill(path)))
    return found


async def _call(
    client: httpx.AsyncClient, method: str, url: str, headers: dict[str, str] | None
) -> httpx.Response:
    body = {} if method in {"POST", "PUT", "PATCH"} else None
    return await client.request(method, url, json=body, headers=headers)


async def test_admin_routes_exist(app: FastAPI) -> None:
    admin_routes = [r for r in _requests(app) if r[1].startswith("/admin/")]
    assert len(admin_routes) >= 20, "route enumeration found suspiciously few /admin routes"


async def test_admin_routes_reject_non_admins(
    app: FastAPI, client: httpx.AsyncClient, make_user: MakeUser
) -> None:
    _, member = await make_user(status="active", roles=["member"])
    _, pending = await make_user(status="pending")
    failures: list[str] = []
    for method, template, url in _requests(app):
        if not template.startswith("/admin/"):
            continue
        for label, headers, expected in (
            ("anonymous", None, 401),
            ("pending", pending, 403),
            ("member", member, 403),
        ):
            resp = await _call(client, method, url, headers)
            if resp.status_code != expected:
                failures.append(f"{label} {method} {template}: {resp.status_code} != {expected}")
    assert not failures, "\n".join(failures)


async def test_non_public_routes_reject_pending_users(
    app: FastAPI, client: httpx.AsyncClient, make_user: MakeUser
) -> None:
    _, pending = await make_user(status="pending")
    _, disabled = await make_user(status="disabled")
    failures: list[str] = []
    for method, template, url in _requests(app):
        if template in PUBLIC_PATHS or template.startswith(PUBLIC_PREFIXES):
            continue
        for label, headers in (("pending", pending), ("disabled", disabled)):
            resp = await _call(client, method, url, headers)
            if resp.status_code not in {401, 403, 404}:
                failures.append(f"{label} {method} {template}: {resp.status_code}")
    assert not failures, "\n".join(failures)
