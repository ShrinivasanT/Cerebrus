"""Settings views, env fallbacks and the secrets guard, without a database."""

from typing import Any

import pytest

from cb_common import config_keys
from control_plane.config_service import _Stored, _view
from control_plane.settings import ControlPlaneSettings


def _view_of(
    key: str, stored: _Stored | None = None, settings: ControlPlaneSettings | None = None
) -> dict[str, Any]:
    return _view(config_keys.get(key), stored, settings).model_dump()


def test_stored_plain_setting_shows_its_value(unit_settings: ControlPlaneSettings) -> None:
    stored = _Stored("openai/gpt-4o", None, None)
    view = _view_of("llm.default_chat_model", stored, unit_settings)
    assert view["source"] == "db" and view["value"] == "openai/gpt-4o"
    assert view["is_set"] and view["hint"] is None


def test_stored_secret_is_masked(unit_settings: ControlPlaneSettings) -> None:
    key = "sk-" + "a" * 30 + "wxyz"
    view = _view_of("llm.openai_api_key", _Stored(key, None, None), unit_settings)
    assert view["source"] == "db" and view["value"] is None
    assert view["is_set"] and view["hint"] == "…wxyz"
    assert key not in str(view)


def test_short_secret_hint_is_just_set(unit_settings: ControlPlaneSettings) -> None:
    view = _view_of("llm.openai_api_key", _Stored("short", None, None), unit_settings)
    assert view["hint"] == "set"


def test_json_secret_never_shows_a_tail(unit_settings: ControlPlaneSettings) -> None:
    stored = _Stored({"refresh_token": "abcdefghijklmnop"}, None, None)
    view = _view_of("drive.oauth_token_json", stored, unit_settings)
    assert view["value"] is None and view["hint"] == "set"


def test_unreadable_secret_is_set_without_hint(unit_settings: ControlPlaneSettings) -> None:
    view = _view_of("llm.openai_api_key", _Stored(None, None, None, readable=False), unit_settings)
    assert view["is_set"] and view["hint"] is None and view["value"] is None


def test_env_fallback_of_a_secret_has_no_hint(
    unit_settings: ControlPlaneSettings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-env-secret-value-1234")
    view = _view_of("llm.openai_api_key", None, unit_settings)
    assert view["source"] == "env" and view["is_set"] is True
    assert view["value"] is None and view["hint"] is None


def test_env_fallback_of_a_plain_setting_shows_the_value(
    unit_settings: ControlPlaneSettings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DEFAULT_CHAT_MODEL", "anthropic/claude-x")
    view = _view_of("llm.default_chat_model", None, unit_settings)
    assert view["source"] == "env" and view["value"] == "anthropic/claude-x"


def test_default_and_unset(
    unit_settings: ControlPlaneSettings, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("TELEGRAM_MODE", "OPENAI_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    mode = _view_of("telegram.mode", None, unit_settings)
    assert mode["source"] == "default" and mode["value"] == "fake" and mode["is_set"]
    key = _view_of("llm.openai_api_key", None, unit_settings)
    assert key["source"] == "unset" and key["is_set"] is False and key["value"] is None


def test_control_plane_keys_fall_back_to_the_parsed_settings(
    unit_settings: ControlPlaneSettings,
) -> None:
    cfg = unit_settings.model_copy(
        update={"oidc_client_id": "cid", "signup_allowed_domains": "a.example, b.example"}
    )
    assert _view_of("oidc.client_id", None, cfg)["value"] == "cid"
    assert _view_of("oidc.workspace_domain", None, cfg)["value"] == "corp.test"
    assert _view_of("signup.allowed_domains", None, cfg)["value"] == ["a.example", "b.example"]


def test_signup_flag_follows_the_settings_object(
    unit_settings: ControlPlaneSettings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("SIGNUP_PASSWORD_ENABLED", raising=False)
    assert _view_of("signup.password_enabled", None, unit_settings)["source"] == "default"
    off = unit_settings.model_copy(update={"signup_password_enabled": False})
    view = _view_of("signup.password_enabled", None, off)
    assert view["source"] == "env" and view["value"] is False


def test_every_registry_key_has_a_view(unit_settings: ControlPlaneSettings) -> None:
    for spec in config_keys.REGISTRY:
        view = _view(spec, None, unit_settings)
        assert view.key == spec.key and view.secret == spec.secret
        if spec.secret:
            assert view.value is None
