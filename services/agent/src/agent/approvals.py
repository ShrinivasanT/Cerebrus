"""Approve / Reject button encoding (frozen in wave 0).

callback_data is ``a:<uuid>`` or ``r:<uuid>`` (38 bytes, under Telegram's 64). The id alone
grants nothing: the handler re-checks the presser, the conversation, the status and expiry.
"""

from __future__ import annotations

import uuid

from agent.ports import Decision
from cb_common.chat import Button

_PREFIX: dict[Decision, str] = {"approve": "a", "reject": "r"}
_DECISION = {v: k for k, v in _PREFIX.items()}


def encode(decision: Decision, action_id: uuid.UUID) -> str:
    return f"{_PREFIX[decision]}:{action_id}"


def decode(data: str) -> tuple[Decision, uuid.UUID] | None:
    """None for anything malformed."""
    prefix, sep, rest = data.partition(":")
    decision = _DECISION.get(prefix)
    if not sep or decision is None:
        return None
    try:
        return decision, uuid.UUID(rest)
    except ValueError:
        return None


def approval_buttons(action_id: uuid.UUID) -> list[list[Button]]:
    return [
        [
            Button(text="Approve", callback_data=encode("approve", action_id)),
            Button(text="Reject", callback_data=encode("reject", action_id)),
        ]
    ]


__all__ = ["approval_buttons", "decode", "encode"]
