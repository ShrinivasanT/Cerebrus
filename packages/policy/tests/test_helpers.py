from cb_policy import ANYONE, Principal
from cb_policy._helpers import (
    anonymous_grants,
    grants_from_max_ranks,
    group_principals,
    identity_principals,
    levels_up_to,
)

RANKS = {"public": 0, "internal": 1, "confidential": 2, "restricted": 3}


def test_identity_principals_lowercase_and_domain() -> None:
    assert identity_principals("Ann@Example.COM") == {
        Principal(type="user", id="ann@example.com"),
        Principal(type="domain", id="example.com"),
        ANYONE,
    }


def test_no_domain_without_single_at() -> None:
    assert identity_principals("nobody") == {Principal(type="user", id="nobody"), ANYONE}
    kinds = {p.type for p in identity_principals("a@b@c.test")}
    assert "domain" not in kinds


def test_group_principals_lowercased() -> None:
    assert group_principals(["Eng@X.test"]) == {Principal(type="group", id="eng@x.test")}


def test_levels_up_to() -> None:
    assert levels_up_to(1, RANKS) == {"public", "internal"}
    assert levels_up_to(-1, RANKS) == frozenset()


def test_grants_from_max_ranks_takes_levels_per_source() -> None:
    grants = grants_from_max_ranks({"google_drive": 2, "slack": 0}, RANKS)
    by_type = {g.source_type: g.levels for g in grants}
    assert by_type["google_drive"] == {"public", "internal", "confidential"}
    assert by_type["slack"] == {"public"}


def test_anonymous_grants_need_public_rank() -> None:
    grants = anonymous_grants({"a": 0, "b": 3}, RANKS)
    assert grants is not None
    assert {g.source_type for g in grants} == {"a", "b"}
    assert all(g.levels == {"public"} for g in grants)
    assert anonymous_grants({"a": -1}, RANKS) == frozenset()


def test_anonymous_grants_without_public_level() -> None:
    assert anonymous_grants({"a": 3}, {"internal": 1}) is None


def test_drive_policies_cover_user_drives() -> None:
    grants = grants_from_max_ranks({"google_drive": 1}, RANKS)
    by_type = {g.source_type: g.levels for g in grants}
    assert by_type["google_drive_users"] == by_type["google_drive"] == {"public", "internal"}
    public = anonymous_grants({"google_drive": 0}, RANKS)
    assert public is not None
    assert {g.source_type for g in public} == {"google_drive", "google_drive_users"}
