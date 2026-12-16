"""Identity gates, SMTP boundary and persisted challenge lifecycle."""

import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from app.cache.base import MemoryCache, set_cache
from app.config import get_settings
from app.core.security import verify_password
from app.db import get_session_factory
from app.models.entities import AuthOtp
from app.services import email_otp
from tests.conftest import INTERNAL_HEADERS

AUTH = "/api/panel/auth"
VERIFY = AUTH + "/email/verify"
RESET = AUTH + "/password/reset"
EMAIL = "first@example.com"


async def register(client: AsyncClient, email: str = EMAIL) -> dict[str, str]:
    response = await client.post(
        AUTH + "/register",
        json={
            "email": email,
            "password": "test-pass-12345",
            "name": "Test",
            "org_name": "Test",
            "telegram_id": 202020,
            "email_verified": True,
        },
    )
    assert response.status_code == 200
    return {"Authorization": f"Bearer {response.json()['token']}"}


async def test_identity_gates(client: AsyncClient, mailbox: dict[str, str]) -> None:
    headers = await register(client)
    me = (await client.get("/api/panel/me", headers=headers)).json()
    assert not me["onboarding_complete"] and not me["user"]["telegram_verified"]
    assert not me["user"]["email_verified"]
    for path in ("organizations", "chats", "auth/sessions", "privacy/export"):
        assert (await client.get("/api/panel/" + path, headers=headers)).status_code == 403
    progress = await client.get("/api/panel/onboarding/progress", headers=headers)
    assert progress.json()["next_step"]["key"] == "email_verified"
    issued = await client.post(
        "/internal/auth/code/issue", headers=INTERNAL_HEADERS, json={"telegram_id": 202020}
    )
    payload = {"code": issued.json()["code"]}
    assert (
        await client.post(AUTH + "/telegram/code", headers=headers, json=payload)
    ).status_code == 403
    assert (await client.post(VERIFY + "/request", headers=headers)).json() == {"sent": True}
    code = mailbox[EMAIL]
    assert len(code) == 6 and code.isdigit()
    async with get_session_factory()() as session:
        row = await session.scalar(select(AuthOtp))
        assert row and row.digest and row.digest != code
        assert verify_password(f"verify:{EMAIL}:{code}", row.digest)
        assert row.expires_at - row.sent_at == timedelta(minutes=10)
    assert (await client.post(VERIFY + "/request", headers=headers)).status_code == 429
    other = await register(client, "other@example.com")
    assert (await client.post(VERIFY, headers=other, json={"code": code})).status_code == 401
    reset = {"email": EMAIL, "code": code, "new_password": "next-test-76543"}
    assert (await client.post(RESET, json=reset)).status_code == 401
    results = await asyncio.gather(
        *(client.post(VERIFY, headers=headers, json={"code": code}) for _ in range(2))
    )
    assert sorted(r.status_code for r in results) == [200, 401]
    assert (await client.get("/api/panel/organizations", headers=headers)).status_code == 403
    assert (await client.post(AUTH + "/telegram/code", headers=headers, json=payload)).json()[
        "linked"
    ]
    assert (await client.get("/api/panel/me", headers=headers)).json()["onboarding_complete"]
    assert (await client.get("/api/panel/organizations", headers=headers)).status_code == 200
    assert (await client.post(AUTH + "/logout", headers=other)).status_code == 200


async def test_recovery_uniform_and_atomic(client: AsyncClient, mailbox: dict[str, str]) -> None:
    headers = await register(client)
    for email in ("unknown@example.com", EMAIL.upper()):
        r = await client.post(RESET + "/request", json={"email": email})
        assert r.status_code == 200 and r.json() == {"ok": True}
        assert (
            await client.post(RESET + "/request", json={"email": email.lower()})
        ).status_code == 429
    assert list(mailbox) == [EMAIL]
    data = {"email": EMAIL, "code": mailbox[EMAIL], "new_password": "next-test-76543"}
    assert (
        await client.post(VERIFY, headers=headers, json={"code": mailbox[EMAIL]})
    ).status_code == 401
    results = await asyncio.gather(*(client.post(RESET, json=data) for _ in range(2)))
    assert sorted(r.status_code for r in results) == [200, 401]
    assert (await client.get("/api/panel/me", headers=headers)).status_code == 401


async def test_expiry_retry_budget_and_replacement(
    client: AsyncClient, mailbox: dict[str, str]
) -> None:
    headers = await register(client)
    await client.post(VERIFY + "/request", headers=headers)
    first = mailbox[EMAIL]
    async with get_session_factory().begin() as session:
        row = await session.scalar(select(AuthOtp))
        assert row
        row.sent_at -= timedelta(minutes=11)
        row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    assert (await client.post(VERIFY, headers=headers, json={"code": first})).status_code == 401
    set_cache(MemoryCache())
    await client.post(VERIFY + "/request", headers=headers)
    second = mailbox[EMAIL]
    wrong = f"{(int(second) + 1) % 1_000_000:06d}"
    for _ in range(5):
        assert (await client.post(VERIFY, headers=headers, json={"code": wrong})).status_code == 401
    set_cache(MemoryCache())
    assert (await client.post(VERIFY, headers=headers, json={"code": second})).status_code == 401
    assert (await client.post(VERIFY + "/request", headers=headers)).status_code == 429


async def test_unavailable_and_redaction(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    headers = await register(client)
    assert (await client.post(VERIFY + "/request", headers=headers)).status_code == 503
    assert (await client.post(RESET + "/request", json={"email": EMAIL})).status_code == 503
    invalid = await client.post(
        RESET, json={"email": EMAIL, "new_password": "private", "code": "not-code"}
    )
    assert (
        invalid.status_code == 422
        and "private" not in invalid.text
        and "not-code" not in invalid.text
    )
    cfg = get_settings()
    monkeypatch.setattr(cfg, "smtp_host", "localhost")
    monkeypatch.setattr(cfg, "smtp_from", "sender@example.com")
    monkeypatch.setattr(email_otp, "send_mail", MagicMock(side_effect=OSError("sensitive")))
    failed = await client.post(VERIFY + "/request", headers=headers)
    assert failed.status_code == 503 and "sensitive" not in failed.text
    assert (await client.post(RESET + "/request", json={"email": EMAIL})).json() == {"ok": True}
    async with get_session_factory()() as session:
        assert await session.scalar(select(AuthOtp)) is None


@pytest.mark.parametrize("port", [465, 587])
def test_smtp_transport(monkeypatch: pytest.MonkeyPatch, port: int) -> None:
    cfg = get_settings()
    for key, value in {
        "smtp_host": "mail.example.com",
        "smtp_from": "sender@example.com",
        "smtp_user": "sender",
        "smtp_password": "fixture",
        "smtp_use_tls": True,
        "smtp_port": port,
    }.items():
        monkeypatch.setattr(cfg, key, value)
    smtp = MagicMock()
    monkeypatch.setattr(email_otp.smtplib, "SMTP_SSL", smtp if port == 465 else None)
    monkeypatch.setattr(email_otp.smtplib, "SMTP", smtp if port == 587 else None)
    email_otp.require_smtp()
    email_otp.send_mail(EMAIL, "reset", "012345")
    connection = smtp.return_value.__enter__.return_value
    assert connection.starttls.called == (port == 587)
    connection.login.assert_called_once_with(cfg.smtp_user, cfg.smtp_password)
    message = connection.send_message.call_args.args[0]
    assert message["To"] == EMAIL and "012345" in message.get_content()
