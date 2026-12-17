"""Cookie-сессии панели: HttpOnly cookie, double-submit CSRF и проверка Origin/Referer."""

from __future__ import annotations

import hmac
import re
import secrets
from urllib.parse import urlsplit

from fastapi import HTTPException, Request, Response

from app.config import get_settings

SESSION_COOKIE_NAME = "ec_session"
CSRF_COOKIE_NAME = "ec_csrf"
CSRF_HEADER_NAME = "X-CSRF-Token"
MUTATING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


def new_csrf_token() -> str:
    return secrets.token_urlsafe(32)


def _normalize_origin(value: str) -> str:
    raw = value.strip()
    if not raw:
        return ""
    try:
        parts = urlsplit(raw)
    except ValueError:
        return ""
    if not parts.scheme or not parts.netloc:
        return ""
    return f"{parts.scheme.lower()}://{parts.netloc.lower()}".rstrip("/")


def request_origin(request: Request) -> str:
    origin = request.headers.get("origin")
    if origin is not None:
        return origin if origin == _normalize_origin(origin) else ""
    referer = request.headers.get("referer") or request.headers.get("Referer")
    if referer:
        return _normalize_origin(referer)
    return ""


def validate_request_origin(request: Request, *, required: bool) -> None:
    origin = request_origin(request)
    if not origin:
        if required or "origin" in request.headers or "referer" in request.headers:
            raise HTTPException(
                status_code=403, detail="Не удалось проверить Origin/Referer запроса"
            )
        return
    settings = get_settings()
    if origin in settings.cors_origin_list:
        return
    # Wildcard hosts may use explicit bearer tokens, never ambient cookie writes.
    if not required and re.fullmatch(settings.cors_origin_regex, origin):
        return
    raise HTTPException(status_code=403, detail="Запрещённый Origin запроса")


def validate_csrf(request: Request) -> None:
    cookie_token = request.cookies.get(CSRF_COOKIE_NAME)
    header_token = request.headers.get(CSRF_HEADER_NAME) or request.headers.get("x-csrf-token")
    if not cookie_token or not header_token:
        raise HTTPException(status_code=403, detail="Не указан CSRF-токен")
    if not hmac.compare_digest(cookie_token, header_token):
        raise HTTPException(status_code=403, detail="Неверный CSRF-токен")


def validate_cookie_mutation(request: Request) -> None:
    if request.method.upper() not in MUTATING_METHODS:
        return
    validate_request_origin(request, required=True)
    validate_csrf(request)


def issue_auth_cookies(response: Response, token: str, *, csrf_token: str | None = None) -> str:
    settings = get_settings()
    csrf = csrf_token or new_csrf_token()
    max_age = max(60, int(settings.session_ttl_days) * 86400)
    secure = bool(settings.session_cookie_secure)
    response.set_cookie(
        SESSION_COOKIE_NAME,
        token,
        max_age=max_age,
        httponly=True,
        secure=secure,
        samesite="lax",
        path="/",
    )
    response.set_cookie(
        CSRF_COOKIE_NAME,
        csrf,
        max_age=max_age,
        httponly=False,
        secure=secure,
        samesite="lax",
        path="/",
    )
    return csrf


def clear_auth_cookies(response: Response) -> None:
    settings = get_settings()
    secure = bool(settings.session_cookie_secure)
    response.delete_cookie(SESSION_COOKIE_NAME, path="/", secure=secure, samesite="lax")
    response.delete_cookie(CSRF_COOKIE_NAME, path="/", secure=secure, samesite="lax")


def extract_session_token(request: Request) -> tuple[str | None, str | None]:
    header = request.headers.get("Authorization", "")
    if header.lower().startswith("bearer "):
        token = header[7:].strip()
        if token:
            return token, "bearer"
    cookie = request.cookies.get(SESSION_COOKIE_NAME)
    if cookie:
        return cookie, "cookie"
    return None, None
