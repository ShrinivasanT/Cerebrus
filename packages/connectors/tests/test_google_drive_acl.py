"""ACL mapping table (plan section 4.4), one case per row."""

from typing import Any

import pytest

from cb_connectors.base import AclEntry
from cb_connectors.google_drive.acl import map_permission, map_permissions, partial_acl


def entry(t: str, pid: str | None, role: str = "reader") -> AclEntry:
    return AclEntry(principal_type=t, principal_id=pid, role=role)  # type: ignore[arg-type]


CASES: list[tuple[str, dict[str, Any], AclEntry | None]] = [
    (
        "user lower-cased",
        {"type": "user", "emailAddress": "Ann@Demo.Test", "role": "writer"},
        entry("user", "ann@demo.test", "writer"),
    ),
    (
        "group lower-cased",
        {"type": "group", "emailAddress": "Eng@Demo.Test", "role": "reader"},
        entry("group", "eng@demo.test"),
    ),
    ("user without email", {"type": "user", "role": "reader"}, None),
    (
        "domain discoverable",
        {"type": "domain", "domain": "Demo.Test", "allowFileDiscovery": True, "role": "reader"},
        entry("domain", "demo.test"),
    ),
    (
        "domain link-only",
        {"type": "domain", "domain": "demo.test", "allowFileDiscovery": False},
        None,
    ),
    ("domain discovery unknown", {"type": "domain", "domain": "demo.test"}, None),
    ("domain without domain", {"type": "domain", "allowFileDiscovery": True}, None),
    (
        "anyone discoverable",
        {"type": "anyone", "allowFileDiscovery": True, "role": "commenter"},
        entry("anyone", None, "commenter"),
    ),
    ("anyone link-only", {"type": "anyone", "allowFileDiscovery": False}, None),
    ("anyone discovery unknown", {"type": "anyone"}, None),
    ("deleted user", {"type": "user", "emailAddress": "a@b.c", "deleted": True}, None),
    ("pending owner", {"type": "user", "emailAddress": "a@b.c", "pendingOwner": True}, None),
    ("unknown type", {"type": "mystery", "emailAddress": "a@b.c"}, None),
    (
        "owner role",
        {"type": "user", "emailAddress": "o@b.c", "role": "owner"},
        entry("user", "o@b.c", "owner"),
    ),
    ("missing role defaults", {"type": "user", "emailAddress": "o@b.c"}, entry("user", "o@b.c")),
]


@pytest.mark.parametrize(("name", "perm", "expected"), CASES, ids=[c[0] for c in CASES])
def test_mapping_table(name: str, perm: dict[str, Any], expected: AclEntry | None) -> None:
    assert map_permission(perm) == expected


def test_list_mapping_drops_and_dedupes() -> None:
    result = map_permissions(
        [
            {"type": "user", "emailAddress": "A@x.test", "role": "owner"},
            {"type": "user", "emailAddress": "a@x.test", "role": "reader"},
            {"type": "anyone", "allowFileDiscovery": False},
            {"type": "domain", "domain": "x.test", "allowFileDiscovery": True},
        ]
    )
    assert not result.partial
    assert [(e.principal_type, e.principal_id, e.role) for e in result.entries] == [
        ("user", "a@x.test", "owner"),
        ("domain", "x.test", "reader"),
    ]


def test_partial_acl_is_crawler_only() -> None:
    result = partial_acl("Crawler@Demo.Test")
    assert result.partial
    assert result.entries == [entry("user", "crawler@demo.test")]
