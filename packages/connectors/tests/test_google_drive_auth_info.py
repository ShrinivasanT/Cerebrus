"""Credentials built from stored JSON (dashboard settings) instead of files."""

import json
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from cb_connectors.google_drive import (
    DriveAuthError,
    DriveCredentialsMissingError,
    HttpDriveClient,
    build_drive_client,
    oauth_credentials_from_info,
    service_account_credentials_from_info,
)

OAUTH = {"client_id": "cid", "client_secret": "csecret", "refresh_token": "rtoken"}


def sa_key() -> dict[str, str]:
    pem = (
        rsa.generate_private_key(public_exponent=65537, key_size=2048)
        .private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        .decode()
    )
    return {
        "type": "service_account",
        "client_email": "svc@proj.iam.gserviceaccount.com",
        "private_key": pem,
        "private_key_id": "kid",
        "token_uri": "https://oauth2.googleapis.com/token",
    }


def test_oauth_from_dict_and_json_string() -> None:
    for info in (OAUTH, json.dumps(OAUTH)):
        creds = oauth_credentials_from_info(info)
        assert creds.refresh_token == "rtoken"  # type: ignore[attr-defined]


def test_service_account_from_info_impersonates_the_admin() -> None:
    creds = service_account_credentials_from_info(sa_key(), "admin@corp.test")
    assert creds.service_account_email == "svc@proj.iam.gserviceaccount.com"  # type: ignore[attr-defined]
    assert creds._subject == "admin@corp.test"  # type: ignore[attr-defined]


@pytest.mark.parametrize("info", [None, "", "  "])
def test_unset_json_is_missing(info: str | None) -> None:
    with pytest.raises(DriveCredentialsMissingError, match=r"drive\.oauth_token_json"):
        oauth_credentials_from_info(info)


def test_service_account_needs_the_admin_email() -> None:
    with pytest.raises(DriveCredentialsMissingError, match=r"drive\.admin_email"):
        service_account_credentials_from_info(sa_key(), None)


@pytest.mark.parametrize("info", ["not json", "[1]", {"client_id": "TOP-SECRET"}])
def test_invalid_json_does_not_echo_contents(info: object) -> None:
    with pytest.raises(DriveAuthError) as ei:
        oauth_credentials_from_info(info)  # type: ignore[arg-type]
    assert "TOP-SECRET" not in str(ei.value)
    assert not isinstance(ei.value, DriveCredentialsMissingError)
    with pytest.raises(DriveAuthError) as ei2:
        service_account_credentials_from_info(info, "a@b.c")  # type: ignore[arg-type]
    assert "TOP-SECRET" not in str(ei2.value)


def test_build_prefers_stored_json_over_files(tmp_path: Path) -> None:
    broken = tmp_path / "t.json"
    broken.write_text("{}")
    client = build_drive_client("oauth", oauth_token_file=broken, oauth_token_info=OAUTH)
    assert isinstance(client, HttpDriveClient)
    client = build_drive_client(
        "service_account",
        service_account_file=broken,
        service_account_info=sa_key(),
        admin_email="admin@corp.test",
    )
    assert isinstance(client, HttpDriveClient)


def test_build_falls_back_to_the_file_when_no_json(tmp_path: Path) -> None:
    token = tmp_path / "t.json"
    token.write_text(json.dumps(OAUTH))
    assert isinstance(build_drive_client("oauth", oauth_token_file=token), HttpDriveClient)
    assert isinstance(
        build_drive_client("oauth", oauth_token_file=token, oauth_token_info=""), HttpDriveClient
    )


def test_missing_everything_has_a_stable_code() -> None:
    with pytest.raises(DriveCredentialsMissingError) as ei:
        build_drive_client("oauth")
    assert ei.value.code == "drive_credentials_missing"
