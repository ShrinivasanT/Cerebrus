"""SQL adapters for the agent's ports. All SQL lives here.

The ``agent_service`` role can SELECT control.users(id, email, status, name), control.identities,
role and department names and memberships (for the user's own profile),
EXECUTE the link functions and ``control.record_tool_audit``, and SELECT/INSERT/DELETE on agent.*.
UPDATE is limited to ``pending_actions(status, decided_at, arguments)``.
"""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Literal, Protocol

from sqlalchemy import delete, func, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from agent.ports import (
    Decision,
    HistoryTurn,
    LinkedUser,
    PendingAction,
    RedeemResult,
    ToolAccess,
    ToolCall,
    UserProfile,
)
from cb_common.models.agent import (
    ConversationTurn,
    LinkAttempt,
    ProcessedMessage,
)
from cb_common.models.agent import PendingAction as PendingActionRow
from cb_common.models.control import (
    Department,
    Identity,
    Role,
    User,
    UserDepartment,
    UserRole,
)


def external_hash(channel: str, external_id: str) -> str:
    """Stable, non-reversible handle for a channel account (link_attempts and logs)."""
    return hashlib.sha256(f"{channel}:{external_id}".encode()).hexdigest()


class DedupeStore(Protocol):
    async def claim(self, dedupe_key: str) -> bool:
        """True if this is the first time the key is seen (and records it)."""
        ...


class SqlDedupeStore:
    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def claim(self, dedupe_key: str) -> bool:
        stmt = (
            pg_insert(ProcessedMessage)
            .values(dedupe_key=dedupe_key)
            .on_conflict_do_nothing(index_elements=[ProcessedMessage.dedupe_key])
            .returning(ProcessedMessage.dedupe_key)
        )
        return (await self._s.execute(stmt)).scalar_one_or_none() is not None


class SqlIdentityStore:
    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def resolve(self, channel: str, external_id: str) -> LinkedUser | None:
        stmt = (
            select(User.id, User.email, User.status)
            .join(Identity, Identity.user_id == User.id)
            .where(Identity.provider == channel, Identity.external_id == external_id)
        )
        row = (await self._s.execute(stmt)).first()
        if row is None:
            return None
        return LinkedUser(user_id=row.id, email=str(row.email), status=row.status)

    async def redeem(
        self, channel: str, external_id: str, code_hash: str
    ) -> tuple[RedeemResult, uuid.UUID | None]:
        row = (
            await self._s.execute(
                text("SELECT result, linked_user_id FROM control.redeem_link_code(:h, :c, :e)"),
                {"h": code_hash, "c": channel, "e": external_id},
            )
        ).first()
        if row is None:
            return RedeemResult.INVALID, None
        try:
            result = RedeemResult(row.result)
        except ValueError:
            return RedeemResult.INVALID, None
        return result, row.linked_user_id

    async def unlink(self, channel: str, external_id: str) -> bool:
        value = (
            await self._s.execute(
                text("SELECT control.unlink_identity(:c, :e)"),
                {"c": channel, "e": external_id},
            )
        ).scalar_one()
        return bool(value)

    async def failed_link_attempts(self, channel: str, external_id: str, since: datetime) -> int:
        stmt = (
            select(func.count())
            .select_from(LinkAttempt)
            .where(
                LinkAttempt.channel == channel,
                LinkAttempt.external_hash == external_hash(channel, external_id),
                LinkAttempt.attempted_at >= since,
            )
        )
        return int((await self._s.execute(stmt)).scalar_one())

    async def record_failed_link_attempt(self, channel: str, external_id: str) -> None:
        await self._s.execute(
            pg_insert(LinkAttempt).values(
                channel=channel, external_hash=external_hash(channel, external_id)
            )
        )


class SqlProfileStore:
    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def profile(self, user_id: uuid.UUID) -> UserProfile | None:
        # A savepoint: a failure (say, grants not migrated yet) must not abort the message's
        # transaction, which the caller carries on with.
        async with self._s.begin_nested():
            return await self._profile(user_id)

    async def _profile(self, user_id: uuid.UUID) -> UserProfile | None:
        row = (
            await self._s.execute(select(User.email, User.name).where(User.id == user_id))
        ).first()
        if row is None:
            return None
        roles = await self._s.scalars(
            select(Role.name)
            .join(UserRole, UserRole.role_id == Role.id)
            .where(UserRole.user_id == user_id)
            .order_by(Role.name)
        )
        departments = await self._s.scalars(
            select(Department.name)
            .join(UserDepartment, UserDepartment.department_id == Department.id)
            .where(UserDepartment.user_id == user_id)
            .order_by(Department.name)
        )
        return UserProfile(
            email=str(row.email),
            name=row.name or None,
            roles=list(roles),
            departments=list(departments),
        )


