"""Purpose-bound email verification and recovery challenges."""

import asyncio
import hashlib
import secrets
import smtplib
import ssl
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from typing import Literal

from fastapi import HTTPException, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cache.base import get_cache
from app.config import get_settings
from app.core.security import hash_password, verify_password
from app.db import get_session_factory
from app.models.entities import AuthOtp, User

Purpose = Literal["verify", "reset"]


def require_smtp() -> None:
    cfg = get_settings()
    if (
        not cfg.smtp_host.strip()
        or not cfg.smtp_from.strip()
        or not 1 <= cfg.smtp_port <= 65535
        or bool(cfg.smtp_user) != bool(cfg.smtp_password)
        or (
            not cfg.smtp_use_tls
            and (cfg.smtp_host not in {"localhost", "127.0.0.1", "::1"} or cfg.smtp_user)
        )
    ):
        raise HTTPException(503, "Отправка писем не настроена (SMTP)")


def send_mail(email: str, purpose: Purpose, code: str) -> None:
    cfg = get_settings()
    msg = EmailMessage()
    msg["From"] = cfg.smtp_from
    msg["To"] = email
    title = "Подтверждение email" if purpose == "verify" else "Восстановление пароля"
    msg["Subject"] = f"{cfg.brand_name}: {title}"
    msg.set_content(f"{title}. Код: {code}\nДействует 10 минут. Никому не сообщайте код.")
    implicit = cfg.smtp_use_tls and cfg.smtp_port == 465
    with (
        smtplib.SMTP_SSL(
            cfg.smtp_host, cfg.smtp_port, timeout=8, context=ssl.create_default_context()
        )
        if implicit
        else smtplib.SMTP(cfg.smtp_host, cfg.smtp_port, timeout=8)
    ) as smtp:
        if cfg.smtp_use_tls and not implicit:
            smtp.starttls(context=ssl.create_default_context())
        if cfg.smtp_user:
            smtp.login(cfg.smtp_user, cfg.smtp_password)
        smtp.send_message(msg, to_addrs=[email])


async def throttle(request: Request, email: str, purpose: Purpose, *, sending: bool) -> None:
    cache = get_cache()
    address = hashlib.sha256(email.encode()).hexdigest()
    ip = request.client.host if request.client else "unknown"
    action = "send" if sending else "check"
    for key, seconds, maximum in (
        (f"ip:{ip}", 600, 20 if sending else 60),
        (f"address:{address}", 3600, 5 if sending else 20),
        (f"burst:{address}", 60, 1 if sending else 10),
    ):
        if await cache.incr(f"otp:{purpose}:{action}:{key}", seconds) > maximum:
            raise HTTPException(429, "Слишком много попыток, попробуйте позже")


async def issue(
    session: AsyncSession, email: str, purpose: Purpose, user_id: int | None = None
) -> User | None:
    # Serialize first issue, replacement and redemption on the same account lock.
    user = await session.scalar(
        select(User)
        .where(User.email == email)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if user is None or not user.password_hash or (purpose == "verify" and user.id != user_id):
        return None
    row = await session.get(AuthOtp, (user.id, purpose))
    now = datetime.now(UTC)
    if row is not None and row.sent_at + timedelta(minutes=1) > now:
        raise HTTPException(429, "Повторите через минуту")
    if row is None:
        row = AuthOtp(user_id=user.id, purpose=purpose)
        session.add(row)
    code = f"{secrets.randbelow(1_000_000):06d}"
    row.digest = await asyncio.to_thread(hash_password, f"{purpose}:{email}:{code}")
    row.sent_at = now
    row.expires_at = now + timedelta(minutes=10)
    row.attempts = 0
    try:
        await asyncio.wait_for(asyncio.to_thread(send_mail, email, purpose, code), timeout=20)
    except Exception:
        raise HTTPException(503, "Не удалось отправить письмо. Попробуйте позже") from None
    return user


async def send_recovery(email: str) -> None:
    # Resolve the address only after returning the uniform public response.
    from app.services.stats import audit

    async with get_session_factory().begin() as session:
        try:
            user = await issue(session, email, "reset")
        except HTTPException:
            await session.rollback()
            return
        if user:
            await audit(
                session, org_id=None, actor_user_id=user.id, action="auth.password_reset_request"
            )


async def consume(
    session: AsyncSession, email: str, purpose: Purpose, code: str, user_id: int | None = None
) -> User:
    user = await session.scalar(
        select(User)
        .where(User.email == email)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if user and (purpose == "reset" or user.id == user_id):
        row = await session.get(AuthOtp, (user.id, purpose))
        if row and row.digest and row.expires_at > datetime.now(UTC):
            if await asyncio.to_thread(verify_password, f"{purpose}:{email}:{code}", row.digest):
                row.digest = None
                return user
            row.attempts += 1
            if row.attempts >= 5:
                row.digest = None
            await session.commit()
    raise HTTPException(401, "Код неверен или истёк")
