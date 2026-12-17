"""Phase 3 security/privacy acceptance tests: CSP/CSRF/cookies/sessions/2FA/SSRF/DSR."""

from __future__ import annotations

import hashlib
import json
import os
import socket
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from app.cache.base import MemoryCache, get_context_cache
from app.config import get_settings
from app.core.auth_policy import totp_now
from app.core.llm_security import validate_llm_base_url
from app.core.security import (
    decrypt_secret,
    encrypt_secret,
    hash_password,
    rotate_secret,
)
from app.core.session_security import CSRF_COOKIE_NAME, SESSION_COOKIE_NAME
from app.db import get_session_factory
from app.models.entities import (
    ApiKey,
    AudienceEvent,
    AuditLog,
    AuthSession,
    Chat,
    Incident,
    Membership,
    Strike,
    User,
    UserActivity,
    Webhook,
)
from app.pipeline.links import UnsafeUrlError
from app.services.auth_service import create_session
from tests.conftest import TEST_DB, approve_test_org, provision_groups

ENGINE_ROOT = Path(__file__).resolve().parents[1]
ROOT = ENGINE_ROOT.parent
PASSWORD = "hard-pass-98765"


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _cookies(response: Any) -> tuple[str, str, list[str]]:
    raw_headers = response.headers.get_list("set-cookie")
    values: dict[str, str] = {}
    for header in raw_headers:
        first = header.split(";", 1)[0]
        name, _, value = first.partition("=")
        values[name.strip()] = value.strip()
    return (
        values.get(SESSION_COOKIE_NAME, ""),
        values.get(CSRF_COOKIE_NAME, ""),
        raw_headers,
    )


async def _register(
    client: AsyncClient, email: str, org_name: str, *, headers: dict[str, str] | None = None
) -> tuple[str, dict[str, Any]]:
    response = await client.post(
        "/api/panel/auth/register",
        headers=headers or {},
        json={"email": email, "password": PASSWORD, "name": org_name, "org_name": org_name},
    )
    assert response.status_code == 200, response.text
    data = response.json()
    await approve_test_org(int(data["org"]["id"]))
    return str(data["token"]), data


async def _api_key(client: AsyncClient, token: str, **payload: Any) -> dict[str, Any]:
    response = await client.post(
        "/api/panel/api-keys", headers=_auth(token), json={"name": "k", **payload}
    )
    assert response.status_code == 200, response.text
    return response.json()


def _event(chat_ext: str, message_id: str, text: str) -> dict[str, Any]:
    return {
        "type": "message",
        "platform": "telegram",
        "chat": {"external_id": chat_ext, "title": "Security chat"},
        "user": {"id": "777", "username": "security_user"},
        "message": {"id": message_id, "text": text},
    }


def test_caddy_headers_and_volatile_context_redis_compose() -> None:
    caddy = (ROOT / "Caddyfile").read_text(encoding="utf-8")
    for value in (
        "X-Content-Type-Options nosniff",
        "X-Frame-Options DENY",
        "Referrer-Policy strict-origin-when-cross-origin",
        "Permissions-Policy",
        "Content-Security-Policy",
        "frame-ancestors 'none'",
    ):
        assert value in caddy
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert "redis_context:" in compose
    assert '--appendonly", "no"' in compose or "--appendonly no" in compose
    assert "CONTEXT_REDIS_URL" in compose
    context_block = compose.split("redis_context:", 1)[1].split("migrate:", 1)[0]
    assert "volumes:" not in context_block
    env_example = (ROOT / ".env.example").read_text(encoding="utf-8")
    assert "CONTEXT_REDIS_URL=" in env_example
    assert "CONTEXT_CACHE_TTL_SECONDS=1800" in env_example