class SqlMemoryStore:
    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def load(
        self,
        channel: str,
        conversation_ref: str,
        user_id: uuid.UUID | None,
        *,
        limit: int,
        since: datetime,
    ) -> list[HistoryTurn]:
        if limit <= 0:
            return []
        owner = (
            ConversationTurn.user_id.is_(None)
            if user_id is None
            else ConversationTurn.user_id == user_id
        )
        stmt = (
            select(
                ConversationTurn.role,
                ConversationTurn.text,
                ConversationTurn.cited_chunk_ids,
                ConversationTurn.created_at,
            )
            .where(
                ConversationTurn.channel == channel,
                ConversationTurn.conversation_ref == conversation_ref,
                owner,
                ConversationTurn.created_at >= since,
            )
            .order_by(ConversationTurn.created_at.desc())
            .limit(limit)
        )
        rows = (await self._s.execute(stmt)).all()
        return [
            HistoryTurn(
                role=r.role,
                text=r.text,
                cited_chunk_ids=list(r.cited_chunk_ids or []),
                created_at=r.created_at,
            )
            for r in reversed(rows)
        ]

    async def append(
        self,
        channel: str,
        conversation_ref: str,
        user_id: uuid.UUID | None,
        turns: Sequence[HistoryTurn],
    ) -> None:
        if not turns:
            return
        # Explicit, strictly increasing timestamps: now() is constant within a transaction and
        # would make the order of a user/assistant pair ambiguous.
        base = datetime.now(UTC)
        rows = [
            {
                "channel": channel,
                "conversation_ref": conversation_ref,
                "user_id": user_id,
                "role": t.role,
                "text": t.text,
                "cited_chunk_ids": list(t.cited_chunk_ids),
                "created_at": base + timedelta(microseconds=i),
            }
            for i, t in enumerate(turns)
        ]
        await self._s.execute(pg_insert(ConversationTurn), rows)

    async def clear(self, channel: str, conversation_ref: str) -> None:
        await self._s.execute(
            delete(ConversationTurn).where(
                ConversationTurn.channel == channel,
                ConversationTurn.conversation_ref == conversation_ref,
            )
        )


class SqlPendingActionStore:
    """agent.pending_actions. ``claim`` is the at-most-once gate: one atomic UPDATE."""

    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def create(
        self,
        *,
        user_id: uuid.UUID,
        channel: str,
        conversation_ref: str,
        toolkit: str,
        call: ToolCall,
        expires_at: datetime,
    ) -> PendingAction:
        stmt = (
            pg_insert(PendingActionRow)
            .values(
                user_id=user_id,
                channel=channel,
                conversation_ref=conversation_ref,
                toolkit=toolkit,
                tool_slug=call.slug,
                arguments=call.arguments,
                status="pending",
                expires_at=expires_at,
            )
            .returning(PendingActionRow.id)
        )
        action_id = (await self._s.execute(stmt)).scalar_one()
        return PendingAction(
            id=action_id,
            user_id=user_id,
            channel=channel,
            conversation_ref=conversation_ref,
            toolkit=toolkit,
            call=call,
            status="pending",
            expires_at=expires_at,
        )

    async def claim(
        self,
        action_id: uuid.UUID,
        *,
        user_id: uuid.UUID,
        channel: str,
        conversation_ref: str,
        decision: Decision,
    ) -> PendingAction | None:
        values: dict[str, object] = {
            "status": "executing" if decision == "approve" else "rejected",
            "decided_at": func.now(),
        }
        if decision == "reject":
            values["arguments"] = {}
        stmt = (
            update(PendingActionRow)
            .where(
                PendingActionRow.id == action_id,
                PendingActionRow.user_id == user_id,
                PendingActionRow.channel == channel,
                PendingActionRow.conversation_ref == conversation_ref,
                PendingActionRow.status == "pending",
                PendingActionRow.expires_at > func.now(),
            )
            .values(**values)
            .returning(
                PendingActionRow.id,
                PendingActionRow.toolkit,
                PendingActionRow.tool_slug,
                PendingActionRow.arguments,
                PendingActionRow.status,
                PendingActionRow.expires_at,
            )
        )
        row = (await self._s.execute(stmt)).first()
        if row is None:
            return None
        status: Literal["executing", "rejected"] = (
            "executing" if row.status == "executing" else "rejected"
        )
        return PendingAction(
            id=row.id,
            user_id=user_id,
            channel=channel,
            conversation_ref=conversation_ref,
            toolkit=row.toolkit,
            call=ToolCall(slug=row.tool_slug, arguments=dict(row.arguments or {})),
            status=status,
            expires_at=row.expires_at,
        )

    async def finish(self, action_id: uuid.UUID, *, ok: bool) -> None:
        await self._s.execute(
            update(PendingActionRow)
            .where(PendingActionRow.id == action_id, PendingActionRow.status == "executing")
            .values(status="executed" if ok else "failed", arguments={})
        )


