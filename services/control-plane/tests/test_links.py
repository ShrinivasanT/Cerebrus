"""Self-service chat linking: /me/link-codes and /me/identities."""

import re
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import delete, select

from cb_common.linking import MAX_LIVE_CODES_PER_USER, hash_link_code
from cb_common.models import AuditLog, Identity, LinkCode, User

MakeUser = Callable[..., Awaitable[tuple[User, dict[str, str]]]]
CODE_RE = re.compile(r"^[0-9A-Z]{5}-[0-9A-Z]{5}$")

pytestmark = pytest.mark.integration


async def _codes(app: FastAPI, user: User) -> list[LinkCode]:
    async with app.state.session_factory() as s:
        return list((await s.scalars(select(LinkCode).where(LinkCode.user_id == user.id))).all())


async def _audits(app: FastAPI, user: User, action: str) -> list[AuditLog]:
    async with app.state.session_factory() as s:
        return list(
            (
                await s.scalars(
                    select(AuditLog).where(
                        AuditLog.actor_user_id == user.id, AuditLog.action == action
                    )
                )
            ).all()
        )


async def _add_identity(app: FastAPI, user: User, provider: str, ext: str) -> None:
    async with app.state.session_factory() as s:
        s.add(Identity(user_id=user.id, provider=provider, external_id=ext))
        await s.commit()


async def test_create_code(app: FastAPI, client: httpx.AsyncClient, make_user: MakeUser) -> None:
    user, headers = await make_user()
    resp = await client.post("/me/link-codes", headers=headers, json={"channel": "telegram"})
    assert resp.status_code == 201
    body = resp.json()
    code = body["code"]
    assert CODE_RE.match(code)
    assert code in body["instructions"]
    assert datetime.fromisoformat(body["expires_at"]) > datetime.now(UTC)
    rows = await _codes(app, user)
    assert len(rows) == 1
    assert rows[0].code_hash == hash_link_code(code)
    assert rows[0].channel == "telegram"
    assert code not in rows[0].code_hash and code.replace("-", "") not in rows[0].code_hash
    audits = await _audits(app, user, "link_code.create")
    assert len(audits) == 1
    assert audits[0].meta == {"channel": "telegram"}
    assert code not in str(audits[0].meta)


async def test_pending_allowed_disabled_forbidden(
    client: httpx.AsyncClient, make_user: MakeUser
) -> None:
    _, pending = await make_user(status="pending")
    resp = await client.post("/me/link-codes", headers=pending, json={"channel": "telegram"})
    assert resp.status_code == 201
    _, disabled = await make_user(status="disabled")
    resp = await client.post("/me/link-codes", headers=disabled, json={"channel": "telegram"})
    assert resp.status_code == 403


async def test_unknown_channel_and_unauthenticated(
    client: httpx.AsyncClient, make_user: MakeUser
) -> None:
    _, headers = await make_user()
    resp = await client.post("/me/link-codes", headers=headers, json={"channel": "slack"})
    assert resp.status_code == 422
    assert (await client.post("/me/link-codes", json={"channel": "telegram"})).status_code == 401
    assert (await client.get("/me/identities")).status_code == 401
    assert (await client.delete("/me/identities/telegram")).status_code == 401


async def test_live_code_cap_and_purge(
    app: FastAPI, client: httpx.AsyncClient, make_user: MakeUser
) -> None:
    user, headers = await make_user()
    for _ in range(MAX_LIVE_CODES_PER_USER):
        r = await client.post("/me/link-codes", headers=headers, json={"channel": "telegram"})
        assert r.status_code == 201
    r = await client.post("/me/link-codes", headers=headers, json={"channel": "telegram"})
    assert r.status_code == 429
    assert len(await _codes(app, user)) == MAX_LIVE_CODES_PER_USER

    # Expire two and mark one used: they are purged, so a new code fits again.
    async with app.state.session_factory() as s:
        rows = list((await s.scalars(select(LinkCode).where(LinkCode.user_id == user.id))).all())
        rows[0].expires_at = datetime.now(UTC) - timedelta(minutes=1)
        rows[1].expires_at = datetime.now(UTC) - timedelta(minutes=1)
        rows[2].used_at = datetime.now(UTC)
        stale = {rows[0].id, rows[1].id, rows[2].id}
        await s.commit()
    r = await client.post("/me/link-codes", headers=headers, json={"channel": "telegram"})
    assert r.status_code == 201
    remaining = {c.id for c in await _codes(app, user)}
    assert not remaining & stale
    assert len(remaining) == MAX_LIVE_CODES_PER_USER - 3 + 1


async def test_list_identities_hides_external_id(
    app: FastAPI, client: httpx.AsyncClient, make_user: MakeUser
) -> None:
    user, headers = await make_user()
    other, _ = await make_user()
    await _add_identity(app, user, "telegram", f"tg-{uuid.uuid4().hex}")
    await _add_identity(app, other, "slack", f"sl-{uuid.uuid4().hex}")
    resp = await client.get("/me/identities", headers=headers)
    assert resp.status_code == 200
    data = resp.json()
    assert [set(i) for i in data] == [{"provider", "created_at"}]
    assert data[0]["provider"] == "telegram"
    assert "external_id" not in resp.text


async def test_unlink_only_own_identity(
    app: FastAPI, client: httpx.AsyncClient, make_user: MakeUser
) -> None:
    user, headers = await make_user()
    other, _ = await make_user()
    await _add_identity(app, user, "telegram", f"tg-{uuid.uuid4().hex}")
    await _add_identity(app, other, "telegram", f"tg-{uuid.uuid4().hex}")
    resp = await client.delete("/me/identities/telegram", headers=headers)
    assert resp.status_code == 204
    audits = await _audits(app, user, "identity.unlink")
    assert len(audits) == 1
    assert audits[0].meta == {"provider": "telegram", "via": "api"}
    async with app.state.session_factory() as s:
        left = (await s.scalars(select(Identity).where(Identity.user_id == other.id))).all()
        assert len(left) == 1
        await s.execute(delete(Identity).where(Identity.user_id == other.id))
        await s.commit()
    # Nothing left to unlink.
    resp = await client.delete("/me/identities/telegram", headers=headers)
    assert resp.status_code == 404
