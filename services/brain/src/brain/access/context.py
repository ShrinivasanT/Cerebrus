"""Apply an AccessContext to a database transaction (drives the brain_search RLS policies)."""

from __future__ import annotations

from collections.abc import Iterable

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from cb_policy import AccessContext


def _validated(keys: Iterable[str]) -> str:
    """Comma-join keys after checking they are ASCII-printable and comma-free.

    The error never includes the offending key.
    """
    out: list[str] = []
    for key in keys:
        if not key.isascii() or not key.isprintable() or "," in key:
            raise ValueError("invalid access context key")
        out.append(key)
    return ",".join(out)


async def apply_access_context(session: AsyncSession, ctx: AccessContext) -> None:
    """Set ``app.principals`` / ``app.grants`` transaction-locally (``set_config(..., true)``).

    Must run inside the caller's transaction before any brain query. Unset settings deny all.
    """
    principals = _validated(ctx.principal_keys())
    grants = _validated(ctx.grant_keys())
    await session.execute(
        text("SELECT set_config('app.principals', :p, true), set_config('app.grants', :g, true)"),
        {"p": principals, "g": grants},
    )
