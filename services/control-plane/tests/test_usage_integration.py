"""Usage endpoints against the real litellm cb_obs views (TEST_OBS_DATABASE_URL).

The views may be empty on a fresh stack, so these check status codes, shapes and validation.
"""

import os

import httpx
import pytest

from control_plane.settings import ControlPlaneSettings

pytestmark = pytest.mark.integration


@pytest.fixture
def settings(settings: ControlPlaneSettings) -> ControlPlaneSettings:
    url = os.environ.get("TEST_OBS_DATABASE_URL")
    if not url:
        pytest.skip("TEST_OBS_DATABASE_URL not set")
    return settings.model_copy(update={"obs_database_url": url})


async def test_admin_only(client: httpx.AsyncClient) -> None:
    assert (await client.get("/admin/usage/summary")).status_code == 401


async def test_summary_shape(client: httpx.AsyncClient, admin_headers: dict[str, str]) -> None:
    resp = await client.get("/admin/usage/summary", params={"days": 30}, headers=admin_headers)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["days"] == 30
    assert set(body) >= {"spend", "prompt_tokens", "completion_tokens", "requests", "failed"}
    assert isinstance(body["by_service"], list) and isinstance(body["by_model"], list)


@pytest.mark.parametrize("group_by", ["service", "model"])
async def test_daily_groups(
    client: httpx.AsyncClient, admin_headers: dict[str, str], group_by: str
) -> None:
    resp = await client.get(
        "/admin/usage/daily", params={"group_by": group_by}, headers=admin_headers
    )
    assert resp.status_code == 200, resp.text
    for row in resp.json():
        assert set(row) == {
            "day",
            "group",
            "spend",
            "prompt_tokens",
            "completion_tokens",
            "requests",
            "failed",
        }


async def test_daily_range_limits(client: httpx.AsyncClient, admin_headers: dict[str, str]) -> None:
    resp = await client.get(
        "/admin/usage/daily",
        params={"start": "2024-01-01", "end": "2026-01-01"},
        headers=admin_headers,
    )
    assert resp.status_code == 422


async def test_users_and_budgets(client: httpx.AsyncClient, admin_headers: dict[str, str]) -> None:
    users = await client.get("/admin/usage/users", params={"limit": 5}, headers=admin_headers)
    assert users.status_code == 200, users.text
    assert len(users.json()) <= 5
    for row in users.json():
        assert set(row) == {"user_id", "email", "spend", "requests", "tokens"}
    budgets = await client.get("/admin/usage/budgets", headers=admin_headers)
    assert budgets.status_code == 200, budgets.text
    for row in budgets.json():
        assert set(row) == {
            "key_alias",
            "spend",
            "max_budget",
            "budget_duration",
            "budget_reset_at",
        }


async def test_503_without_obs_url(
    client: httpx.AsyncClient, admin_headers: dict[str, str], app
) -> None:  # type: ignore[no-untyped-def]
    app.state.obs_session_factory = None
    resp = await client.get("/admin/usage/budgets", headers=admin_headers)
    assert resp.status_code == 503
    assert resp.json()["detail"] == "usage data is not configured"
