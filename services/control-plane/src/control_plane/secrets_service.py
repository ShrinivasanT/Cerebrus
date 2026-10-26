"""Secrets vault operations. Callers own the transaction (commit/rollback)."""

import uuid
from datetime import UTC, datetime

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from cb_common.models import Secret
from control_plane.security import EncryptedSecret, SecretsCipher


async def put_secret(
    session: AsyncSession, cipher: SecretsCipher, name: str, value: str, actor_id: uuid.UUID
) -> tuple[Secret, bool]:
    """Create or replace a secret (encrypted with aad=name). Returns (row, created)."""
    enc = cipher.encrypt(value, aad=name)
    now = datetime.now(UTC)
    row = await session.scalar(select(Secret).where(Secret.name == name))
    created = row is None
    if row is None:
        row = Secret(
            name=name,
            ciphertext=enc.ciphertext,
            nonce=enc.nonce,
            key_version=enc.key_version,
            created_by=actor_id,
            created_at=now,
            updated_at=now,
        )
        session.add(row)
    else:
        row.ciphertext = enc.ciphertext
        row.nonce = enc.nonce
        row.key_version = enc.key_version
        row.updated_at = now
    await session.flush()
    return row, created


async def get_secret_value(session: AsyncSession, cipher: SecretsCipher, name: str) -> str | None:
    """Decrypt a secret for internal use by services. NEVER expose the result via HTTP."""
    row = await session.scalar(select(Secret).where(Secret.name == name))
    if row is None:
        return None
    return cipher.decrypt(
        EncryptedSecret(row.ciphertext, row.nonce, row.key_version),
        aad=name,
    )


async def delete_secret(session: AsyncSession, name: str) -> bool:
    result = await session.execute(delete(Secret).where(Secret.name == name).returning(Secret.id))
    return result.first() is not None
