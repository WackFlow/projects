"""Парольные политики, TOTP (RFC 6238) и защита входа."""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import struct
import time
from typing import Any

COMMON_PASSWORDS = frozenset(
    {
        "password",
        "password1",
        "password123",
        "12345678",
        "123456789",
        "1234567890",
        "qwerty123",
        "qwertyuiop",
        "abc12345",
        "letmein123",
        "welcome123",
        "admin123",
        "iloveyou",
        "monkey123",
        "dragon123",
        "football1",
        "baseball1",
        "sunshine1",
        "princess1",
        "superman1",
        "trustno1",
        "changeme",
        "changeme123",
        "passw0rd",
        "p@ssw0rd",
        "easycontur",
        "chat_shield",
        "moderator",
        "telegram",
        "qazwsxedc",
        "1q2w3e4r",
        "1qaz2wsx",
        "zaq12wsx",
        "11111111",
        "00000000",
        "qwertyui",
        "asdfghjk",
        "zxcvbnm1",
        "password12",
        "password1234",
    }
)


class PasswordPolicyError(ValueError):
    pass


def validate_password_strength(password: str, *, email: str | None = None) -> None:
    value = password or ""
    if len(value) < 10:
        raise PasswordPolicyError("Пароль должен быть не короче 10 символов")
    if len(value) > 200:
        raise PasswordPolicyError("Пароль слишком длинный")
    lowered = value.lower()
    if lowered in COMMON_PASSWORDS:
        raise PasswordPolicyError("Пароль слишком распространён")
    if email:
        local = email.split("@", 1)[0].lower()
        if len(local) >= 3 and lowered in {local, email.lower()}:
            raise PasswordPolicyError("Пароль не должен совпадать с email")
    if len(set(value)) < 4:
        raise PasswordPolicyError("Пароль слишком простой: нужно больше разных символов")
    if value.isdigit() or (value.isalpha() and len(set(lowered)) < 6):
        raise PasswordPolicyError("Пароль слишком простой")
    if any(item in lowered for item in COMMON_PASSWORDS):
        raise PasswordPolicyError("Пароль содержит распространённую основу")
    classes = sum(
        [
            any(ch.islower() for ch in value),
            any(ch.isupper() for ch in value),
            any(ch.isdigit() for ch in value),
            any(not ch.isalnum() for ch in value),
        ]
    )
    if classes < 2:
        raise PasswordPolicyError("Пароль должен содержать буквы и цифры/символы")


def totp_now(secret: str, *, step: int = 30, digits: int = 6, at: float | None = None) -> str:
    normalized = secret.strip().replace(" ", "").upper()
    padding = "=" * (-len(normalized) % 8)
    key = base64.b32decode(normalized + padding)
    counter = int((time.time() if at is None else at) // step)
    digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code = (struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF) % (10**digits)
    return f"{code:0{digits}d}"


def verify_totp(
    secret: str,
    code: str,
    *,
    window: int = 1,
    at: float | None = None,
    last_used_counter: int | None = None,
) -> bool:
    if not secret or not code or not code.strip().isdigit():
        return False
    supplied = code.strip()
    if len(supplied) != 6:
        return False
    timestamp = time.time() if at is None else at
    counter = int(timestamp // 30)
    for offset in range(-window, window + 1):
        candidate_counter = counter + offset
        if last_used_counter is not None and candidate_counter <= last_used_counter:
            continue
        candidate = totp_now(secret, at=(candidate_counter * 30) + 1)
        if hmac.compare_digest(candidate, supplied):
            return True
    return False


def totp_matched_counter(secret: str, code: str, *, at: float | None = None) -> int | None:
    if not secret or not code or not code.strip().isdigit() or len(code.strip()) != 6:
        return None
    supplied = code.strip()
    timestamp = time.time() if at is None else at
    counter = int(timestamp // 30)
    for offset in range(-1, 2):
        candidate_counter = counter + offset
        candidate = totp_now(secret, at=(candidate_counter * 30) + 1)
        if hmac.compare_digest(candidate, supplied):
            return candidate_counter
    return None


def generate_totp_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")


def totp_provisioning_uri(secret: str, account: str, issuer: str = "EasyContur") -> str:
    from urllib.parse import quote

    label = quote(f"{issuer}:{account}")
    return (
        f"otpauth://totp/{label}?secret={secret}&issuer={quote(issuer)}&algorithm=SHA1"
        "&digits=6&period=30"
    )


def client_metadata(request: Any) -> tuple[str | None, str | None]:
    if request is None:
        return None, None
    client = getattr(request, "client", None)
    ip = getattr(client, "host", None) if client is not None else None
    headers = getattr(request, "headers", {}) or {}
    forwarded = headers.get("x-forwarded-for") or headers.get("X-Forwarded-For")
    if forwarded:
        ip = str(forwarded).split(",")[0].strip() or ip
    ua = headers.get("user-agent") or headers.get("User-Agent")
    if isinstance(ua, str):
        ua = ua[:500]
    return (str(ip)[:64] if ip else None), ua