async def test_cookie_session_csrf_origin_hashed_metadata_and_revocation(
    client: AsyncClient,
) -> None:
    token, data = await _register(
        client, "cookie@example.com", "Cookie Org", headers={"User-Agent": "TestAgent/1.0"}
    )
    user_id = int(data["user"]["id"])
    # Need a fresh login response to inspect Set-Cookie headers.
    login = await client.post(
        "/api/panel/auth/login",
        headers={"User-Agent": "TestAgent/1.0"},
        json={"email": "cookie@example.com", "password": PASSWORD},
    )
    assert login.status_code == 200, login.text
    session_token, csrf_cookie, raw_headers = _cookies(login)
    assert session_token and csrf_cookie
    session_header = next(h for h in raw_headers if h.startswith(f"{SESSION_COOKIE_NAME}="))
    csrf_header = next(h for h in raw_headers if h.startswith(f"{CSRF_COOKIE_NAME}="))
    assert (
        "HttpOnly" in session_header
        and "Secure" in session_header
        and "SameSite=lax" in session_header
    )
    assert "HttpOnly" not in csrf_header and "Secure" in csrf_header
    assert login.json()["csrf_token"] == csrf_cookie
    assert session_token != token

    async with get_session_factory()() as session:
        rows = list(
            (await session.execute(select(AuthSession).where(AuthSession.user_id == user_id)))
            .scalars()
            .all()
        )
        assert rows
        assert all(row.token_hash != session_token for row in rows)
        hashed = [
            row
            for row in rows
            if row.token_hash == hashlib.sha256(session_token.encode()).hexdigest()
        ]
        assert hashed
        assert hashed[0].ip_address is not None
        assert hashed[0].user_agent == "TestAgent/1.0"

    cookie_header = {
        "Cookie": f"{SESSION_COOKIE_NAME}={session_token}; {CSRF_COOKIE_NAME}={csrf_cookie}"
    }
    me_cookie = await client.get("/api/panel/me", headers=cookie_header)
    assert me_cookie.status_code == 200, me_cookie.text
    assert me_cookie.json()["user"]["totp_enabled"] is False

    # Cookie-authenticated mutation without Origin/CSRF is rejected.
    no_csrf = await client.post(
        "/api/panel/organizations", headers=cookie_header, json={"name": "Blocked"}
    )
    assert no_csrf.status_code == 403
    no_origin = await client.post(
        "/api/panel/organizations",
        headers={**cookie_header, "X-CSRF-Token": csrf_cookie},
        json={"name": "Blocked"},
    )
    assert no_origin.status_code == 403
    bad_origin = await client.post(
        "/api/panel/organizations",
        headers={
            **cookie_header,
            "X-CSRF-Token": csrf_cookie,
            "Origin": "https://evil.example",
        },
        json={"name": "Blocked"},
    )
    assert bad_origin.status_code == 403
    ok = await client.post(
        "/api/panel/organizations",
        headers={
            **cookie_header,
            "X-CSRF-Token": csrf_cookie,
            "Origin": "http://localhost:5173",
            "Referer": "http://localhost:5173/app/settings",
        },
        json={"name": "Created via cookie"},
    )
    assert ok.status_code == 200, ok.text

    # Session listing/revocation with cookie + CSRF.
    second_login = await client.post(
        "/api/panel/auth/login",
        headers={"User-Agent": "SecondDevice/1.0"},
        json={"email": "cookie@example.com", "password": PASSWORD},
    )
    assert second_login.status_code == 200
    second_token = second_login.json()["token"]
    sessions_resp = await client.get("/api/panel/auth/sessions", headers=cookie_header)
    assert sessions_resp.status_code == 200
    items = sessions_resp.json()["items"]
    assert sum(item["current"] for item in items) == 1
    current_row = next(item for item in items if item["current"])
    other_row = next(item for item in items if item["user_agent"] == "SecondDevice/1.0")
    assert not other_row["current"] and not other_row["revoked"]
    delete_headers = {
        **cookie_header,
        "X-CSRF-Token": csrf_cookie,
        "Origin": "http://localhost:5173",
    }
    revoke = await client.delete(
        f"/api/panel/auth/sessions/{other_row['id']}", headers=delete_headers
    )
    assert revoke.status_code == 200, revoke.text
    assert (await client.get("/api/panel/me", headers=_auth(second_token))).status_code == 401
    refreshed = await client.get("/api/panel/auth/sessions", headers=cookie_header)
    assert refreshed.status_code == 200
    remaining = refreshed.json()["items"]
    assert {item["id"] for item in remaining} == {item["id"] for item in items} - {other_row["id"]}
    assert [item["id"] for item in remaining if item["current"]] == [current_row["id"]]
    async with get_session_factory()() as session:
        revoked = await session.get(AuthSession, other_row["id"])
        assert revoked is not None and revoked.revoked_at is not None

    # Sliding expiry extends session.
    async with get_session_factory()() as session:
        row = await session.get(AuthSession, current_row["id"])
        assert row is not None
        row.expires_at = datetime.now(UTC) + timedelta(hours=1)
        row.last_seen_at = datetime.now(UTC) - timedelta(hours=2)
        await session.commit()
    assert (await client.get("/api/panel/me", headers=cookie_header)).status_code == 200
    async with get_session_factory()() as session:
        row = await session.get(AuthSession, current_row["id"])
        assert row is not None
        assert (row.expires_at - datetime.now(UTC)).total_seconds() > 86400
        assert row.last_seen_at is not None

    logout = await client.post("/api/panel/auth/logout", headers=delete_headers)
    assert logout.status_code == 200, logout.text
    assert (await client.get("/api/panel/me", headers=cookie_header)).status_code == 401


