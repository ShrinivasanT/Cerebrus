"""apply_access_context validation, the empty-context short circuit and search-as parsing."""

from unittest.mock import AsyncMock, MagicMock

import pytest

from brain import cli
from brain.access import apply_access_context, secure_search
from brain.access.context import _validated
from cb_policy import ANYONE, AccessContext, Principal, SourceGrant, deny_all


def ctx_with(principal: Principal, level_key: str = "internal") -> AccessContext:
    return AccessContext(
        user_id=None,
        status="active",
        principals=frozenset({principal, ANYONE}),
        grants=frozenset({SourceGrant(source_type="fake", levels=frozenset({level_key}))}),
    )


@pytest.mark.parametrize("bad", ["user:a,b", "user:café", "user:a\nb", "user:a\x00b"])
def test_invalid_keys_are_rejected_without_echoing_them(bad: str) -> None:
    with pytest.raises(ValueError) as exc:
        _validated(["user:ok", bad])
    assert bad not in str(exc.value)


def test_valid_keys_are_comma_joined() -> None:
    assert _validated(["anyone:", "user:a@b.test"]) == "anyone:,user:a@b.test"
    assert _validated([]) == ""


async def test_apply_rejects_a_bad_principal_before_touching_the_db() -> None:
    session = MagicMock()
    session.execute = AsyncMock()
    with pytest.raises(ValueError):
        await apply_access_context(session, ctx_with(Principal(type="user", id="a,b")))
    session.execute.assert_not_called()


async def test_apply_sets_both_settings() -> None:
    session = MagicMock()
    session.execute = AsyncMock()
    await apply_access_context(session, ctx_with(Principal(type="user", id="a@b.test")))
    params = session.execute.await_args.args[1]
    assert params == {"p": "anyone:,user:a@b.test", "g": "fake:internal"}


async def test_empty_context_and_blank_query_make_no_db_call() -> None:
    session = MagicMock()
    session.execute = AsyncMock()
    embedder = MagicMock()
    embedder.embed = AsyncMock()
    assert await secure_search(session, embedder, deny_all(None), "robot") == []
    full = ctx_with(Principal(type="user", id="a@b.test"))
    assert await secure_search(session, embedder, full, "   ") == []
    session.execute.assert_not_called()
    embedder.embed.assert_not_called()


def test_search_as_parsing() -> None:
    p = cli.build_parser()
    args = p.parse_args(["search-as", "alice@demo.test", "robot arm", "--limit", "3"])
    assert (args.command, args.who, args.query, args.limit) == (
        "search-as",
        "alice@demo.test",
        "robot arm",
        3,
    )
    args = p.parse_args(["search-as", "anonymous", "q"])
    assert (args.who, args.limit) == ("anonymous", 8)
    for argv in (["search-as"], ["search-as", "alice@demo.test"]):
        with pytest.raises(SystemExit):
            p.parse_args(argv)


def test_search_as_requires_the_database_url(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from brain.settings import BrainSettings

    s = BrainSettings(
        database_url="postgresql+asyncpg://x:y@h/db",
        rabbitmq_url="amqp://x:y@h/",
        minio_root_user="u",
        minio_root_password="p",  # type: ignore[arg-type]
    )
    monkeypatch.setattr(cli, "load_brain_settings", lambda: s)
    monkeypatch.setattr(cli, "configure_cli_logging", lambda level: None)
    monkeypatch.delenv("BRAIN_SEARCH_DATABASE_URL", raising=False)
    code = cli.main(["search-as", "anonymous", "q"])
    out = capsys.readouterr()
    assert code == 1
    assert out.out == ""
    assert "BRAIN_SEARCH_DATABASE_URL" in out.err
