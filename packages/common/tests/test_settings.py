import pytest

from cb_common.settings import CommonSettings, SettingsError, load_settings


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("APP_ENV", "LOG_LEVEL", "DATABASE_URL", "RABBITMQ_URL", "LITELLM_URL"):
        monkeypatch.delenv(name, raising=False)


def test_missing_vars_are_named(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(SettingsError) as info:
        load_settings(CommonSettings)
    msg = str(info.value)
    assert "Missing required environment variable(s)" in msg
    assert "DATABASE_URL" in msg
    assert "RABBITMQ_URL" in msg


def test_only_missing_one_is_named(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://u:secretpw@h/db")
    with pytest.raises(SettingsError) as info:
        load_settings(CommonSettings)
    assert "RABBITMQ_URL" in str(info.value)
    assert "DATABASE_URL" not in str(info.value)
    assert "secretpw" not in str(info.value)


def test_invalid_value_named_without_value(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "x")
    monkeypatch.setenv("RABBITMQ_URL", "y")
    monkeypatch.setenv("APP_ENV", "bogus-secret-value")
    with pytest.raises(SettingsError) as info:
        load_settings(CommonSettings)
    assert "APP_ENV" in str(info.value)
    assert "bogus-secret-value" not in str(info.value)


def test_loads_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://u:p@h/db")
    monkeypatch.setenv("RABBITMQ_URL", "amqp://u:p@h/")
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("UNRELATED_VAR", "ignored")
    s = load_settings(CommonSettings)
    assert s.database_url.endswith("/db")
    assert s.app_env == "test"
    assert s.log_level == "INFO"
    assert s.litellm_url == "http://llm-gateway:4000"


def test_subclass_extra_field(monkeypatch: pytest.MonkeyPatch) -> None:
    class Svc(CommonSettings):
        jwt_secret: str

    monkeypatch.setenv("DATABASE_URL", "a")
    monkeypatch.setenv("RABBITMQ_URL", "b")
    with pytest.raises(SettingsError, match="JWT_SECRET"):
        load_settings(Svc)