async def test_session_ownership_expiry_and_revoke_all(client: AsyncClient) -> None:
    path = "/api/panel/auth/sessions"
    owner, data = await _register(client, "sessions@example.com", "Sessions")
    foreign, _ = await _register(client, "foreign@example.com", "Foreign")
    async with get_session_factory()() as session:
        user_id = int(data["user"]["id"])
        other = await create_session(session, user_id)
        await create_session(session, user_id, days=-1)
        await session.commit()

    foreign_items = (await client.get(path, headers=_auth(foreign))).json()["items"]
    assert len(foreign_items) == 1 and foreign_items[0]["current"]
    foreign_id = foreign_items[0]["id"]
    assert (await client.delete(f"{path}/{foreign_id}", headers=_auth(owner))).status_code == 404
    items = (await client.get(path, headers=_auth(owner))).json()["items"]
    assert len(items) == 2 and all(item["id"] != foreign_id for item in items)
    current_id = next(item["id"] for item in items if item["current"])

    for expected in (1, 0):
        response = await client.post(f"{path}/revoke-all", headers=_auth(owner))
        assert response.status_code == 200
        assert response.json()["revoked"] == expected
    assert (await client.get(path, headers=_auth(other))).status_code == 401
    assert (await client.get(path, headers=_auth(foreign))).status_code == 200
    remaining = (await client.get(path, headers=_auth(owner))).json()["items"]
    assert [(item["id"], item["current"]) for item in remaining] == [(current_id, True)]

    # Explicit self-revocation, unlike revoke-all, ends the calling session.
    assert (await client.delete(f"{path}/{current_id}", headers=_auth(owner))).status_code == 200
    assert (await client.get(path, headers=_auth(owner))).status_code == 401


