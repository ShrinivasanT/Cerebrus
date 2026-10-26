"""AES-256-GCM encryption for stored secrets."""

import base64
import binascii
import os
from dataclasses import dataclass

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

_KEY_BYTES = 32
_NONCE_BYTES = 12


class InvalidKeyError(Exception):
    """The encryption key is missing or malformed. Messages never include the key."""


class DecryptionError(Exception):
    """Wrong key, wrong aad, or tampered ciphertext."""


@dataclass(frozen=True, slots=True)
class EncryptedSecret:
    ciphertext: bytes
    nonce: bytes
    key_version: int


class SecretsCipher:
    """Encrypts secrets with a 32-byte key supplied base64-encoded.

    The aad (the secret's name) is authenticated, so a ciphertext cannot be moved
    to a different name. ``key_version`` is stored with each secret.
    TODO(phase-7): rotation: hold several (version -> key) pairs, decrypt by the
    stored key_version, and re-encrypt rows under the newest version.
    """

    def __init__(self, key_b64: str, key_version: int = 1) -> None:
        if not key_b64 or not key_b64.strip():
            raise InvalidKeyError("SECRETS_ENCRYPTION_KEY is missing")
        try:
            key = base64.b64decode(key_b64.strip(), validate=True)
        except (binascii.Error, ValueError):
            raise InvalidKeyError("encryption key is not valid base64") from None
        if len(key) != _KEY_BYTES:
            raise InvalidKeyError(f"encryption key must decode to {_KEY_BYTES} bytes")
        self._aead = AESGCM(key)
        self.key_version = key_version

    def __repr__(self) -> str:
        return f"SecretsCipher(key_version={self.key_version})"

    def encrypt(self, plaintext: str, *, aad: str) -> EncryptedSecret:
        nonce = os.urandom(_NONCE_BYTES)
        ciphertext = self._aead.encrypt(nonce, plaintext.encode(), aad.encode())
        return EncryptedSecret(ciphertext=ciphertext, nonce=nonce, key_version=self.key_version)

    def decrypt(self, secret: EncryptedSecret, *, aad: str) -> str:
        try:
            return self._aead.decrypt(secret.nonce, secret.ciphertext, aad.encode()).decode()
        except (InvalidTag, ValueError, UnicodeDecodeError):
            raise DecryptionError("unable to decrypt secret") from None
