import base64
import os
from dataclasses import replace

import pytest

from control_plane.security.vault import (
    DecryptionError,
    InvalidKeyError,
    SecretsCipher,
)


def _key() -> str:
    return base64.b64encode(os.urandom(32)).decode()


def test_roundtrip() -> None:
    c = SecretsCipher(_key(), key_version=3)
    enc = c.encrypt("hunter2", aad="slack_token")
    assert enc.key_version == 3
    assert len(enc.nonce) == 12
    assert b"hunter2" not in enc.ciphertext
    assert c.decrypt(enc, aad="slack_token") == "hunter2"


def test_nonce_random() -> None:
    c = SecretsCipher(_key())
    assert c.encrypt("x", aad="a").nonce != c.encrypt("x", aad="a").nonce


def test_wrong_key() -> None:
    enc = SecretsCipher(_key()).encrypt("x", aad="a")
    with pytest.raises(DecryptionError):
        SecretsCipher(_key()).decrypt(enc, aad="a")


def test_tampered_ciphertext() -> None:
    c = SecretsCipher(_key())
    enc = c.encrypt("x", aad="a")
    flipped = bytes([enc.ciphertext[0] ^ 1]) + enc.ciphertext[1:]
    with pytest.raises(DecryptionError):
        c.decrypt(replace(enc, ciphertext=flipped), aad="a")


def test_wrong_aad() -> None:
    c = SecretsCipher(_key())
    enc = c.encrypt("x", aad="name1")
    with pytest.raises(DecryptionError):
        c.decrypt(enc, aad="name2")


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "   ",
        "!!!not-base64!!!",
        base64.b64encode(b"short").decode(),
        base64.b64encode(os.urandom(64)).decode(),
    ],
)
def test_invalid_keys(bad: str) -> None:
    with pytest.raises(InvalidKeyError) as exc:
        SecretsCipher(bad)
    if bad.strip():
        assert bad not in str(exc.value)


def test_repr_hides_key() -> None:
    key = _key()
    c = SecretsCipher(key)
    assert key not in repr(c)
    assert key not in str(c)
    assert "key_version" in repr(c)