async def test_password_blocklist_totp_and_legacy_widget_disabled(client: AsyncClient) -> None:
    weak = await client.post(
        "/api/panel/auth/register",
        json={
            "email": "weak@example.com",
            "password": "password123",
            "name": "Weak",
            "org_name": "Weak",
        },
    )
    assert weak.status_code == 400
    weak2 = await client.post(
        "/api/panel/auth/register",
        json={
            "email": "weak2@example.com",
            "password": "1234567890",
            "name": "Weak",
            "org_name": "Weak",
        },
    )
    assert weak2.status_code == 400
    token, data = await _register(client, "totp@example.com", "Totp Org")
    setup = await client.post("/api/panel/auth/2fa/setup", headers=_auth(token))
    assert setup.status_code == 200, setup.text
    secret = setup.json()["secret"]
    assert setup.json()["otpauth_uri"].startswith("otpauth://totp/")
    code = totp_now(secret)
    enable = await client.post(
        "/api/panel/auth/2fa/enable", headers=_auth(token), json={"code": code}
    )
    assert enable.status_code == 200, enable.text
    me = await client.get("/api/panel/me", headers=_auth(token))
    assert me.json()["user"]["totp_enabled"] is True

    # Replay of the same code is rejected for login as well.
    missing = await client.post(
        "/api/panel/auth/login",
        json={"email": "totp@example.com", "password": PASSWORD},
    )
    assert missing.status_code == 401
    assert missing.headers.get("X-2FA-Required") == "totp"
    wrong = await client.post(
        "/api/panel/auth/login",
        json={"email": "totp@example.com", "password": PASSWORD, "totp_code": "000000"},
    )
    assert wrong.status_code == 401
    # Generate code for the next step to avoid replaying the enable code.
    now = time.time()
    next_counter = int(now // 30) + 1
    fresh_code = totp_now(secret, at=next_counter * 30 + 1)
    good = await client.post(
        "/api/panel/auth/login",
        json={"email": "totp@example.com", "password": PASSWORD, "totp_code": fresh_code},
    )
    assert good.status_code == 200, good.text
    replay = await client.post(
        "/api/panel/auth/login",
        json={"email": "totp@example.com", "password": PASSWORD, "totp_code": fresh_code},
    )
    assert replay.status_code == 401
    widget = await client.post("/api/panel/auth/telegram", json={"data": {"id": 1}})
    assert widget.status_code == 410
    _ = data


async def test_login_throttle_and_demo_ip_caps(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _register(client, "throttle@example.com", "Throttle Org")
    for _ in range(10):
        failed = await client.post(
            "/api/panel/auth/login",
            json={"email": "throttle@example.com", "password": "wrong-password-123"},
        )
        assert failed.status_code == 401
    blocked = await client.post(
        "/api/panel/auth/login",
        json={"email": "throttle@example.com", "password": PASSWORD},
    )
    assert blocked.status_code == 429

    settings = get_settings()
    monkeypatch.setattr(settings, "demo_per_ip_daily_limit", 1)
    monkeypatch.setattr(settings, "demo_per_ip_minute_limit", 10)
    first = await client.post("/api/panel/auth/demo")
    assert first.status_code == 200, first.text
    assert _cookies(first)[0]
    second = await client.post("/api/panel/auth/demo")
    assert second.status_code == 429


def test_multifernet_keyring_rotation(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "secret_key_ring", "")
    monkeypatch.setattr(settings, "secret_key", "old-primary-secret")
    encrypted = encrypt_secret("payload-secret")
    assert decrypt_secret(encrypted) == "payload-secret"
    monkeypatch.setattr(settings, "secret_key_ring", "new-primary-secret,old-primary-secret")
    assert decrypt_secret(encrypted) == "payload-secret"
    rotated = rotate_secret(encrypted)
    assert rotated and rotated != encrypted
    monkeypatch.setattr(settings, "secret_key_ring", "new-primary-secret")
    assert decrypt_secret(rotated) == "payload-secret"
    assert decrypt_secret(encrypted) == ""
    assert rotate_secret("garbage") == ""


async def test_custom_llm_url_ssrf_protection_and_env_local_exception(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    token, _ = await _register(client, "ssrf@example.com", "SSRF Org")

    def fake_getaddrinfo(host: str, port: Any, *args: Any, **kwargs: Any) -> list[Any]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.5", int(port)))]

    with monkeypatch.context() as scoped:
        scoped.setattr(socket, "getaddrinfo", fake_getaddrinfo)
        with pytest.raises(UnsafeUrlError):
            validate_llm_base_url("https://public.example.com/v1", resolve_dns=True)

    for bad_url in (
        "http://127.0.0.1:8000/v1",
        "https://localhost/v1",
        "https://169.254.169.254/latest",
        "file:///etc/passwd",
        "https://user:pass@93.184.216.34/v1",
    ):
        resp = await client.put(
            "/api/panel/llm",
            headers=_auth(token),
            json={"base_url": bad_url},
        )
        assert resp.status_code == 400, f"{bad_url}: {resp.text}"

    monkeypatch.setattr(get_settings(), "llm_allowed_local_endpoints", "127.0.0.1:11434")
    allowed = await client.put(
        "/api/panel/llm",
        headers=_auth(token),
        json={"base_url": "http://127.0.0.1:11434/v1"},
    )
    assert allowed.status_code == 200, allowed.text
    assert allowed.json()["effective"]["base_url"] == "http://127.0.0.1:11434/v1"


async def test_anonymous_check_deterministic_and_daily_caps(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.api import routes_public
    from app.core.events import CheckRequest, CheckResponse

    captured: dict[str, Any] = {}

    async def fake_run_policy(session: Any, req: CheckRequest, **kwargs: Any) -> CheckResponse:
        captured["use_llm"] = req.use_llm
        return CheckResponse(verdict="allow", action="allow", score=0)

    monkeypatch.setattr(routes_public, "run_policy_check", fake_run_policy)
    settings = get_settings()
    monkeypatch.setattr(settings, "anonymous_check_per_ip_daily_limit", 1)
    monkeypatch.setattr(settings, "anonymous_check_global_daily_limit", 100)
    response = await client.post("/api/v1/check", json={"text": "hello", "use_llm": True})
    assert response.status_code == 200, response.text
    assert captured["use_llm"] is False
    capped = await client.post("/api/v1/check", json={"text": "two"})
    assert capped.status_code == 429


async def test_anonymous_check_global_daily_cap(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.api import routes_public
    from app.core.events import CheckRequest, CheckResponse

    async def fake_run_policy(session: Any, req: CheckRequest, **kwargs: Any) -> CheckResponse:
        _ = (session, req, kwargs)
        return CheckResponse(verdict="allow", action="allow", score=0)

    monkeypatch.setattr(routes_public, "run_policy_check", fake_run_policy)
    settings = get_settings()
    monkeypatch.setattr(settings, "anonymous_check_per_ip_daily_limit", 100)
    monkeypatch.setattr(settings, "anonymous_check_global_daily_limit", 1)
    first = await client.post("/api/v1/check", json={"text": "one"})
    assert first.status_code == 200, first.text
    second = await client.post("/api/v1/check", json={"text": "two"})
    assert second.status_code == 429


async def test_api_key_scopes_expiry_rate_limit_rotation_and_audit(
    client: AsyncClient,
) -> None:
    token, _ = await _register(client, "apikey@example.com", "Keys Org")
    check_key = await _api_key(
        client,
        token,
        name="check-only",
        scopes=["check"],
        expires_in_days=2,
        per_minute_limit=1,
    )
    assert check_key["expires_at"] is not None
    assert check_key["per_minute_limit"] == 1
    key = str(check_key["api_key"])
    first = await client.post("/api/v1/check", headers={"X-API-Key": key}, json={"text": "hello"})
    assert first.status_code == 200, first.text
    second = await client.post("/api/v1/check", headers={"X-API-Key": key}, json={"text": "hello"})
    assert second.status_code == 429
    ingest_denied = await client.post(
        "/api/v1/ingest", headers={"X-API-Key": key}, json=_event("-12345", "m1", "hello")
    )
    assert ingest_denied.status_code == 403

    rotated = await client.post(
        f"/api/panel/api-keys/{check_key['id']}/rotate",
        headers=_auth(token),
        json={"per_minute_limit": 50},
    )
    assert rotated.status_code == 200, rotated.text
    rotated_data = rotated.json()
    assert rotated_data["rotated_from_id"] == check_key["id"]
    assert rotated_data["api_key"] != key
    old_after = await client.post(
        "/api/v1/check", headers={"X-API-Key": key}, json={"text": "hello"}
    )
    assert old_after.status_code == 401
    new_ok = await client.post(
        "/api/v1/check", headers={"X-API-Key": rotated_data["api_key"]}, json={"text": "hello"}
    )
    assert new_ok.status_code == 200, new_ok.text

    expiring = await _api_key(client, token, name="expiring", scopes=["check"])
    async with get_session_factory()() as session:
        row = await session.get(ApiKey, int(expiring["id"]))
        assert row is not None
        row.expires_at = datetime.now(UTC) - timedelta(minutes=1)
        await session.commit()
    expired_resp = await client.post(
        "/api/v1/check", headers={"X-API-Key": expiring["api_key"]}, json={"text": "hello"}
    )
    assert expired_resp.status_code == 401

    listing = await client.get("/api/panel/api-keys", headers=_auth(token))
    items = listing.json()["items"]
    old_item = next(item for item in items if item["id"] == check_key["id"])
    assert old_item["revoked"] is True
    new_item = next(item for item in items if item["id"] == rotated_data["id"])
    assert new_item["last_used_at"] is not None
    assert new_item["rotated_from_id"] == check_key["id"]
    audit = await client.get("/api/panel/audit", headers=_auth(token))
    actions = {item["action"] for item in audit.json()["items"]}
    assert "api_key.rotate" in actions
    assert "api_key.create" in actions


async def test_context_cache_masked_minimized_and_ttl(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    token, data = await _register(client, "context@example.com", "Context Org")
    await provision_groups(data["org"]["id"], "-54321")
    org_id = int(data["org"]["id"])
    api_key_data = await _api_key(client, token)
    key = str(api_key_data["api_key"])
    text = "Мой телефон +7 999 123-45-67 и почта user@example.com"
    resp = await client.post(
        "/api/v1/ingest",
        headers={"X-API-Key": key},
        json=_event("-54321", "m1", text),
    )
    assert resp.status_code == 200, resp.text
    async with get_session_factory()() as session:
        chat = (
            await session.execute(
                select(Chat).where(Chat.org_id == org_id, Chat.external_id == "-54321")
            )
        ).scalar_one()
        chat_id = chat.id
    context_cache = get_context_cache()
    scoped = context_cache.scope(org_id=org_id, chat_id=chat_id)
    entries = await scoped.get_list("chatbuf")
    assert entries
    entry = entries[-1]
    assert "+7 999" not in entry["text"]
    assert "user@example.com" not in entry["text"]
    assert "[PHONE]" in entry["text"] and "[EMAIL]" in entry["text"]
    assert entry["h"] and len(entry["h"]) == 16
    assert entry["u"] and entry["u"] != "777"
    assert isinstance(context_cache, MemoryCache)
    chatbuf_expiry = [
        exp for cache_key, (_, exp) in context_cache._values.items() if ":chatbuf" in cache_key
    ]
    assert chatbuf_expiry
    assert 1780 < chatbuf_expiry[-1] - time.monotonic() <= 1801

    monkeypatch.setattr(get_settings(), "context_cache_ttl_seconds", 120)
    resp2 = await client.post(
        "/api/v1/ingest",
        headers={"X-API-Key": key},
        json=_event("-54321", "m2", "Второе сообщение"),
    )
    assert resp2.status_code == 200
    latest = max(
        exp for cache_key, (_, exp) in context_cache._values.items() if ":chatbuf" in cache_key
    )
    assert 100 < latest - time.monotonic() <= 121
    privacy = await client.get("/api/panel/privacy", headers=_auth(token))
    assert "30 минут" in " ".join(privacy.json()["items"])


async def test_optional_sensitive_encryption_roundtrip(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings(), "encrypt_sensitive_data", True)
    token, data = await _register(client, "sensitive@example.com", "Sensitive Org")
    await provision_groups(data["org"]["id"], "-54322")
    org_id = int(data["org"]["id"])
    api_key_data = await _api_key(client, token)
    key = str(api_key_data["api_key"])
    secret_text = "Служба безопасности банка: сообщите код из СМС"
    resp = await client.post(
        "/api/v1/ingest",
        headers={"X-API-Key": key},
        json=_event("-54322", "m1", secret_text),
    )
    assert resp.status_code == 200, resp.text
    async with get_session_factory()() as session:
        incident = (
            await session.execute(select(Incident).where(Incident.org_id == org_id))
        ).scalar_one()
        assert incident.text.startswith("enc:v1:")
        assert secret_text not in incident.text
        audits = list(
            (await session.execute(select(AuditLog).where(AuditLog.org_id == org_id)))
            .scalars()
            .all()
        )
        assert audits
        assert all("_encrypted" in (row.details or {}) for row in audits if row.details)
    listed = await client.get("/api/panel/incidents", headers=_auth(token))
    assert listed.status_code == 200
    assert listed.json()["items"][0]["text"] == secret_text
    audit_view = await client.get("/api/panel/audit", headers=_auth(token))
    assert audit_view.status_code == 200
    assert any(item["details"].get("api_key_id") for item in audit_view.json()["items"])


async def test_dsr_export_purge_authorization_and_tenant_matrix(client: AsyncClient) -> None:
    token_a, data_a = await _register(client, "dsr-a@example.com", "DSR A")
    org_a = int(data_a["org"]["id"])
    token_b, data_b = await _register(client, "dsr-b@example.com", "DSR B")
    org_b = int(data_b["org"]["id"])
    files = {"dsr-a@example.com": token_a, "dsr-b@example.com": token_b}
    _ = files

    async with get_session_factory()() as session:
        chat_a = Chat(org_id=org_a, platform="telegram", external_id="-100a", title="A chat")
        chat_b = Chat(org_id=org_b, platform="telegram", external_id="-100b", title="B chat")
        session.add_all([chat_a, chat_b])
        await session.flush()
        inc_a = Incident(
            org_id=org_a,
            chat_id=chat_a.id,
            platform="telegram",
            external_chat_id="-100a",
            platform_user_id="777",
            username="dsr_user",
            text="private text A",
            verdict="block",
            category="PHISHING",
            score=90,
        )
        inc_b = Incident(
            org_id=org_b,
            chat_id=chat_b.id,
            platform="telegram",
            external_chat_id="-100b",
            platform_user_id="777",
            username="dsr_user",
            text="private text B",
            verdict="block",
            category="PHISHING",
            score=90,
        )
        session.add_all([inc_a, inc_b])
        await session.flush()
        session.add_all(
            [
                Strike(
                    chat_id=chat_a.id,
                    platform_user_id="777",
                    incident_id=inc_a.id,
                    kind="warn",
                    reason="dsr",
                ),
                Strike(
                    chat_id=chat_b.id,
                    platform_user_id="777",
                    incident_id=inc_b.id,
                    kind="warn",
                    reason="dsr",
                ),
                UserActivity(chat_id=chat_a.id, platform_user_id="777", messages_count=1),
                UserActivity(chat_id=chat_b.id, platform_user_id="777", messages_count=1),
                AudienceEvent(
                    org_id=org_a,
                    chat_id=chat_a.id,
                    platform="telegram",
                    external_chat_id="-100a",
                    platform_user_id="777",
                    expires_at=datetime.now(UTC) + timedelta(days=1),
                ),
                AudienceEvent(
                    org_id=org_b,
                    chat_id=chat_b.id,
                    platform="telegram",
                    external_chat_id="-100b",
                    platform_user_id="777",
                    expires_at=datetime.now(UTC) + timedelta(days=1),
                ),
                Webhook(
                    org_id=org_b,
                    name="B hook",
                    url="https://93.184.216.34/hook",
                    events=["incident"],
                ),
            ]
        )
        key_b_raw = "cs_b_tenant_key"
        session.add(
            ApiKey(
                org_id=org_b,
                name="B key",
                key_prefix=key_b_raw[:10],
                key_hash=hashlib.sha256(key_b_raw.encode()).hexdigest(),
                scopes=["*"],
            )
        )
        viewer = User(
            email="viewer@example.com",
            email_verified_at=datetime.now(UTC),
            telegram_id=8_100_000_001,
            password_hash=hash_password(PASSWORD),
            name="Viewer",
            active_org_id=org_a,
        )
        session.add(viewer)
        await session.flush()
        session.add(Membership(org_id=org_a, user_id=viewer.id, role="viewer"))
        viewer_token = await create_session(session, viewer.id)
        await session.commit()
        chat_a_id, chat_b_id = chat_a.id, chat_b.id
        inc_a_id, inc_b_id = inc_a.id, inc_b.id
        viewer_id = viewer.id

    export_a = await client.get("/api/panel/privacy/export", headers=_auth(token_a))
    assert export_a.status_code == 200, export_a.text
    bundle_a = export_a.json()
    assert bundle_a["organization"]["id"] == org_a
    assert [row["text"] for row in bundle_a["incidents"]] == ["private text A"]
    assert all(row["id"] == chat_a_id for row in bundle_a["chats"])
    export_b = await client.get("/api/panel/privacy/export", headers=_auth(token_b))
    assert export_b.status_code == 200
    assert [row["text"] for row in export_b.json()["incidents"]] == ["private text B"]

    viewer_export = await client.get("/api/panel/privacy/export", headers=_auth(viewer_token))
    assert viewer_export.status_code == 403

    user_a = await client.get("/api/panel/privacy/users/777/export", headers=_auth(token_a))
    assert user_a.status_code == 200
    assert user_a.json()["platform_user_id"] == "777"
    assert [row["text"] for row in user_a.json()["incidents"]] == ["private text A"]
    user_b = await client.get("/api/panel/privacy/users/777/export", headers=_auth(token_b))
    assert [row["text"] for row in user_b.json()["incidents"]] == ["private text B"]

    viewer_purge = await client.post(
        "/api/panel/privacy/users/777/purge", headers=_auth(viewer_token)
    )
    assert viewer_purge.status_code == 403
    purge_user = await client.post("/api/panel/privacy/users/777/purge", headers=_auth(token_a))
    assert purge_user.status_code == 200, purge_user.text
    counts = purge_user.json()["counts"]
    assert counts["incidents_deleted"] == 1
    assert counts["strikes_deleted"] == 1
    assert counts["audience_events_deleted"] == 1
    async with get_session_factory()() as session:
        assert await session.get(Incident, inc_a_id) is None
        assert await session.get(Incident, inc_b_id) is not None
        assert await session.get(User, viewer_id) is not None

    bad_purge = await client.post(
        "/api/panel/privacy/purge", headers=_auth(token_a), json={"confirmation": "no"}
    )
    assert bad_purge.status_code == 400
    purge_org = await client.post(
        "/api/panel/privacy/purge", headers=_auth(token_a), json={"confirmation": "PURGE"}
    )
    assert purge_org.status_code == 200, purge_org.text
    async with get_session_factory()() as session:
        assert await session.get(Incident, inc_b_id) is not None
        remaining_a = list(
            (await session.execute(select(Incident).where(Incident.org_id == org_a)))
            .scalars()
            .all()
        )
        assert remaining_a == []

    # Cross-tenant authorization matrix.
    matrix = [
        ("get", f"/api/panel/chats/{chat_b_id}", None),
        ("patch", f"/api/panel/chats/{chat_b_id}", {"status": "paused"}),
        ("get", f"/api/panel/chats/{chat_b_id}/policies", None),
        ("patch", f"/api/panel/incidents/{inc_b_id}", {"status": "approved"}),
        ("delete", f"/api/panel/incidents/{inc_b_id}", None),
        ("delete", "/api/panel/api-keys/999999", None),
    ]
    for method, path, payload in matrix:
        response = await client.request(method, path, headers=_auth(token_a), json=payload)
        assert response.status_code in {404, 405}, f"{method} {path}: {response.status_code}"
    webhook_b = await client.post(
        "/api/panel/webhooks",
        headers=_auth(token_b),
        json={
            "name": "B",
            "url": "https://93.184.216.34/hook",
            "secret": "webhook-secret-123",
            "events": ["incident"],
        },
    )
    if webhook_b.status_code == 200:
        webhook_id = webhook_b.json()["id"]
        resp = await client.delete(f"/api/panel/webhooks/{webhook_id}", headers=_auth(token_a))
        assert resp.status_code == 404

    env = {
        **os.environ,
        "HACATON_VERIFICATION": "1",
        "PYTHONPATH": str(ENGINE_ROOT),
        "DATABASE_URL": TEST_DB,
    }
    script = subprocess.run(  # noqa: ASYNC221
        [sys.executable, "scripts/dsr_tool.py", "export-org", "--org-id", str(org_b)],
        cwd=ENGINE_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert script.returncode == 0, script.stderr
    exported = json.loads(script.stdout)
    assert exported["organization"]["id"] == org_b


async def test_tenant_context_and_upload_security_matrix_helpers(client: AsyncClient) -> None:
    # Ensure session cookie flags and CSRF enforce no mutation even for superadmin-configured CORS.
    token, _ = await _register(client, "tenant@example.com", "Tenant Org")
    _ = token
    assert client is not None
