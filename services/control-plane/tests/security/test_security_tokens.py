import uuid
from datetime import UTC, datetime, timedelta

import jwt
import pytest

from control_plane.security.tokens import (
    REFRESH_TOKEN_TTL,
    InvalidTokenError,
    create_access_token,
    decode_access_token,
    generate_refresh_token,
    hash_refresh_token,
    refresh_token_expiry,
)

SECRET = "s" * 40
NOW = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)


def test_roundtrip() -> None:
    uid = uuid.uuid4()
    claims = decode_access_token(create_access_token(uid, SECRET, now=NOW), SECRET, now=NOW)
    assert claims.user_id == uid
    assert claims.issued_at == NOW
    assert claims.expires_at == NOW + timedelta(minutes=15)
    assert claims.jti


def test_jti_unique() -> None:
    uid = uuid.uuid4()
    a = decode_access_token(create_access_token(uid, SECRET), SECRET)
    b = decode_access_token(create_access_token(uid, SECRET), SECRET)
    assert a.jti != b.jti


def test_expiry() -> None:
    token = create_access_token(uuid.uuid4(), SECRET, timedelta(minutes=5), now=NOW)
    decode_access_token(token, SECRET, now=NOW + timedelta(minutes=4))
    with pytest.raises(InvalidTokenError):
        decode_access_token(token, SECRET, now=NOW + timedelta(minutes=5))


def test_tampered_signature() -> None:
    token = create_access_token(uuid.uuid4(), SECRET, now=NOW)
    bad = token[:-2] + ("AA" if not token.endswith("AA") else "BB")
    with pytest.raises(InvalidTokenError):
        decode_access_token(bad, SECRET, now=NOW)


def test_wrong_secret() -> None:
    token = create_access_token(uuid.uuid4(), SECRET, now=NOW)
    with pytest.raises(InvalidTokenError):
        decode_access_token(token, "o" * 40, now=NOW)


def test_wrong_typ() -> None:
    payload = {
        "sub": str(uuid.uuid4()),
        "iat": int(NOW.timestamp()),
        "exp": int((NOW + timedelta(minutes=5)).timestamp()),
        "jti": "x",
        "typ": "refresh",
    }
    with pytest.raises(InvalidTokenError):
        decode_access_token(jwt.encode(payload, SECRET, algorithm="HS256"), SECRET, now=NOW)


def test_missing_claim_and_garbage() -> None:
    token = jwt.encode({"sub": str(uuid.uuid4()), "typ": "access"}, SECRET, algorithm="HS256")
    with pytest.raises(InvalidTokenError):
        decode_access_token(token, SECRET, now=NOW)
    with pytest.raises(InvalidTokenError):
        decode_access_token("garbage", SECRET)


def test_alg_none_rejected() -> None:
    token = jwt.encode({"sub": "x", "typ": "access"}, None, algorithm="none")
    with pytest.raises(InvalidTokenError):
        decode_access_token(token, SECRET)


def test_refresh_tokens() -> None:
    plain1, hash1 = generate_refresh_token()
    plain2, hash2 = generate_refresh_token()
    assert plain1 != plain2
    assert hash1 != hash2
    assert hash_refresh_token(plain1) == hash1
    assert len(hash1) == 64
    assert plain1 not in hash1


def test_refresh_expiry() -> None:
    assert refresh_token_expiry(NOW) == NOW + REFRESH_TOKEN_TTL
    assert refresh_token_expiry() > datetime.now(UTC)
