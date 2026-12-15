"""Исходящие HMAC-вебхуки: SSRF-защита, подпись, ретраи и журнал доставок."""

from __future__ import annotations

import json
import logging
import random
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.core.circuit_breaker import get_circuit_breaker
from app.core.security import decrypt_secret, sign_webhook_request
from app.models.entities import Webhook, WebhookDelivery
from app.pipeline.links import UnsafeUrlError, assert_safe_outbound_url, parse_url
from app.pipeline.normalize import mask_pii

logger = logging.getLogger(__name__)

ALLOWED_WEBHOOK_EVENTS: frozenset[str] = frozenset({"incident", "antiraid", "join_request"})
WEBHOOK_TIMEOUT_SECONDS = 5.0
WEBHOOK_MAX_ATTEMPTS = 3
WEBHOOK_RETRY_BACKOFF_SECONDS: tuple[int, ...] = (2, 10)
WEBHOOK_DELIVERY_TTL_DAYS = 14
WEBHOOK_SIGNATURE_HEADER = "X-EasyContur-Signature"
WEBHOOK_SECONDARY_SIGNATURE_HEADER = "X-EasyContur-Signature-Secondary"
WEBHOOK_TIMESTAMP_HEADER = "X-EasyContur-Timestamp"
WEBHOOK_EVENT_HEADER = "X-EasyContur-Event"
WEBHOOK_DELIVERY_HEADER = "X-EasyContur-Delivery"
WEBHOOK_IDEMPOTENCY_HEADER = "X-EasyContur-Idempotency"
WEBHOOK_SCHEMA_VERSION = "1.0"
WEBHOOK_PRESETS = frozenset({"generic", "slack", "discord"})
WEBHOOK_SCHEMA_HEADER = "X-EasyContur-Schema-Version"


class WebhookUrlError(ValueError):
    """URL вебхука не прошёл SSRF-проверку или allowlist."""


def _utc(moment: datetime | None = None) -> datetime:
    value = moment or datetime.now(UTC)
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value


def _normalize_allowed_host(entry: str) -> str:
    raw = entry.strip().lower()
    if not raw:
        return ""
    if "://" in raw:
        parsed = parse_url(raw)
        return parsed.host if parsed is not None else ""
    raw = raw.split("/", 1)[0]
    return raw.removeprefix("*.").removeprefix("www.").strip(".")


def _host_allowed(host: str, allowed: frozenset[str]) -> bool:
    if not allowed:
        return True
    normalized = host.lower().removeprefix("www.").strip(".")
    for entry in allowed:
        candidate = _normalize_allowed_host(entry)
        if not candidate:
            continue
        if normalized == candidate or normalized.endswith("." + candidate):
            return True
    return False


def validate_webhook_url(
    url: str,
    *,
    resolve_dns: bool = True,
    allowed_hosts: frozenset[str] | None = None,
) -> str:
    """Проверить URL вебхука: http/https, без userinfo/портов, не локальный IP, allowlist."""
    raw = (url or "").strip()
    if not raw:
        raise WebhookUrlError("URL вебхука обязателен")
    try:
        assert_safe_outbound_url(raw, resolve_dns=resolve_dns)
    except UnsafeUrlError as exc:
        raise WebhookUrlError(str(exc)) from exc
    parsed = parse_url(raw)
    if parsed is None or not parsed.host:
        raise WebhookUrlError("некорректный URL")
    hosts = allowed_hosts if allowed_hosts is not None else get_settings().allowed_webhook_host_set
    if not _host_allowed(parsed.host, hosts):
        raise WebhookUrlError("хост не входит в разрешённый список ALLOWED_WEBHOOK_HOSTS")
    return raw


def mask_webhook_payload(value: Any, depth: int = 0) -> Any:
    """Маскировать ПДн и отбросить секретные ключи перед внешней отправкой."""
    if depth > 4:
        return None
    if isinstance(value, str):
        return mask_pii(value)[:1000]
    if isinstance(value, dict):
        result: dict[str, Any] = {}
        for key, item in value.items():
            lowered = str(key).lower()
            if any(marker in lowered for marker in ("secret", "password", "token", "api_key")):
                continue
            result[str(key)] = mask_webhook_payload(item, depth + 1)
        return result
    if isinstance(value, list):
        return [mask_webhook_payload(item, depth + 1) for item in value[:100]]
    return value


def _alert_summary(event: str, payload: dict[str, Any]) -> str:
    parts = [f"[EasyContur] {event}"]
    for key in ("verdict", "category", "score", "incident_id", "chat_id"):
        value = payload.get(key)
        if value is not None:
            parts.append(f"{key}={value}")
    if payload.get("dry_run"):
        parts.append("dry_run=true")
    return " ".join(parts)


