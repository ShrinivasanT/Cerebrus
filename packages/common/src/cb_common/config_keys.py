"""Runtime settings an admin can change in the dashboard (Phase 6). Frozen in wave 0.

One registry for both sides: the control plane validates and stores values (non-secrets in
control.settings, secrets in the vault as ``config.<key>``) and serves each service only its own
keys; services resolve each key as DB value → env fallback → default. Values are user/admin
data: never log them, only key names.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

ValueType = Literal["str", "bool", "int", "enum", "list", "json"]

LLM_GATEWAY = "llm-gateway"
CHANNEL_GATEWAY = "channel-gateway"
EVENT_RECEIVER = "event-receiver"
AGENT = "agent"
BRAIN = "brain"  # brain-worker and brain-scheduler (one token, same keys)
CONTROL_PLANE = "control-plane"  # reads its own DB, never polls
SERVICES: tuple[str, ...] = (LLM_GATEWAY, CHANNEL_GATEWAY, EVENT_RECEIVER, AGENT, BRAIN)
# Env var holding each polling service's token (control plane holds all of them).
TOKEN_ENV: dict[str, str] = {
    LLM_GATEWAY: "CONFIG_TOKEN_LLM_GATEWAY",
    CHANNEL_GATEWAY: "CONFIG_TOKEN_CHANNEL_GATEWAY",
    EVENT_RECEIVER: "CONFIG_TOKEN_EVENT_RECEIVER",
    AGENT: "CONFIG_TOKEN_AGENT",
    BRAIN: "CONFIG_TOKEN_BRAIN",
}
SECRET_PREFIX = "config."
GROUPS = ("llm", "telegram", "agent", "composio", "drive", "oidc", "signup", "providers")

_MODEL = re.compile(r"^[a-z0-9_-]+/[A-Za-z0-9._:/-]{1,200}$")
_HTTPS = re.compile(r"^https://[^\s/]+(/\S*)?$")
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_DOMAIN = re.compile(r"^[a-z0-9-]+(\.[a-z0-9-]+)+$")


class ConfigValueError(ValueError):
    """Invalid value. The message names the key and the rule, never the value."""


@dataclass(frozen=True)
class ConfigKey:
    key: str
    group: str
    type: ValueType
    services: tuple[str, ...]
    label: str
    help: str = ""
    env: str | None = None  # env fallback on the consuming service
    secret: bool = False  # stored in the vault; admin APIs return only "set" + last 4
    choices: tuple[str, ...] = ()  # enum values, or allowed list items
    default: Any = None
    min: int | None = None
    max: int | None = None
    pattern: Literal["model", "https", "email", "domain"] | None = None
    # Shown as a warning in the dashboard (e.g. a change that needs a re-index).
    warning: str = ""


def _k(*args: Any, **kwargs: Any) -> ConfigKey:
    return ConfigKey(*args, **kwargs)


REGISTRY: tuple[ConfigKey, ...] = (
    # --- LLM gateway ---------------------------------------------------------------------------
    _k(
        "llm.openai_api_key",
        "llm",
        "str",
        (LLM_GATEWAY,),
        "OpenAI API key",
        env="OPENAI_API_KEY",
        secret=True,
    ),
    _k(
        "llm.anthropic_api_key",
        "llm",
        "str",
        (LLM_GATEWAY,),
        "Anthropic API key",
        env="ANTHROPIC_API_KEY",
        secret=True,
    ),
    _k(
        "llm.gemini_api_key",
        "llm",
        "str",
        (LLM_GATEWAY,),
        "Gemini API key",
        env="GEMINI_API_KEY",
        secret=True,
    ),
    _k(
        "llm.default_chat_model",
        "llm",
        "str",
        (LLM_GATEWAY,),
        "Chat model",
        "provider/model, e.g. openai/gpt-4o-mini",
        env="DEFAULT_CHAT_MODEL",
        pattern="model",
    ),
    _k(
        "llm.fallback_chat_model",
        "llm",
        "str",
        (LLM_GATEWAY,),
        "Fallback chat model",
        "Used when the chat model fails; best on another provider.",
        env="FALLBACK_CHAT_MODEL",
        pattern="model",
    ),
    _k(
        "llm.embedding_model",
        "llm",
        "str",
        (LLM_GATEWAY,),
        "Embedding model",
        env="EMBEDDING_MODEL",
        pattern="model",
        warning="Changing it needs a full re-index; keep EMBEDDING_MODEL in .env in sync.",
    ),
    _k(
        "llm.extraction_model",
        "llm",
        "str",
        (LLM_GATEWAY,),
        "Entity extraction model",
        env="EXTRACTION_MODEL",
        pattern="model",
    ),
    # --- Telegram ------------------------------------------------------------------------------
    _k(
        "telegram.mode",
        "telegram",
        "enum",
        (CHANNEL_GATEWAY, EVENT_RECEIVER),
        "Telegram",
        "off, fake (make chat), polling, or webhook (needs the public URL).",
        env="TELEGRAM_MODE",
        choices=("off", "fake", "polling", "webhook"),
        default="fake",
    ),
    _k(
        "telegram.bot_token",
        "telegram",
        "str",
        (CHANNEL_GATEWAY,),
        "Bot token",
        "From @BotFather.",
        env="TELEGRAM_BOT_TOKEN",
        secret=True,
    ),
    _k(
        "telegram.webhook_secret",
        "telegram",
        "str",
        (CHANNEL_GATEWAY, EVENT_RECEIVER),
        "Webhook secret",
        env="TELEGRAM_WEBHOOK_SECRET",
        secret=True,
    ),
    _k(
        "telegram.public_url",
        "telegram",
        "str",
        (CHANNEL_GATEWAY,),
        "Public event-receiver URL",
        "https URL of port 8080, for webhook mode.",
        env="EVENT_RECEIVER_PUBLIC_URL",
        pattern="https",
    ),
    # --- Agent and tools -----------------------------------------------------------------------
    _k(
        "agent.llm_backend",
        "agent",
        "enum",
        (AGENT,),
        "Answer model",
        "fake = extractive answers (free); gateway = the chat model (spends money).",
        env="AGENT_LLM_BACKEND",
        choices=("fake", "gateway"),
        default="fake",
    ),
    _k(
        "composio.mode",
        "composio",
        "enum",
        (AGENT,),
        "Composio",
        "live acts on real accounts after the user approves.",
        env="COMPOSIO_MODE",
        choices=("fake", "live"),
        default="fake",
    ),
    _k(
        "composio.api_key",
        "composio",
        "str",
        (AGENT,),
        "Composio API key",
        "Project API key (ak_...).",
        env="COMPOSIO_API_KEY",
        secret=True,
    ),
    _k(
        "composio.toolkits",
        "composio",
        "list",
        (AGENT,),
        "Enabled toolkits",
        env="COMPOSIO_TOOLKITS",
        choices=("gmail", "googlecalendar", "github"),
        default=["gmail", "googlecalendar", "github"],
    ),
    _k(
        "composio.callback_url",
        "composio",
        "str",
        (AGENT,),
        "Connect callback URL",
        env="COMPOSIO_CALLBACK_URL",
        pattern="https",
    ),
    _k(
        "tools.approval_ttl_minutes",
        "composio",
        "int",
        (AGENT,),
        "Approval validity (minutes)",
        env="TOOL_APPROVAL_TTL_MINUTES",
        default=10,
        min=1,
        max=60,
    ),
    # --- Google Drive --------------------------------------------------------------------------
    _k(
        "drive.mode",
        "drive",
        "enum",
        (BRAIN,),
        "Google Drive",
        "fake = demo corpus; oauth = one account's Drive; service_account = Workspace.",
        env="GOOGLE_DRIVE_MODE",
        choices=("fake", "oauth", "service_account"),
        default="fake",
    ),
    _k(
        "drive.oauth_token_json",
        "drive",
        "json",
        (BRAIN,),
        "OAuth token (JSON)",
        "Authorized-user token from `make oauth-dev`.",
        secret=True,
    ),
    _k(
        "drive.service_account_json",
        "drive",
        "json",
        (BRAIN,),
        "Service account key (JSON)",
        secret=True,
    ),
    _k(
        "drive.admin_email",
        "drive",
        "str",
        (BRAIN,),
        "Workspace admin to impersonate",
        env="GOOGLE_ADMIN_EMAIL",
        pattern="email",
    ),
    _k(
        "drive.user_connect_enabled",
        "providers",
        "bool",
        (CONTROL_PLANE,),
        "Users connect their own Drive",
        "Each user can index their own Drive (Google OAuth, drive.readonly). Register the "
        "redirect URI shown below on the OAuth client first.",
        env="DRIVE_USER_CONNECT_ENABLED",
        default=False,
    ),
    # --- Providers (Phase 7) --------------------------------------------------------------------
    _k(
        "providers.enabled",
        "providers",
        "list",
        (CONTROL_PLANE,),
        "Enabled providers",
        "Providers users can connect (user-level) or the admin connects for everyone (org-level).",
        choices=("google_drive", "gmail", "googlecalendar", "github"),
        default=["google_drive", "gmail", "googlecalendar", "github"],
    ),
    # --- Control plane (read from its own DB) --------------------------------------------------
    _k(
        "oidc.client_id",
        "oidc",
        "str",
        (CONTROL_PLANE,),
        "Google OAuth client id",
        env="OIDC_CLIENT_ID",
    ),
    _k(
        "oidc.client_secret",
        "oidc",
        "str",
        (CONTROL_PLANE,),
        "Google OAuth client secret",
        env="OIDC_CLIENT_SECRET",
        secret=True,
    ),
    _k(
        "oidc.workspace_domain",
        "oidc",
        "str",
        (CONTROL_PLANE,),
        "Workspace domain",
        "Only Google accounts from this domain may sign in. Use gmail.com for personal accounts.",
        env="GOOGLE_WORKSPACE_DOMAIN",
        pattern="domain",
    ),
    _k(
        "signup.password_enabled",
        "signup",
        "bool",
        (CONTROL_PLANE,),
        "Email/password signup",
        env="SIGNUP_PASSWORD_ENABLED",
        default=True,
    ),
    _k(
        "signup.allowed_domains",
        "signup",
        "list",
        (CONTROL_PLANE,),
        "Signup email domains",
        "Empty = the Workspace domain.",
        env="SIGNUP_ALLOWED_DOMAINS",
        default=[],
    ),
)

BY_KEY: dict[str, ConfigKey] = {k.key: k for k in REGISTRY}


def get(key: str) -> ConfigKey:
    """Raises KeyError for an unknown key."""
    return BY_KEY[key]


def keys_for(service: str) -> list[ConfigKey]:
    return [k for k in REGISTRY if service in k.services]


def secret_name(key: str) -> str:
    """Vault name of a secret setting (matches the secrets API name pattern)."""
    return SECRET_PREFIX + key


def validate(key: str, value: Any) -> Any:
    """Normalised value for storage, or ConfigValueError. ``None`` is never valid: deleting a
    setting (back to the env fallback) is a separate operation."""
    spec = BY_KEY.get(key)
    if spec is None:
        raise ConfigValueError(f"unknown setting {key}")
    if value is None:
        raise ConfigValueError(f"{key}: a value is required")
    match spec.type:
        case "bool":
            if not isinstance(value, bool):
                raise ConfigValueError(f"{key}: must be true or false")
            return value
        case "int":
            if isinstance(value, bool) or not isinstance(value, int):
                raise ConfigValueError(f"{key}: must be a whole number")
            if (spec.min is not None and value < spec.min) or (
                spec.max is not None and value > spec.max
            ):
                raise ConfigValueError(f"{key}: must be between {spec.min} and {spec.max}")
            return value
        case "enum":
            if value not in spec.choices:
                raise ConfigValueError(f"{key}: must be one of {', '.join(spec.choices)}")
            return value
        case "list":
            if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
                raise ConfigValueError(f"{key}: must be a list of strings")
            items = list(dict.fromkeys(v.strip().lower() for v in value if v.strip()))
            if spec.choices and any(v not in spec.choices for v in items):
                raise ConfigValueError(f"{key}: items must be from {', '.join(spec.choices)}")
            if key == "signup.allowed_domains" and any(not _DOMAIN.match(v) for v in items):
                raise ConfigValueError(f"{key}: items must be domain names")
            return items
        case "json":
            if isinstance(value, str):
                try:
                    value = json.loads(value)
                except ValueError:
                    raise ConfigValueError(f"{key}: must be valid JSON") from None
            if not isinstance(value, dict):
                raise ConfigValueError(f"{key}: must be a JSON object")
            return value
        case "str":
            if not isinstance(value, str) or not value.strip():
                raise ConfigValueError(f"{key}: must be a non-empty string")
            value = value.strip()
            if len(value) > 4096:
                raise ConfigValueError(f"{key}: too long")
            rule = {"model": _MODEL, "https": _HTTPS, "email": _EMAIL, "domain": _DOMAIN}.get(
                spec.pattern or ""
            )
            if rule is not None and not rule.match(value):
                raise ConfigValueError(f"{key}: must be a valid {spec.pattern}")
            return value
    raise ConfigValueError(f"{key}: unsupported type")  # pragma: no cover


def parse_env(key: str, raw: str | None) -> Any:
    """The env fallback as a typed value; None when unset/blank or invalid (invalid env values
    fall through to the default rather than crashing a running service)."""
    spec = BY_KEY[key]
    if raw is None or not raw.strip():
        return None
    raw = raw.strip()
    try:
        match spec.type:
            case "bool":
                return validate(key, raw.lower() in {"1", "true", "yes", "on"})
            case "int":
                return validate(key, int(raw))
            case "list":
                return validate(key, raw.split(","))
            case _:
                return validate(key, raw)
    except (ConfigValueError, ValueError):
        return None


def resolve(service: str, db_values: Mapping[str, Any], env: Mapping[str, str]) -> dict[str, Any]:
    """Effective settings for ``service``: DB value, else env fallback, else default."""
    out: dict[str, Any] = {}
    for spec in keys_for(service):
        if spec.key in db_values:
            out[spec.key] = db_values[spec.key]
            continue
        from_env = parse_env(spec.key, env.get(spec.env)) if spec.env else None
        out[spec.key] = from_env if from_env is not None else spec.default
    return out


def mask(value: Any) -> str:
    """Hint for a stored secret: last 4 characters only, for strings of 12+ characters."""
    text = value if isinstance(value, str) else json.dumps(value)
    return f"…{text[-4:]}" if len(text) >= 12 else "set"


__all__ = [
    "AGENT",
    "BRAIN",
    "BY_KEY",
    "CHANNEL_GATEWAY",
    "CONTROL_PLANE",
    "EVENT_RECEIVER",
    "GROUPS",
    "LLM_GATEWAY",
    "REGISTRY",
    "SECRET_PREFIX",
    "SERVICES",
    "TOKEN_ENV",
    "ConfigKey",
    "ConfigValueError",
    "ValueType",
    "get",
    "keys_for",
    "mask",
    "parse_env",
    "resolve",
    "secret_name",
    "validate",
]
