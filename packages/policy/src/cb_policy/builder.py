"""Build an AccessContext from the control schema and synced group membership.

Contract (see docs/plans/phase-3-access-search.md §3): principals = user email, email domain,
``anyone`` and every group reached transitively through ``brain.principal_groups``; grants =
per source type, every level up to the highest-ranked ``max_level`` of the matching policies.
No matching policy = no grant (strict R1).

Only ``control.users`` columns id, email and status are read: that is all ``brain_search`` may
select. Emails are never logged, only the user id and counts.
"""

from __future__ import annotations

import logging
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from cb_policy._helpers import (
    anonymous_grants,
    grants_from_max_ranks,
    group_principals,
    identity_principals,
)
from cb_policy.context import ANYONE, AccessContext, deny_all

log = logging.getLogger(__name__)

MAX_GROUP_DEPTH = 10

_USER_SQL = text("SELECT id, email, status FROM control.users WHERE id = :user_id")

_LEVELS_SQL = text("SELECT name, rank FROM control.classification_levels")

# Groups reached from the user's email, following group-in-group membership upward. The path
# array stops cycles; depth stops runaway chains.
_GROUPS_SQL = text(
    """
    WITH RECURSIVE g(group_id, depth, path) AS (
        SELECT lower(pg.group_id), 1, ARRAY[lower(pg.group_id)]
        FROM brain.principal_groups pg
        WHERE pg.member_type = 'user' AND lower(pg.member_id) = :email
      UNION ALL
        SELECT lower(pg.group_id), g.depth + 1, g.path || lower(pg.group_id)
        FROM brain.principal_groups pg
        JOIN g ON pg.member_type = 'group' AND lower(pg.member_id) = g.group_id
        WHERE g.depth < :max_depth AND NOT (lower(pg.group_id) = ANY (g.path))
    )
    SELECT DISTINCT group_id FROM g
    """
)

_USER_GRANTS_SQL = text(
    """
    SELECT p.source_type, max(l.rank) AS max_rank
    FROM control.policies p
    JOIN control.classification_levels l ON l.name = p.max_level
    WHERE p.effect = 'allow'
      AND (p.role_id IS NULL
           OR p.role_id IN (SELECT role_id FROM control.user_roles WHERE user_id = :user_id))
      AND (p.department_id IS NULL
           OR p.department_id IN (
               SELECT department_id FROM control.user_departments WHERE user_id = :user_id))
    GROUP BY p.source_type
    """
)

_EVERYONE_GRANTS_SQL = text(
    """
    SELECT p.source_type, max(l.rank) AS max_rank
    FROM control.policies p
    JOIN control.classification_levels l ON l.name = p.max_level
    WHERE p.effect = 'allow' AND p.role_id IS NULL AND p.department_id IS NULL
    GROUP BY p.source_type
    """
)


async def _level_ranks(session: AsyncSession) -> dict[str, int]:
    rows = (await session.execute(_LEVELS_SQL)).all()
    return {str(r[0]): int(r[1]) for r in rows}


async def _anonymous_context(session: AsyncSession) -> AccessContext:
    level_ranks = await _level_ranks(session)
    rows = (await session.execute(_EVERYONE_GRANTS_SQL)).all()
    grants = anonymous_grants({str(r[0]): int(r[1]) for r in rows}, level_ranks)
    if grants is None:
        return deny_all(None, "anonymous")
    return AccessContext(
        user_id=None, status="anonymous", principals=frozenset({ANYONE}), grants=grants
    )


async def build_access_context(session: AsyncSession, user_id: UUID | None) -> AccessContext:
    """The access context for ``user_id`` (None = anonymous). Never raises for unknown users."""
    if user_id is None:
        ctx = await _anonymous_context(session)
        log.info("access context built", extra={"status": ctx.status, "grants": len(ctx.grants)})
        return ctx

    user = (await session.execute(_USER_SQL, {"user_id": user_id})).first()
    if user is None:
        return deny_all(user_id, "unknown")
    email = str(user[1]).strip().lower()
    status = str(user[2])
    if status == "pending":
        return deny_all(user_id, "pending")
    if status != "active":
        return deny_all(user_id, "disabled")

    group_rows = (
        await session.execute(_GROUPS_SQL, {"email": email, "max_depth": MAX_GROUP_DEPTH})
    ).all()
    principals = identity_principals(email) | group_principals(str(r[0]) for r in group_rows)

    level_ranks = await _level_ranks(session)
    grant_rows = (await session.execute(_USER_GRANTS_SQL, {"user_id": user_id})).all()
    grants = grants_from_max_ranks({str(r[0]): int(r[1]) for r in grant_rows}, level_ranks)

    log.info(
        "access context built",
        extra={
            "user_id": str(user_id),
            "groups": len(group_rows),
            "grants": len(grants),
        },
    )
    return AccessContext(
        user_id=user_id,
        status="active",
        principals=frozenset(principals),
        grants=grants,
    )
