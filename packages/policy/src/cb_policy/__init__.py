"""Policy Module: builds each request's access context.

Access rules this module enforces (cite by id):

R1. Access requires both the source ACL and the admin policy to allow it.
R2. Automation can only tighten access. Widening it needs an explicit admin rule.
R3. Filtering happens before retrieval, so restricted data never enters the LLM context.
R4. Tools act with the user's own OAuth credentials, never a shared account.
R5. The system never reveals that restricted content exists.
"""

from cb_policy.builder import MAX_GROUP_DEPTH, build_access_context
from cb_policy.context import (
    ANYONE,
    AccessContext,
    ContextStatus,
    Principal,
    PrincipalType,
    SourceGrant,
    deny_all,
)

__all__ = [
    "ANYONE",
    "MAX_GROUP_DEPTH",
    "AccessContext",
    "ContextStatus",
    "Principal",
    "PrincipalType",
    "SourceGrant",
    "build_access_context",
    "deny_all",
]
