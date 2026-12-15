"""Keyset cursor pagination helpers (opaque base64 cursor with legacy offset support)."""

from __future__ import annotations

import base64
import binascii
import json
from typing import Any


class CursorError(ValueError):
    """Invalid or tampered pagination cursor."""


def encode_cursor(payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode_cursor(raw: str | None) -> dict[str, Any] | None:
    if raw is None or raw == "":
        return None
    token = raw.strip()
    if not token or len(token) > 512:
        raise CursorError("Некорректный курсор")
    padding = "=" * (-len(token) % 4)
    try:
        decoded = base64.urlsafe_b64decode(token + padding)
        payload = json.loads(decoded.decode("utf-8"))
    except (ValueError, UnicodeDecodeError, binascii.Error) as exc:
        raise CursorError("Некорректный курсор") from exc
    if not isinstance(payload, dict):
        raise CursorError("Некорректный курсор")
    return payload


def decode_cursor_int(raw: str | None, *, key: str = "id") -> int | None:
    payload = decode_cursor(raw)
    if payload is None:
        return None
    value = payload.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise CursorError("Некорректный курсор")
    if value < 0:
        raise CursorError("Некорректный курсор")
    return value