def build_webhook_body(
    event: str,
    payload: dict[str, Any],
    *,
    schema_version: str = WEBHOOK_SCHEMA_VERSION,
    preset: str = "generic",
) -> bytes:
    body: dict[str, Any] = {
        "schema_version": schema_version,
        "event": event,
        "data": payload,
    }
    normalized_preset = (preset or "generic").strip().lower()
    if normalized_preset == "slack":
        body["text"] = _alert_summary(event, payload)
    elif normalized_preset == "discord":
        body["content"] = _alert_summary(event, payload)
    return json.dumps(body, ensure_ascii=False).encode("utf-8")


async def enqueue_webhooks(
    session: AsyncSession,
    *,
    org_id: int,
    event: str,
    payload: dict[str, Any],
    network_id: int | None = None,
    now: datetime | None = None,
) -> list[WebhookDelivery]:
    """Поставить доставки для подходящих вебхуков организации/сетки в журнал."""
    moment = _utc(now)
    stmt = select(Webhook).where(Webhook.org_id == org_id, Webhook.enabled.is_(True))
    hooks = list((await session.execute(stmt)).scalars().all())
    deliveries: list[WebhookDelivery] = []
    for hook in hooks:
        events = list(hook.events or [])
        if event not in events and "all" not in events:
            continue
        if hook.network_id is not None and hook.network_id != network_id:
            continue
        try:
            validate_webhook_url(hook.url, resolve_dns=False)
        except WebhookUrlError as exc:
            logger.warning("Вебхук id=%s пропущен: %s", hook.id, exc)
            continue
        parsed = parse_url(hook.url)
        delivery = WebhookDelivery(
            webhook_id=hook.id,
            org_id=org_id,
            event=event,
            target_host=(parsed.host if parsed is not None else "")[:255],
            status="pending",
            attempts=0,
            max_attempts=WEBHOOK_MAX_ATTEMPTS,
            http_status=None,
            error="",
            payload=mask_webhook_payload(payload),
            next_attempt_at=moment,
            created_at=moment,
            expires_at=moment + timedelta(days=WEBHOOK_DELIVERY_TTL_DAYS),
        )
        session.add(delivery)
        deliveries.append(delivery)
    if deliveries:
        await session.flush()
        for delivery in deliveries:
            if delivery.id is not None and not delivery.idempotency_key:
                delivery.idempotency_key = f"delivery-{delivery.id}"
        await session.flush()
    return deliveries


def _backoff_seconds(attempt: int, *, rng: random.Random | None = None) -> float:
    index = min(max(attempt - 1, 0), len(WEBHOOK_RETRY_BACKOFF_SECONDS) - 1)
    base = float(WEBHOOK_RETRY_BACKOFF_SECONDS[index])
    jitter_ratio = max(0.0, min(0.9, float(get_settings().webhook_jitter_ratio)))
    if jitter_ratio <= 0:
        return base
    generator = rng or random
    factor = 1.0 + generator.uniform(-jitter_ratio, jitter_ratio)
    return max(0.1, base * factor)


