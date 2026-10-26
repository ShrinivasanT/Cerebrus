"""Pure helpers for the access-context builder (no database access)."""

from __future__ import annotations

from collections.abc import Iterable, Mapping

from cb_policy.context import ANYONE, Principal, SourceGrant

PUBLIC_LEVEL = "public"
# Source types governed by another type's policies. Users' own Drives (Phase 7) are Google Drive
# files, so a document policy for ``google_drive`` covers the "User Drives" source too.
POLICY_ALIASES: dict[str, tuple[str, ...]] = {"google_drive": ("google_drive_users",)}


def with_aliases(max_ranks: Mapping[str, int]) -> dict[str, int]:
    """``max_ranks`` plus each aliased source type at the best rank of the types it follows."""
    out = dict(max_ranks)
    for source_type, rank in max_ranks.items():
        for alias in POLICY_ALIASES.get(source_type, ()):
            out[alias] = max(out.get(alias, rank), rank)
    return out


def identity_principals(email: str) -> set[Principal]:
    """``user:<email>``, ``domain:<domain>`` (only for exactly one ``@``) and ANYONE."""
    email = email.strip().lower()
    principals = {Principal(type="user", id=email), ANYONE}
    if email.count("@") == 1:
        domain = email.split("@", 1)[1]
        if domain:
            principals.add(Principal(type="domain", id=domain))
    return principals


def group_principals(group_ids: Iterable[str]) -> set[Principal]:
    """One group principal per id, lower-cased."""
    return {Principal(type="group", id=g.lower()) for g in group_ids}


def levels_up_to(rank: int, level_ranks: Mapping[str, int]) -> frozenset[str]:
    """Every classification level whose rank is at or below ``rank``."""
    return frozenset(name for name, r in level_ranks.items() if r <= rank)


def grants_from_max_ranks(
    max_ranks: Mapping[str, int], level_ranks: Mapping[str, int]
) -> frozenset[SourceGrant]:
    """Per source type, a grant of all levels up to its highest matching policy rank."""
    return frozenset(
        SourceGrant(source_type=st, levels=levels_up_to(rank, level_ranks))
        for st, rank in with_aliases(max_ranks).items()
    )


def anonymous_grants(
    everyone_max_ranks: Mapping[str, int], level_ranks: Mapping[str, int]
) -> frozenset[SourceGrant] | None:
    """``{public}`` per source type whose everyone-policy reaches ``public``.

    None when the ``public`` level does not exist (the caller must deny everything).
    """
    public_rank = level_ranks.get(PUBLIC_LEVEL)
    if public_rank is None:
        return None
    return frozenset(
        SourceGrant(source_type=st, levels=frozenset({PUBLIC_LEVEL}))
        for st, rank in with_aliases(everyone_max_ranks).items()
        if rank >= public_rank
    )
