"""Append-only audit trail.

``record_audit`` adds an ``AuditLog`` row to the caller's session, so it commits or rolls back
with the surrounding transaction. It scrubs metadata keys that look sensitive as a safety net,
but callers must still never pass secrets, passwords, tokens or ciphertext in the first place.
"""

import json
import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from cb_common.models import AuditLog

SENSITIVE_KEY_PARTS = (
    "password",
    "passwd",
    "secret",
    "token",
    "key",
    "value",
    "ciphertext",
    "nonce",
    "credential",
    "authorization",
    "cookie",
)


def _is_sensitive(key: object) -> bool:
    lowered = str(key).lower()
    return any(part in lowered for part in SENSITIVE_KEY_PARTS)


def scrub_metadata(data: Any) -> Any:
    """Return a copy of ``data`` with sensitive-looking dict keys removed (recursively)."""
    if isinstance(data, dict):
        return {str(k): scrub_metadata(v) for k, v in data.items() if not _is_sensitive(k)}
    if isinstance(data, list | tuple | set):
        return [scrub_metadata(v) for v in data]
    return data


async def record_audit(
    session: AsyncSession,
    *,
    actor_id: uuid.UUID | None,
    action: str,
    target_type: str | None = None,
    target_id: str | uuid.UUID | None = None,
    metadata: dict[str, Any] | None = None,
) -> None:
    clean = scrub_metadata(metadata or {})
    # Round-trip through JSON so UUIDs, datetimes etc. become plain JSONB-safe values.
    meta = json.loads(json.dumps(clean, default=str))
    session.add(
        AuditLog(
            actor_user_id=actor_id,
            action=action,
            target_type=target_type,
            target_id=str(target_id) if target_id is not None else None,
            meta=meta,
        )
    )
