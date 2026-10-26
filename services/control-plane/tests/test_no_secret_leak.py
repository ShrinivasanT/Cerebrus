"""Store a distinctive secret, then GET every route as admin: the value must never appear."""

import base64
import re
import secrets as pysecrets
import uuid

import httpx
import pytest
from fastapi import FastAPI
from fastapi.routing import iter_route_contexts
from sqlalchemy import delete

from cb_common.models import Secret

pytestmark = pytest.mark.integration

# Starts an OAuth redirect to Google (needs network); the secret vault is not involved.
SKIP_PREFIXES = ("/auth/google/", "/_test/")


async def test_secret_value_never_leaves_via_any_get_route(
    app: FastAPI, client: httpx.AsyncClient, admin_headers: dict[str, str]
) -> None:
    tag = pysecrets.token_hex(4)
    name = f"pytest-leak-{tag}"
    value = f"LEAK-CANARY-{pysecrets.token_urlsafe(24)}"
    raw = value.encode()
    needles = {
        "plain": value,
        "base64": base64.b64encode(raw).decode(),
        "base64-nopad": base64.b64encode(raw).decode().rstrip("="),
        "base64url": base64.urlsafe_b64encode(raw).decode().rstrip("="),
        "hex": raw.hex(),
        "hex-upper": raw.hex().upper(),
    }

    ids: dict[str, str] = {"name": name}
    created: list[tuple[str, str]] = []
    try:

        async def post(method: str, url: str, body: dict[str, object], ok: int) -> dict[str, str]:
            resp = await client.request(method, url, json=body, headers=admin_headers)
            assert resp.status_code == ok, resp.text
            data: dict[str, str] = resp.json() if resp.content else {}
            return data

        await post("PUT", f"/admin/secrets/{name}", {"value": value}, 200)
        me = (await client.get("/me", headers=admin_headers)).json()
        ids["user_id"] = me["id"]
        dept = await post("POST", "/admin/departments", {"name": f"leak-{tag}"}, 201)
        ids["department_id"] = dept["id"]
        created.append(("departments", dept["id"]))
        role = await post("POST", "/admin/roles", {"name": f"leak-{tag}"}, 201)
        ids["role_id"] = role["id"]
        created.append(("roles", role["id"]))
        policy = await post(
            "POST",
            "/admin/policies",
            {"source_type": f"leak-{tag}", "role_id": role["id"], "max_level": "internal"},
            201,
        )
        ids["policy_id"] = policy["id"]
        created.append(("policies", policy["id"]))
        ident = await post(
            "POST",
            "/admin/identities",
            {"user_id": me["id"], "provider": "slack", "external_id": f"leak-{tag}"},
            201,
        )
        ids["identity_id"] = ident["id"]
        created.append(("identities", ident["id"]))

        checked = 0
        leaks: list[str] = []
        for route in iter_route_contexts(app.routes):
            path = route.path or ""
            if "GET" not in (route.methods or set()) or path.startswith(SKIP_PREFIXES):
                continue
            url = path
            for param in re.findall(r"{(\w+)", path):
                url = url.replace("{" + param + "}", ids.get(param, str(uuid.uuid4())))
            resp = await client.get(url, headers=admin_headers)
            checked += 1
            haystack = resp.text + "\n" + "\n".join(f"{k}: {v}" for k, v in resp.headers.items())
            leaks.extend(
                f"GET {path} leaks {label} form" for label, n in needles.items() if n in haystack
            )
            # /readyz may report a dependency down; the usage views answer 503 when the test app
            # has no litellm (OBS_DATABASE_URL) connection. Neither returns secrets.
            allowed_5xx = path == "/readyz" or path.startswith("/admin/usage/")
            assert resp.status_code < 500 or allowed_5xx, f"{url}: {resp.status_code}"
        assert checked >= 10, "route enumeration found suspiciously few GET routes"
        assert not leaks, "\n".join(leaks)
    finally:
        for kind, rid in reversed(created):
            await client.delete(f"/admin/{kind}/{rid}", headers=admin_headers)
        async with app.state.session_factory() as session:
            await session.execute(delete(Secret).where(Secret.name == name))
            await session.commit()