async def process_pending_deliveries(
    session: AsyncSession,
    *,
    now: datetime | None = None,
    limit: int = 20,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, int]:
    """Доставить готовые вебхуки: подпись, таймаут, ретраи с backoff, журнал."""
    moment = _utc(now)
    stmt = (
        select(WebhookDelivery)
        .where(
            WebhookDelivery.status == "pending",
            WebhookDelivery.next_attempt_at <= moment,
        )
        .order_by(WebhookDelivery.id.asc())
        .limit(limit)
        .with_for_update(skip_locked=True)
    )
    rows = list((await session.execute(stmt)).scalars().all())
    processed = delivered = failed = 0
    for delivery in rows:
        webhook = await session.get(Webhook, delivery.webhook_id)
        if webhook is None or not webhook.enabled:
            delivery.status = "failed"
            delivery.error = "webhook_disabled"
            delivery.payload = {}
            delivery.last_attempt_at = moment
            failed += 1
            processed += 1
            continue
        secret = decrypt_secret(webhook.secret_enc)
        if not secret:
            if delivery.payload:
                delivery.payload_archive = dict(delivery.payload)
            delivery.status = "failed"
            delivery.error = "secret_missing"
            delivery.payload = {}
            delivery.last_attempt_at = moment
            failed += 1
            processed += 1
            continue
        try:
            validate_webhook_url(webhook.url, resolve_dns=True)
        except WebhookUrlError as exc:
            if delivery.payload:
                delivery.payload_archive = dict(delivery.payload)
            delivery.status = "failed"
            delivery.error = f"unsafe_url: {exc}"[:300]
            delivery.payload = {}
            delivery.last_attempt_at = moment
            failed += 1
            processed += 1
            continue
        breaker = get_circuit_breaker(
            f"webhook:{webhook.id}",
            failure_threshold=int(get_settings().webhook_breaker_failure_threshold or 5),
            recovery_timeout=float(get_settings().webhook_breaker_recovery_seconds or 60),
        )
        if not breaker.allow_request():
            delivery.error = "circuit_open"
            delivery.next_attempt_at = moment + timedelta(
                seconds=max(1.0, breaker.retry_after_seconds())
            )
            processed += 1
            await session.flush()
            continue

        secondary_secret = decrypt_secret(webhook.secret_secondary_enc or "")
        body = build_webhook_body(
            delivery.event,
            dict(delivery.payload or {}),
            schema_version=webhook.schema_version or WEBHOOK_SCHEMA_VERSION,
            preset=webhook.preset or "generic",
        )
        timestamp = str(int(moment.timestamp()))
        signature = sign_webhook_request(secret, timestamp, body)
        if not delivery.idempotency_key:
            delivery.idempotency_key = f"delivery-{delivery.id}"
        headers = {
            "Content-Type": "application/json",
            WEBHOOK_SCHEMA_HEADER: webhook.schema_version or WEBHOOK_SCHEMA_VERSION,
            WEBHOOK_SIGNATURE_HEADER: f"sha256={signature}",
            WEBHOOK_TIMESTAMP_HEADER: timestamp,
            WEBHOOK_EVENT_HEADER: delivery.event,
            WEBHOOK_DELIVERY_HEADER: str(delivery.id),
            WEBHOOK_IDEMPOTENCY_HEADER: delivery.idempotency_key,
            "Idempotency-Key": delivery.idempotency_key,
        }
        if secondary_secret:
            secondary_signature = sign_webhook_request(secondary_secret, timestamp, body)
            headers[WEBHOOK_SECONDARY_SIGNATURE_HEADER] = f"sha256={secondary_signature}"
        status_code: int | None = None
        error = ""
        ok = False
        try:
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(WEBHOOK_TIMEOUT_SECONDS),
                follow_redirects=False,
                transport=transport,
            ) as client:
                response = await client.post(webhook.url, content=body, headers=headers)
            status_code = int(response.status_code)
            if 200 <= status_code < 300:
                ok = True
            elif 300 <= status_code < 400:
                error = "redirect_blocked"
            else:
                error = f"http_{status_code}"
        except httpx.TimeoutException:
            error = "timeout"
        except httpx.HTTPError as exc:
            error = f"http_error: {type(exc).__name__}"
        except Exception as exc:
            error = f"delivery_error: {type(exc).__name__}"

        delivery.attempts = int(delivery.attempts or 0) + 1
        delivery.last_attempt_at = moment
        delivery.http_status = status_code
        processed += 1
        if ok:
            breaker.record_success()
            delivery.status = "delivered"
            delivery.delivered_at = moment
            delivery.error = ""
            delivery.payload = {}
            delivered += 1
        else:
            breaker.record_failure()
            delivery.error = error[:300]
            if delivery.attempts >= int(delivery.max_attempts or WEBHOOK_MAX_ATTEMPTS):
                if delivery.payload:
                    delivery.payload_archive = dict(delivery.payload)
                delivery.status = "failed"
                delivery.payload = {}
                failed += 1
            else:
                delivery.status = "pending"
                delivery.next_attempt_at = moment + timedelta(
                    seconds=_backoff_seconds(delivery.attempts)
                )
        await session.flush()
    return {"processed": processed, "delivered": delivered, "failed": failed}


async def requeue_delivery(
    session: AsyncSession,
    *,
    org_id: int,
    delivery_id: int,
    now: datetime | None = None,
) -> WebhookDelivery | None:
    moment = _utc(now)
    delivery = await session.get(WebhookDelivery, delivery_id)
    if delivery is None or delivery.org_id != org_id:
        return None
    payload = dict(delivery.payload_archive or delivery.payload or {})
    delivery.status = "pending"
    delivery.attempts = 0
    delivery.http_status = None
    delivery.error = ""
    delivery.next_attempt_at = moment
    delivery.last_attempt_at = None
    delivery.delivered_at = None
    delivery.payload = payload
    if not delivery.idempotency_key:
        delivery.idempotency_key = f"delivery-{delivery.id}"
    await session.flush()
    return delivery


async def purge_expired_deliveries(session: AsyncSession, *, now: datetime | None = None) -> int:
    moment = _utc(now)
    result = await session.execute(
        delete(WebhookDelivery).where(WebhookDelivery.expires_at <= moment)
    )
    await session.flush()
    rowcount = getattr(result, "rowcount", 0)
    return int(rowcount) if isinstance(rowcount, int) and rowcount > 0 else 0
