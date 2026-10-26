"""Credentials per mode and the ``build_drive_client`` factory.

Errors name the environment variable to fix, never the contents of a credential file.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

from google.auth.credentials import Credentials
from google.oauth2 import service_account
from google.oauth2.credentials import Credentials as UserCredentials

from cb_connectors.google_drive.client import DriveClient, FakeDriveClient, HttpDriveClient

DriveMode = Literal["fake", "oauth", "service_account"]

DRIVE_READONLY_SCOPE = "https://www.googleapis.com/auth/drive.readonly"
ADMIN_GROUP_SCOPE = "https://www.googleapis.com/auth/admin.directory.group.readonly"


class DriveAuthError(Exception):
    """Drive credentials are missing or unusable (message is safe to show)."""


class DriveCredentialsMissingError(DriveAuthError):
    """No usable credential source at all (nothing stored, no file); retrying cannot help."""

    code = "drive_credentials_missing"


def _require_file(path: Path | None, env_var: str) -> Path:
    if path is None:
        raise DriveCredentialsMissingError(f"{env_var} is not set")
    if not path.is_file():
        raise DriveCredentialsMissingError(f"{env_var} does not point to an existing file")
    return path


def _info_dict(info: Mapping[str, Any] | str | None, name: str) -> dict[str, Any]:
    """The stored JSON credential as a dict. Messages name the setting, never the contents."""
    if info is None or (isinstance(info, str) and not info.strip()):
        raise DriveCredentialsMissingError(f"{name} is not set")
    if isinstance(info, str):
        try:
            info = json.loads(info)
        except ValueError:
            raise DriveAuthError(f"{name} is not valid JSON") from None
    if not isinstance(info, Mapping) or not info:
        raise DriveAuthError(f"{name} is not a JSON object")
    return dict(info)


def oauth_credentials(token_file: Path | None) -> Credentials:
    path = _require_file(token_file, "GOOGLE_OAUTH_TOKEN_FILE")
    try:
        creds: Credentials = UserCredentials.from_authorized_user_file(  # type: ignore[no-untyped-call]
            str(path), [DRIVE_READONLY_SCOPE]
        )
        return creds
    except (ValueError, KeyError, OSError):
        raise DriveAuthError(
            "GOOGLE_OAUTH_TOKEN_FILE is not a valid authorized-user file"
        ) from None


def oauth_credentials_from_info(info: Mapping[str, Any] | str | None) -> Credentials:
    """Authorized-user credentials from the stored token JSON (``drive.oauth_token_json``)."""
    data = _info_dict(info, "drive.oauth_token_json")
    try:
        creds: Credentials = UserCredentials.from_authorized_user_info(  # type: ignore[no-untyped-call]
            data, [DRIVE_READONLY_SCOPE]
        )
        return creds
    except (ValueError, KeyError, TypeError):
        raise DriveAuthError(
            "drive.oauth_token_json is not a valid authorized-user token"
        ) from None


def service_account_credentials_from_info(
    info: Mapping[str, Any] | str | None, admin_email: str | None
) -> Credentials:
    """Service-account credentials from the stored key JSON, impersonating ``admin_email``."""
    data = _info_dict(info, "drive.service_account_json")
    if not admin_email:
        raise DriveCredentialsMissingError("drive.admin_email is not set")
    try:
        creds: Credentials = service_account.Credentials.from_service_account_info(  # type: ignore[no-untyped-call]
            data,
            scopes=[DRIVE_READONLY_SCOPE, ADMIN_GROUP_SCOPE],
            subject=admin_email,
        )
        return creds
    except (ValueError, KeyError, TypeError):
        raise DriveAuthError(
            "drive.service_account_json is not a valid service-account key"
        ) from None


def service_account_credentials(
    service_account_file: Path | None, admin_email: str | None
) -> Credentials:
    path = _require_file(service_account_file, "GOOGLE_SERVICE_ACCOUNT_FILE")
    if not admin_email:
        raise DriveCredentialsMissingError("GOOGLE_ADMIN_EMAIL is not set")
    try:
        creds: Credentials = service_account.Credentials.from_service_account_file(  # type: ignore[no-untyped-call]
            str(path),
            scopes=[DRIVE_READONLY_SCOPE, ADMIN_GROUP_SCOPE],
            subject=admin_email,
        )
        return creds
    except (ValueError, KeyError, OSError):
        raise DriveAuthError(
            "GOOGLE_SERVICE_ACCOUNT_FILE is not a valid service-account key file"
        ) from None


def _present(info: Mapping[str, Any] | str | None) -> bool:
    return bool(info) and not (isinstance(info, str) and not info.strip())


def build_drive_client(
    mode: DriveMode,
    *,
    manifest_path: Path | None = None,
    state_path: Path | None = None,
    oauth_token_file: Path | None = None,
    service_account_file: Path | None = None,
    admin_email: str | None = None,
    max_concurrency: int = 4,
    oauth_token_info: Mapping[str, Any] | str | None = None,
    service_account_info: Mapping[str, Any] | str | None = None,
) -> DriveClient:
    """Build the client for ``mode``. Stored JSON (``*_info``) wins over the credential files."""
    if mode == "fake":
        if manifest_path is None:
            raise DriveAuthError("DEMO_DRIVE_MANIFEST is not set")
        return FakeDriveClient(manifest_path, state_path)
    if mode == "oauth":
        # Group sync is unavailable with a personal account (no Admin SDK access).
        oauth = (
            oauth_credentials_from_info(oauth_token_info)
            if _present(oauth_token_info)
            else oauth_credentials(oauth_token_file)
        )
        return HttpDriveClient(oauth, max_concurrency=max_concurrency)
    if mode == "service_account":
        # TODO(phase-7): crawl every user's My Drive by impersonating each user; Phase 2 sees
        # what the impersonated admin sees plus all shared drives.
        creds = (
            service_account_credentials_from_info(service_account_info, admin_email)
            if _present(service_account_info)
            else service_account_credentials(service_account_file, admin_email)
        )
        return HttpDriveClient(
            creds, admin_email=admin_email, group_sync=True, max_concurrency=max_concurrency
        )
    raise DriveAuthError(f"unknown GOOGLE_DRIVE_MODE {mode!r}")