class SqlToolAccessStore:
    """Tool policies, read only through the SECURITY DEFINER function user_toolkit_access."""

    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def toolkit_access(self, user_id: uuid.UUID) -> dict[str, ToolAccess]:
        rows = (
            await self._s.execute(
                text("SELECT toolkit, access FROM control.user_toolkit_access(:u)"),
                {"u": user_id},
            )
        ).all()
        out: dict[str, ToolAccess] = {}
        for row in rows:
            # Anything unexpected fails closed.
            out[str(row.toolkit)] = row.access if row.access in ("read", "write") else "none"
        return out


class SqlAuditStore:
    """control.record_tool_audit: tool actions only, never arguments or results."""

    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def record_tool(
        self,
        user_id: uuid.UUID,
        action: Literal[
            "tool.propose",
            "tool.approve",
            "tool.reject",
            "tool.execute",
            "tool.connect",
            "tool.disconnect",
        ],
        *,
        toolkit: str,
        slug: str | None = None,
        pending_id: uuid.UUID | None = None,
        ok: bool | None = None,
    ) -> None:
        await self._s.execute(
            text("SELECT control.record_tool_audit(:u, :a, :t, :s, :p, :o)"),
            {"u": user_id, "a": action, "t": toolkit, "s": slug, "p": pending_id, "o": ok},
        )


EXECUTING_STUCK_AFTER = timedelta(hours=1)
DECIDED_RETENTION = timedelta(days=7)


async def purge_pending_actions(session: AsyncSession, *, now: datetime) -> tuple[int, int, int]:
    """Expire stale pending actions, fail stuck executing ones (both lose their arguments), and
    delete decided rows past retention. Returns (expired, failed, deleted)."""
    expired = await session.execute(
        update(PendingActionRow)
        .where(PendingActionRow.status == "pending", PendingActionRow.expires_at <= now)
        .values(status="expired", arguments={}, decided_at=now)
    )
    failed = await session.execute(
        update(PendingActionRow)
        .where(
            PendingActionRow.status == "executing",
            PendingActionRow.decided_at < now - EXECUTING_STUCK_AFTER,
        )
        .values(status="failed", arguments={})
    )
    deleted = await session.execute(
        delete(PendingActionRow).where(
            PendingActionRow.status.in_(["executed", "failed", "rejected", "expired"]),
            func.coalesce(PendingActionRow.decided_at, PendingActionRow.created_at)
            < now - DECIDED_RETENTION,
        )
    )
    return (
        int(expired.rowcount or 0),  # type: ignore[attr-defined]
        int(failed.rowcount or 0),  # type: ignore[attr-defined]
        int(deleted.rowcount or 0),  # type: ignore[attr-defined]
    )


async def purge_old(
    session: AsyncSession, *, processed_before: datetime, turns_before: datetime
) -> tuple[int, int]:
    """Delete old dedupe keys, expired turns and stale link attempts. Returns (keys, turns)."""
    keys = await session.execute(
        delete(ProcessedMessage).where(ProcessedMessage.created_at < processed_before)
    )
    turns = await session.execute(
        delete(ConversationTurn).where(ConversationTurn.created_at < turns_before)
    )
    await session.execute(delete(LinkAttempt).where(LinkAttempt.attempted_at < processed_before))
    return int(keys.rowcount or 0), int(turns.rowcount or 0)  # type: ignore[attr-defined]
