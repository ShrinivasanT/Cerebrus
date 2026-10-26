"""HttpRemoteConfig (S1) against the in-process control plane over ASGI."""

from __future__ import annotations

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from cb_common.remote_config import ConfigSnapshot

from .support import put_setting

pytestmark = pytest.mark.integration

KEY = "tools.approval_ttl_minutes"


async def test_applies_a_change_reports_status_and_services_shows_applied(
    app,
    client: httpx.AsyncClient,
    admin_headers: dict[str, str],
    tokens: dict[str, str],
    super_engine: AsyncEngine,
) -> None:
    from cb_common.config_client import HttpRemoteConfig

    applied: list[ConfigSnapshot] = []

    async def on_change(snap: ConfigSnapshot) -> None:
        applied.append(snap)

    rc = HttpRemoteConfig(
        "agent",
        base_url="http://test",
        token=tokens["agent"],
        env={},
        poll_seconds=3600,  # the test drives refresh() itself
        http=client,
    )
    rc.subscribe(on_change)
    await rc.start()
    try:
        await put_setting(client, admin_headers, KEY, 21)
        assert await rc.refresh() is True
        assert rc.snapshot.get(KEY) == 21
        assert applied and applied[-1].get(KEY) == 21
        assert await rc.refresh() is False  # 304: nothing new

        async with super_engine.begin() as conn:
            row = (
                await conn.execute(
                    text(
                        "SELECT revision, ok, error_code FROM control.service_status "
                        "WHERE service = 'agent'"
                    )
                )
            ).one()
        assert row.ok is True and row.error_code is None
        assert row.revision == rc.snapshot.revision

        services = await client.get("/admin/services", headers=admin_headers)
        assert services.status_code == 200
        agent = next(s for s in services.json() if s["service"] == "agent")
        assert agent["state"] == "applied"
        assert agent["applied_revision"] == agent["current_revision"] == rc.snapshot.revision

        # A failing callback is reported as an error with its code, not raised.
        async def broken(snap: ConfigSnapshot) -> None:
            from cb_common.config_client import ConfigApplyError

            raise ConfigApplyError("composio_key_missing")

        rc.subscribe(broken)
        await put_setting(client, admin_headers, KEY, 22)
        assert await rc.refresh() is True
        services = await client.get("/admin/services", headers=admin_headers)
        agent = next(s for s in services.json() if s["service"] == "agent")
        assert agent["state"] == "error" and agent["error_code"] == "composio_key_missing"
    finally:
        await rc.stop()
