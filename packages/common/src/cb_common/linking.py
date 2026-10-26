"""One-time link codes that connect a chat account (e.g. Telegram) to a user.

The control plane generates a code and stores only ``hash_link_code(code)``; the agent hashes
what the user sends and redeems it through ``control.redeem_link_code``. Both sides must use
these functions so the hashes match. Codes are secrets: never log or audit them.
"""

import hashlib
import re
import secrets

# Crockford-style base32 without I, L, O, U: unambiguous when read off a screen.
LINK_CODE_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
LINK_CODE_LENGTH = 10  # 50 bits
LINK_CODE_TTL_MINUTES = 10
MAX_LIVE_CODES_PER_USER = 5

_SEPARATORS = re.compile(r"[\s\-]")


def generate_link_code() -> str:
    """A new random code, formatted ``XXXXX-XXXXX`` for readability."""
    raw = "".join(secrets.choice(LINK_CODE_ALPHABET) for _ in range(LINK_CODE_LENGTH))
    return f"{raw[:5]}-{raw[5:]}"


def normalize_link_code(code: str) -> str | None:
    """Upper-case and strip spaces/dashes; map look-alikes. None if it cannot be a code."""
    cleaned = _SEPARATORS.sub("", code).upper().translate(str.maketrans("ILO", "110"))
    if len(cleaned) != LINK_CODE_LENGTH or any(c not in LINK_CODE_ALPHABET for c in cleaned):
        return None
    return cleaned


def hash_link_code(code: str) -> str | None:
    """sha256 hex of the normalized code, or None if it is not a well-formed code."""
    normalized = normalize_link_code(code)
    if normalized is None:
        return None
    return hashlib.sha256(normalized.encode()).hexdigest()


__all__ = [
    "LINK_CODE_ALPHABET",
    "LINK_CODE_LENGTH",
    "LINK_CODE_TTL_MINUTES",
    "MAX_LIVE_CODES_PER_USER",
    "generate_link_code",
    "hash_link_code",
    "normalize_link_code",
]
