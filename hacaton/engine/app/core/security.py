"""Шифрование секретов, хеши паролей и токенов, HMAC-подписи."""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import time

from cryptography.fernet import Fernet, InvalidToken, MultiFernet

from app.config import get_settings


def _fernet_for_key(secret: str) -> Fernet:
    digest = hashlib.sha256(secret.encode("utf-8")).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def _keyring() -> MultiFernet:
    keys = get_settings().secret_key_ring_list
    if not keys:
        keys = ["dev-secret-key-change-me-please-32b=="]
    return MultiFernet([_fernet_for_key(key) for key in keys])


def encrypt_secret(value: str) -> str:
    if not value:
        return ""
    return _keyring().encrypt(value.encode("utf-8")).decode("ascii")


def decrypt_secret(value: str) -> str:
    if not value:
        return ""
    try:
        return _keyring().decrypt(value.encode("ascii")).decode("utf-8")
    except InvalidToken:
        return ""


def rotate_secret(value: str) -> str:
    """Перешифровать значение под primary-ключом keyring; недействительное вернуть пустым."""
    if not value:
        return ""
    try:
        return _keyring().rotate(value.encode("ascii")).decode("ascii")
    except InvalidToken:
        return ""


def hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return f"{salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        salt_hex, digest_hex = stored.split("$", 1)
    except ValueError:
        return False
    candidate = hash_password(password, bytes.fromhex(salt_hex))
    return hmac.compare_digest(candidate.split("$", 1)[1], digest_hex)


def new_token(prefix: str = "") -> str:
    return f"{prefix}{secrets.token_urlsafe(32)}"


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def sign_webhook(secret: str, payload: bytes) -> str:
    return hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).hexdigest()


def sign_webhook_request(secret: str, timestamp: str, body: bytes) -> str:
    """HMAC-SHA256 по строке `timestamp.body` — timestamp защищает от replay."""
    message = f"{timestamp}.".encode() + body
    return hmac.new(secret.encode("utf-8"), message, hashlib.sha256).hexdigest()


def verify_webhook_signature(
    secret: str,
    timestamp: str,
    body: bytes,
    signature: str,
    *,
    tolerance_seconds: int = 300,
) -> bool:
    try:
        sent_at = int(timestamp)
    except (TypeError, ValueError):
        return False
    if abs(int(time.time()) - sent_at) > tolerance_seconds:
        return False
    expected = sign_webhook_request(secret, timestamp, body)
    provided = signature.strip()
    if provided.startswith("sha256="):
        provided = provided[len("sha256=") :]
    return hmac.compare_digest(provided, expected)
