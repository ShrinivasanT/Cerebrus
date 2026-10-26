import pytest

from cb_common.config_client import ConfigApplyError
from cb_common.remote_config import ConfigSnapshot
from cb_common.settings import SettingsError
from channel_gateway.settings import check_telegram, effective_settings, load_gateway_settings
from channel_gateway.testing import make_settings


def test_fake_mode_needs_nothing() -> None:
    s = make_settings()
    assert s.telegram_mode == "fake"
    assert s.telegram_poll_timeout == 25


def test_token_not_in_repr() -> None:
    s = make_settings(telegram_mode="polling", telegram_bot_token="123:SECRET-TOKEN")
    assert "SECRET-TOKEN" not in repr(s)
    assert "SECRET-TOKEN" not in str(s)


def test_incomplete_mode_is_accepted_and_checked_on_apply() -> None:
    # A bad env no longer stops the service: the gateway falls back to off and reports a code.
    assert make_settings(telegram_mode="polling").telegram_bot_token is None
    assert (
        make_settings(telegram_mode="polling", telegram_bot_token="  ").telegram_bot_token is None
    )
    assert make_settings(telegram_mode="off").telegram_mode == "off"


def code_of(**kw: object) -> str | None:
    try:
        check_telegram(make_settings(**kw))
    except ConfigApplyError as exc:
        return exc.error_code
    return None


def test_check_telegram_codes() -> None:
    assert code_of() is None
    assert code_of(telegram_mode="off") is None
    assert code_of(telegram_mode="polling") == "telegram_token_missing"
    assert code_of(telegram_mode="polling", telegram_bot_token="t") is None
    base = {"telegram_mode": "webhook", "telegram_bot_token": "t"}
    assert code_of(**base, telegram_webhook_secret="s") == "telegram_webhook_url_missing"
    assert (
        code_of(**base, telegram_webhook_secret="s", event_receiver_public_url="http://x.io")
        == "telegram_webhook_url_missing"
    )
    assert (
        code_of(**base, event_receiver_public_url="https://x.io")
        == "telegram_webhook_secret_missing"
    )
    assert code_of(telegram_mode="webhook", event_receiver_public_url="https://x.io") == (
        "telegram_token_missing"
    )
    ok = make_settings(
        **base, telegram_webhook_secret="s", event_receiver_public_url="https://x.example/"
    )
    check_telegram(ok)
    assert ok.webhook_url == "https://x.example/webhooks/telegram"


def test_effective_settings_overrides_env() -> None:
    base = make_settings(telegram_mode="fake", telegram_bot_token="env-token")
    snap = ConfigSnapshot(
        revision=3,
        values={
            "telegram.mode": "polling",
            "telegram.bot_token": "db-token",
            "telegram.webhook_secret": "  ",
            "telegram.public_url": None,
        },
    )
    eff = effective_settings(base, snap)
    assert eff.telegram_mode == "polling"
    assert eff.telegram_bot_token is not None
    assert eff.telegram_bot_token.get_secret_value() == "db-token"
    assert eff.telegram_webhook_secret is None and eff.event_receiver_public_url is None
    assert eff.rabbitmq_url == base.rabbitmq_url
    assert "db-token" not in repr(eff)
    assert effective_settings(base, ConfigSnapshot(revision=1, values={})).telegram_mode == "off"


def test_loader_reads_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RABBITMQ_URL", "amqp://u:pw@h/")
    monkeypatch.setenv("TELEGRAM_MODE", "off")
    assert load_gateway_settings().telegram_mode == "off"
    monkeypatch.setenv("TELEGRAM_MODE", "bogus")
    with pytest.raises(SettingsError) as info:
        load_gateway_settings()
    assert "TELEGRAM_MODE" in str(info.value)
    assert "pw" not in str(info.value)


def test_loader_missing_rabbit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("RABBITMQ_URL", raising=False)
    with pytest.raises(SettingsError, match="RABBITMQ_URL"):
        load_gateway_settings()
