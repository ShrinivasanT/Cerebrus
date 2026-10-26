"""Drive permissions -> stored ACL entries (plan section 4.4).

R2 (automation only tightens): whenever the mapping has to guess, it picks the narrower option.
The function is pure; the caller decides what to do when permissions cannot be listed at all
(see ``partial_acl``).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from cb_connectors.base import AclEntry, AclResult


def _norm(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip().lower()
    return value or None


def map_permission(perm: Mapping[str, Any]) -> AclEntry | None:
    """Map one Drive permission, or return None if it must not be stored."""
    if perm.get("deleted") or perm.get("pendingOwner"):
        return None
    role = str(perm.get("role") or "reader")
    ptype = perm.get("type")
    if ptype in ("user", "group"):
        email = _norm(perm.get("emailAddress"))
        if email is None:
            return None
        return AclEntry(principal_type=ptype, principal_id=email, role=role)
    # Link-only sharing (allowFileDiscovery false or missing) is not stored: narrower.
    discoverable = perm.get("allowFileDiscovery") is True
    if ptype == "domain":
        domain = _norm(perm.get("domain"))
        if domain is None or not discoverable:
            return None
        return AclEntry(principal_type="domain", principal_id=domain, role=role)
    if ptype == "anyone":
        if not discoverable:
            return None
        return AclEntry(principal_type="anyone", principal_id=None, role=role)
    return None


def map_permissions(perms: Iterable[Mapping[str, Any]]) -> AclResult:
    """Map a full permission list. Duplicate principals keep the first entry."""
    seen: set[tuple[str, str | None]] = set()
    entries: list[AclEntry] = []
    for perm in perms:
        entry = map_permission(perm)
        if entry is None:
            continue
        key = (entry.principal_type, entry.principal_id)
        if key in seen:
            continue
        seen.add(key)
        entries.append(entry)
    return AclResult(entries=entries, partial=False)


def partial_acl(crawler_email: str) -> AclResult:
    """Permissions could not be listed: only the crawling identity is known to have access."""
    return AclResult(
        entries=[
            AclEntry(principal_type="user", principal_id=crawler_email.lower(), role="reader")
        ],
        partial=True,
    )
