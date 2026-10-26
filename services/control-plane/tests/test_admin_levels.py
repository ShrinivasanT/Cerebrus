"""Admin classification level routes against a real Postgres."""

from collections.abc import Awaitable, Callable

import httpx
import pytest

from cb_common.models import User

pytestmark = pytest.mark.integration

MakeUser = Callable[..., Awaitable[tuple[User, dict[str, str]]]]


async def test_levels_ordered_by_rank(
    client: httpx.AsyncClient, admin_headers: dict[str, str]
) -> None:
    resp = await client.get("/admin/levels", headers=admin_headers)
    assert resp.status_code == 200
    ranks = [level["rank"] for level in resp.json()]
    assert ranks and ranks == sorted(ranks)
    assert set(resp.json()[0]) == {"name", "rank"}


@pytest.mark.parametrize("user_status", ["active", "pending"])
async def test_non_admins_get_403(
    client: httpx.AsyncClient, make_user: MakeUser, user_status: str
) -> None:
    _, headers = await make_user(status=user_status, roles=["member"])
    assert (await client.get("/admin/levels", headers=headers)).status_code == 403
