from uuid import uuid4

import pytest
from pydantic import ValidationError

from cb_policy import ANYONE, AccessContext, Principal, SourceGrant, deny_all


def make() -> AccessContext:
    return AccessContext(
        user_id=uuid4(),
        status="active",
        principals=frozenset({Principal(type="user", id="u@x.test"), ANYONE}),
        grants=frozenset({SourceGrant(source_type="google_drive", levels=frozenset({"public"}))}),
    )


def test_immutable() -> None:
    ctx = make()
    with pytest.raises(ValidationError):
        ctx.status = "disabled"  # type: ignore[misc]


def test_hashable_and_equal() -> None:
    p = Principal(type="group", id="g")
    assert hash(p) == hash(Principal(type="group", id="g"))
    ctx = make()
    assert hash(ctx) == hash(ctx.model_copy())


def test_keys_match_sql_encoding() -> None:
    ctx = make()
    assert ctx.principal_keys() == ["anyone:", "user:u@x.test"]
    assert ctx.grant_keys() == ["google_drive:public"]
    assert not ctx.is_empty


def test_deny_all_is_empty() -> None:
    ctx = deny_all(None, "disabled")
    assert ctx.is_empty and ctx.principal_keys() == [] and ctx.grant_keys() == []
    no_levels = make().model_copy(
        update={"grants": frozenset({SourceGrant(source_type="x", levels=frozenset())})}
    )
    assert no_levels.is_empty
