"""Access context types: who a request acts as, and what it may read.

A context is computed once per request by ``build_access_context`` and is the only input search
filters on. It is frozen, so nothing downstream can widen it (R2).
"""

from __future__ import annotations

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict

PrincipalType = Literal["user", "group", "domain", "anyone"]
ContextStatus = Literal["active", "pending", "disabled", "unknown", "anonymous"]


class Principal(BaseModel):
    """Someone or something an ACL entry can grant access to. ``anyone`` has id ""."""

    model_config = ConfigDict(frozen=True)

    type: PrincipalType
    id: str

    def key(self) -> str:
        """``type:id``, matching ``brain.document_acl`` (principal_type || ':' || principal_id)."""
        return f"{self.type}:{self.id}"


ANYONE = Principal(type="anyone", id="")


class SourceGrant(BaseModel):
    """Classification levels a context may read from one source type (admin policy, R1)."""

    model_config = ConfigDict(frozen=True)

    source_type: str
    levels: frozenset[str]

    def level_keys(self) -> set[str]:
        return {f"{self.source_type}:{level}" for level in self.levels}


class AccessContext(BaseModel):
    """Everything search and tools filter by, computed once per request."""

    model_config = ConfigDict(frozen=True)

    user_id: UUID | None  # None = anonymous (unlinked channel user)
    status: ContextStatus
    principals: frozenset[Principal]
    grants: frozenset[SourceGrant]
    allowed_tools: frozenset[str] = frozenset()  # TODO(phase-5)

    @property
    def is_empty(self) -> bool:
        """True when nothing can be visible (no principals or no grants)."""
        return not self.principals or not any(g.levels for g in self.grants)

    def principal_keys(self) -> list[str]:
        return sorted(p.key() for p in self.principals)

    def grant_keys(self) -> list[str]:
        return sorted(k for g in self.grants for k in g.level_keys())


def deny_all(user_id: UUID | None, status: ContextStatus = "unknown") -> AccessContext:
    """A context that can see nothing (unknown, pending or disabled users)."""
    return AccessContext(user_id=user_id, status=status, principals=frozenset(), grants=frozenset())
