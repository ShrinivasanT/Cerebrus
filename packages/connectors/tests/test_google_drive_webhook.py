"""Webhook channel ids, tokens and stateless verification."""

import uuid

from cb_connectors.google_drive import GoogleDriveConnector, channel_token, new_channel_id
from cb_connectors.google_drive.webhook import source_id_from_channel, verify_webhook

SECRET = "s3cret"
SID = uuid.uuid4()


def headers(
    channel: str, secret: str = SECRET, state: str = "change", n: str = "7"
) -> dict[str, str]:
    return {
        "X-Goog-Channel-ID": channel,
        "X-Goog-Channel-Token": channel_token(secret, channel),
        "X-Goog-Resource-State": state,
        "X-Goog-Message-Number": n,
    }


def test_channel_id_roundtrip_and_uniqueness() -> None:
    a, b = new_channel_id(SID), new_channel_id(SID)
    assert a != b
    assert a.startswith(f"cb-{SID}-")
    assert source_id_from_channel(a) == SID
    assert source_id_from_channel("nope") is None


def test_token_is_hmac_hex() -> None:
    tok = channel_token(SECRET, "x")
    assert len(tok) == 64
    assert tok == channel_token(SECRET, "x")
    assert tok != channel_token("other", "x")


def test_valid_notice() -> None:
    ch = new_channel_id(SID)
    notice = verify_webhook(headers(ch), SECRET)
    assert notice is not None
    assert (notice.source_id, notice.channel_id, notice.message_number, notice.state) == (
        SID,
        ch,
        7,
        "change",
    )


def test_headers_case_insensitive() -> None:
    ch = new_channel_id(SID)
    lowered = {k.lower(): v for k, v in headers(ch).items()}
    assert GoogleDriveConnector.verify_webhook(lowered, SECRET) is not None


def test_sync_state_is_valid() -> None:
    notice = verify_webhook(headers(new_channel_id(SID), state="sync", n="1"), SECRET)
    assert notice is not None and notice.state == "sync"


def test_wrong_secret_rejected() -> None:
    assert verify_webhook(headers(new_channel_id(SID), secret="bad"), SECRET) is None


def test_tampered_channel_rejected() -> None:
    h = headers(new_channel_id(SID))
    h["X-Goog-Channel-ID"] = new_channel_id(SID)
    assert verify_webhook(h, SECRET) is None


def test_missing_headers_rejected() -> None:
    full = headers(new_channel_id(SID))
    for key in full:
        partial = {k: v for k, v in full.items() if k != key}
        assert verify_webhook(partial, SECRET) is None
    assert verify_webhook({}, SECRET) is None


def test_bad_message_number_and_foreign_channel_rejected() -> None:
    assert verify_webhook(headers(new_channel_id(SID), n="abc"), SECRET) is None
    assert verify_webhook(headers("not-ours"), SECRET) is None


def test_empty_secret_never_verifies() -> None:
    assert verify_webhook(headers(new_channel_id(SID), secret=""), "") is None
