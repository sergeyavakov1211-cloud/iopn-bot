"""AES-256-GCM encryption with master-password (Argon2id / scrypt via PBKDF2)."""
from __future__ import annotations

import base64
import os

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

_KDF_ITERATIONS = 480_000  # OWASP 2024 recommendation
_SALT_LEN = 16
_NONCE_LEN = 12


def _derive_key(password: str, salt: bytes) -> bytes:
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        iterations=_KDF_ITERATIONS,
    )
    return kdf.derive(password.encode("utf-8"))


def encrypt(plaintext: str, password: str) -> str:
    """Encrypt string using AES-256-GCM. Returns base64(salt|nonce|ciphertext)."""
    if not plaintext:
        return ""
    salt = os.urandom(_SALT_LEN)
    nonce = os.urandom(_NONCE_LEN)
    key = _derive_key(password, salt)
    aes = AESGCM(key)
    ct = aes.encrypt(nonce, plaintext.encode("utf-8"), None)
    return base64.b64encode(salt + nonce + ct).decode("ascii")


def decrypt(blob: str, password: str) -> str:
    if not blob:
        return ""
    raw = base64.b64decode(blob.encode("ascii"))
    salt, nonce, ct = raw[:_SALT_LEN], raw[_SALT_LEN:_SALT_LEN + _NONCE_LEN], raw[_SALT_LEN + _NONCE_LEN:]
    key = _derive_key(password, salt)
    aes = AESGCM(key)
    return aes.decrypt(nonce, ct, None).decode("utf-8")


def verify_password(sample_ciphertext: str, password: str) -> bool:
    """Try to decrypt a probe value to confirm master-password correctness."""
    try:
        decrypt(sample_ciphertext, password)
        return True
    except Exception:
        return False
