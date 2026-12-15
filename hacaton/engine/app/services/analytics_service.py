"""BYOK-аналитика: TGStat API, VK Stats, безопасный HTTP, кеш, импорт/экспорт."""

from __future__ import annotations

import contextlib
import csv
import io
import json
import math
import re
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

import httpx
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cache.base import Cache
from app.core.circuit_breaker import get_circuit_breaker
from app.core.security import decrypt_secret
from app.models.entities import (
    AnalyticsMetric,
    AudienceEvent,
    ChatDailyStat,
    Incident,
    Organization,
)
from app.pipeline.normalize import mask_pii

ALLOWED_ANALYTICS_HOSTS: frozenset[str] = frozenset({"api.tgstat.ru", "api.vk.com"})
ANALYTICS_TIMEOUT_SECONDS = 4.0
ANALYTICS_CACHE_TTL_SECONDS = 900
ANALYTICS_BREAKER_FAILURE_THRESHOLD = 5
ANALYTICS_BREAKER_RECOVERY_SECONDS = 30.0
ANALYTICS_FAILURE_STATUSES = frozenset(
    {
        "timeout",
        "unavailable",
        "rate_limited",
        "http_error",
        "redirect_blocked",
        "invalid_json",
        "auth_error",
        "api_error",
    }
)
VK_API_VERSION = "5.199"
TGSTAT_BASE_URL = "https://api.tgstat.ru"
VK_API_BASE_URL = "https://api.vk.com/method"
TGSTAT_CHANNEL_RE = re.compile(r"^(?:@?[A-Za-z0-9_-]{3,100}|-?\d{3,20})$")
SECRET_PARAM_KEYS = frozenset({"token", "access_token"})

METRIC_ALIASES: dict[str, tuple[str, ...]] = {
    "views": ("views", "views_total", "views_count", "просмотры"),
    "reach": ("reach", "coverage", "reach_count", "охват"),
    "subscribers": (
        "subscribers",
        "subscribers_count",
        "members",
        "members_count",
        "подписчики",
    ),
    "mentions": ("mentions", "mentions_count", "упоминания"),
}
DAY_KEYS = ("day", "date", "stat_date", "day_date", "дата", "день")


def is_allowed_analytics_url(url: str) -> bool:
    try:
        parsed = urlsplit(url)
    except ValueError:
        return False
    if parsed.scheme != "https" or parsed.username or parsed.password:
        return False
    if parsed.hostname not in ALLOWED_ANALYTICS_HOSTS:
        return False
    return parsed.port in (None, 443)


def prepare_external_params(params: dict[str, Any]) -> dict[str, Any]:
    cleaned: dict[str, Any] = {}
    for key, value in params.items():
        if value is None:
            continue
        if key in SECRET_PARAM_KEYS:
            cleaned[key] = str(value)
        elif isinstance(value, str):
            cleaned[key] = mask_pii(value)[:300]
        else:
            cleaned[key] = value
    return cleaned


async def http_get_json(
    url: str,
    params: dict[str, Any],
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    if not is_allowed_analytics_url(url):
        return {"status": "blocked"}
    clean_params = prepare_external_params(params)
    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(ANALYTICS_TIMEOUT_SECONDS),
            follow_redirects=False,
            transport=transport,
        ) as client:
            response = await client.get(url, params=clean_params)
    except httpx.TimeoutException:
        return {"status": "timeout"}
    except httpx.HTTPError:
        return {"status": "unavailable"}
    if response.status_code == 429:
        return {"status": "rate_limited"}
    if response.status_code in {401, 403}:
        return {"status": "auth_error"}
    if 300 <= response.status_code < 400:
        return {"status": "redirect_blocked"}
    if response.status_code >= 400:
        return {"status": "http_error", "code": response.status_code}
    try:
        return {"status": "ok", "data": response.json()}
    except ValueError:
        return {"status": "invalid_json"}


def _parse_day(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.astimezone(UTC).strftime("%Y-%m-%d")
    text = str(value).strip()
    if not text:
        return None
    if text.isdigit() and len(text) in {10, 13}:
        timestamp = int(text)
        if len(text) == 13:
            timestamp //= 1000
        with contextlib.suppress(ValueError, OSError):
            return datetime.fromtimestamp(timestamp, UTC).strftime("%Y-%m-%d")
        return None
    match = re.search(r"\d{4}-\d{2}-\d{2}", text)
    if not match:
        return None
    day = match.group(0)
    try:
        datetime.strptime(day, "%Y-%m-%d")
    except ValueError:
        return None
    return day


def _number(value: Any) -> int | float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        number = float(value)
    else:
        text = str(value).strip().replace(" ", "").replace(",", ".")
        if not text:
            return None
        try:
            number = float(text)
        except ValueError:
            return None
    if math.isnan(number) or math.isinf(number):
        return None
    return int(number) if number.is_integer() else round(number, 4)


def _response_items(data: Any) -> list[dict[str, Any]]:
    response = data.get("response") if isinstance(data, dict) else data
    if isinstance(response, list):
        return [item for item in response if isinstance(item, dict)]
    if isinstance(response, dict):
        for key in ("items", "data", "days", "stats", "daily", "list"):
            value = response.get(key)
            if isinstance(value, list):
                return [item for item in value if isinstance(item, dict)]
        return [response]
    return []


def _extract_metrics(raw: dict[str, Any], aliases: dict[str, tuple[str, ...]]) -> dict[str, Any]:
    metrics: dict[str, Any] = {}
    lowered = {str(key).lower(): value for key, value in raw.items()}
    for target, keys in aliases.items():
        for key in keys:
            if key.lower() in lowered:
                number = _number(lowered[key.lower()])
                if number is not None:
                    metrics[target] = number
                    break
    return metrics


def normalize_items(data: Any, *, source: str) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    today = datetime.now(UTC).strftime("%Y-%m-%d")
    for raw in _response_items(data):
        metrics = _extract_metrics(raw, METRIC_ALIASES)
        day = None
        for key in DAY_KEYS:
            candidate = raw.get(key) or raw.get(key.title())
            day = _parse_day(candidate)
            if day:
                break
        if day is None and metrics:
            day = today
        if day is None:
            continue
        items.append({"day": day, "metrics": metrics, "source": source})
    return items


async def fetch_tgstat_analytics(
    cache: Cache,
    *,
    org_id: int,
    api_key: str,
    channel: str | None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    if not api_key or not channel:
        return {
            "source": "tgstat",
            "status": "not_configured",
            "cached": False,
            "items": [],
            "fallback": "manual",
        }
    cleaned_channel = str(channel).strip()
    if not TGSTAT_CHANNEL_RE.match(cleaned_channel):
        return {
            "source": "tgstat",
            "status": "invalid_channel",
            "cached": False,
            "items": [],
            "fallback": "manual",
        }
    scoped = cache.scope(org_id=org_id)
    cache_key = f"analytics:tgstat:{cleaned_channel}"
    cached = await scoped.get(cache_key)
    if isinstance(cached, dict):
        result = dict(cached)
        result["cached"] = True
        return result
    breaker = get_circuit_breaker(
        "tgstat",
        failure_threshold=ANALYTICS_BREAKER_FAILURE_THRESHOLD,
        recovery_timeout=ANALYTICS_BREAKER_RECOVERY_SECONDS,
    )
    if not breaker.allow_request():
        return {
            "source": "tgstat",
            "status": "circuit_open",
            "cached": False,
            "items": [],
            "fallback": "manual",
            "error_code": None,
        }
    response = await http_get_json(
        f"{TGSTAT_BASE_URL}/channels/stat",
        {"token": api_key, "channelId": cleaned_channel},
        transport=transport,
    )
    if response.get("status") != "ok":
        status = str(response.get("status"))
        if status in ANALYTICS_FAILURE_STATUSES:
            breaker.record_failure()
        return {
            "source": "tgstat",
            "status": status,
            "cached": False,
            "items": [],
            "fallback": "manual",
            "error_code": response.get("code"),
        }
    data = response.get("data")
    if isinstance(data, dict) and str(data.get("status") or "").lower() in {"error", "fail"}:
        breaker.record_failure()
        return {
            "source": "tgstat",
            "status": "api_error",
            "cached": False,
            "items": [],
            "fallback": "manual",
        }
    breaker.record_success()
    items = normalize_items(data, source="tgstat")
    mentions_items: list[dict[str, Any]] = []
    mentions_total: int | float | None = None
    mentions_response = await http_get_json(
        f"{TGSTAT_BASE_URL}/channels/mentions",
        {"token": api_key, "channelId": cleaned_channel, "limit": 50},
        transport=transport,
    )
    if mentions_response.get("status") == "ok":
        mentions_data = mentions_response.get("data")
        mentions_items = normalize_items(mentions_data, source="tgstat_mentions")
        response_obj = (
            mentions_data.get("response") if isinstance(mentions_data, dict) else mentions_data
        )
        if isinstance(response_obj, dict):
            for key in ("total", "count", "total_count"):
                number = _number(response_obj.get(key))
                if number is not None:
                    mentions_total = number
                    break
        if mentions_total is None:
            mentions_total = len(_response_items(mentions_data))
    result = {
        "source": "tgstat",
        "status": "ok",
        "cached": False,
        "items": items,
        "mentions_items": mentions_items,
        "mentions_total": mentions_total,
        "fallback": "manual",
        "fetched_at": datetime.now(UTC).isoformat(),
    }
    with contextlib.suppress(Exception):
        await scoped.set(cache_key, result, ANALYTICS_CACHE_TTL_SECONDS)
    return result


def _vk_error_status(data: Any) -> tuple[str, int | None]:
    if not isinstance(data, dict):
        return "api_error", None
    error = data.get("error")
    if not isinstance(error, dict):
        return "api_error", None
    raw_code = error.get("error_code")
    try:
        code = int(str(raw_code)) if raw_code is not None else None
    except (TypeError, ValueError):
        code = None
    if code == 6:
        return "rate_limited", code
    if code == 5:
        return "auth_error", code
    if code in {15, 27, 100}:
        return "access_denied", code
    return "api_error", code


async def fetch_vk_analytics(
    cache: Cache,
    *,
    org_id: int,
    group_id: str | None,
    token: str,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    if not group_id or not token:
        return {
            "source": "vk",
            "status": "not_configured",
            "cached": False,
            "items": [],
            "members": None,
        }
    cleaned_group = str(group_id).strip().lstrip("-")
    if not cleaned_group.isdigit():
        return {
            "source": "vk",
            "status": "invalid_group",
            "cached": False,
            "items": [],
        }
    scoped = cache.scope(org_id=org_id)
    cache_key = f"analytics:vk:{cleaned_group}"
    cached = await scoped.get(cache_key)
    if isinstance(cached, dict):
        result = dict(cached)
        result["cached"] = True
        return result
    breaker = get_circuit_breaker(
        "vk",
        failure_threshold=ANALYTICS_BREAKER_FAILURE_THRESHOLD,
        recovery_timeout=ANALYTICS_BREAKER_RECOVERY_SECONDS,
    )
    if not breaker.allow_request():
        return {
            "source": "vk",
            "status": "circuit_open",
            "cached": False,
            "items": [],
            "fallback": "manual",
            "error_code": None,
        }
    stats_response = await http_get_json(
        f"{VK_API_BASE_URL}/stats.get",
        {
            "group_id": cleaned_group,
            "access_token": token,
            "v": VK_API_VERSION,
            "interval": "day",
            "intervals_count": 30,
        },
        transport=transport,
    )
    if stats_response.get("status") != "ok":
        status_str = str(stats_response.get("status"))
        if status_str in ANALYTICS_FAILURE_STATUSES:
            breaker.record_failure()
        return {
            "source": "vk",
            "status": status_str,
            "cached": False,
            "items": [],
            "fallback": "manual",
            "error_code": stats_response.get("code"),
        }
    stats_data = stats_response.get("data")
    if isinstance(stats_data, dict) and "error" in stats_data:
        status, code = _vk_error_status(stats_data)
        if status in ANALYTICS_FAILURE_STATUSES:
            breaker.record_failure()
        return {
            "source": "vk",
            "status": status,
            "cached": False,
            "items": [],
            "fallback": "manual",
            "error_code": code,
        }
    breaker.record_success()
    items = normalize_items(stats_data, source="vk")
    members: int | float | None = None
    group_response = await http_get_json(
        f"{VK_API_BASE_URL}/groups.getById",
        {
            "group_id": cleaned_group,
            "access_token": token,
            "v": VK_API_VERSION,
            "fields": "members_count",
        },
        transport=transport,
    )
    if group_response.get("status") == "ok":
        group_data = group_response.get("data")
        if isinstance(group_data, dict) and "error" not in group_data:
            raw_groups = group_data.get("response")
            groups = raw_groups.get("groups") if isinstance(raw_groups, dict) else raw_groups
            if isinstance(groups, list) and groups and isinstance(groups[0], dict):
                members = _number(groups[0].get("members_count"))
            elif isinstance(groups, list) and groups:
                members = None
            elif isinstance(groups, dict):
                members = _number(groups.get("members_count"))
    result = {
        "source": "vk",
        "status": "ok",
        "cached": False,
        "items": items,
        "members": members,
        "fetched_at": datetime.now(UTC).isoformat(),
    }
    with contextlib.suppress(Exception):
        await scoped.set(cache_key, result, ANALYTICS_CACHE_TTL_SECONDS)
    return result


def normalize_import_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for raw in rows:
        if not isinstance(raw, dict):
            continue
        metrics_candidate = raw.get("metrics")
        source: dict[str, Any] = metrics_candidate if isinstance(metrics_candidate, dict) else raw
        day = None
        for key in DAY_KEYS:
            if isinstance(raw.get(key), str):
                day = _parse_day(raw.get(key))
                if day:
                    break
        if day is None:
            for key in DAY_KEYS:
                if isinstance(source.get(key), str):
                    day = _parse_day(source.get(key))
                    if day:
                        break
        if day is None:
            raise ValueError("У каждой строки должен быть день в формате YYYY-MM-DD")
        metrics = _extract_metrics(source, METRIC_ALIASES)
        result.append({"day": day, "metrics": metrics})
    if len(result) > 5000:
        raise ValueError("Слишком много строк для импорта (максимум 5000)")
    return result


def parse_analytics_import(raw: str, fmt: str) -> list[dict[str, Any]]:
    text = raw.lstrip("\ufeff").strip()
    if not text:
        raise ValueError("Пустые данные")
    if fmt == "json":
        try:
            data = json.loads(text)
        except ValueError as exc:
            raise ValueError("Некорректный JSON") from exc
        if isinstance(data, dict):
            for key in ("items", "rows", "data"):
                if isinstance(data.get(key), list):
                    data = data[key]
                    break
            else:
                data = [data]
        if not isinstance(data, list):
            raise ValueError("JSON должен содержать список строк")
        rows = [item for item in data if isinstance(item, dict)]
    elif fmt == "csv":
        reader = csv.DictReader(io.StringIO(text))
        if not reader.fieldnames:
            raise ValueError("CSV без заголовка")
        rows = []
        for raw_row in reader:
            clean: dict[str, Any] = {}
            for key, value in raw_row.items():
                if key is None:
                    continue
                clean[key.strip().lower()] = value
            rows.append(clean)
    else:
        raise ValueError("Поддерживаются только csv и json")
    normalized = normalize_import_rows(rows)
    if not normalized:
        raise ValueError("Нет строк для импорта")
    return normalized


async def store_manual_metrics(
    session: AsyncSession,
    *,
    org_id: int,
    rows: list[dict[str, Any]],
    source: str = "manual",
) -> int:
    days = sorted({row["day"] for row in rows})
    existing_rows = list(
        (
            await session.execute(
                select(AnalyticsMetric).where(
                    AnalyticsMetric.org_id == org_id,
                    AnalyticsMetric.source == source,
                    AnalyticsMetric.day.in_(days),
                )
            )
        )
        .scalars()
        .all()
    )
    existing = {row.day: row for row in existing_rows}
    count = 0
    for row in rows:
        day = row["day"]
        metrics = dict(row.get("metrics") or {})
        record = existing.get(day)
        if record is None:
            record = AnalyticsMetric(
                org_id=org_id,
                source=source,
                day=day,
                metrics=metrics,
            )
            session.add(record)
            existing[day] = record
        else:
            merged = dict(record.metrics or {})
            merged.update(metrics)
            record.metrics = merged
        count += 1
    await session.flush()
    return count


async def get_analytics_overview(
    session: AsyncSession,
    cache: Cache,
    org: Organization,
    *,
    days: int = 7,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    days = max(1, min(int(days), 90))
    today = datetime.now(UTC).date()
    start_date = today - timedelta(days=days - 1)
    start_day = start_date.strftime("%Y-%m-%d")
    start_dt = datetime.combine(start_date, datetime.min.time(), tzinfo=UTC)
    rows_map: dict[str, dict[str, Any]] = {}
    for offset in range(days):
        day = (start_date + timedelta(days=offset)).strftime("%Y-%m-%d")
        rows_map[day] = {
            "day": day,
            "messages": 0,
            "incidents": 0,
            "llm_calls": 0,
            "llm_cost_micros": 0,
            "joins": 0,
            "leaves": 0,
            "join_requests": 0,
            "blocked": 0,
            "raids": 0,
            "views": None,
            "reach": None,
            "subscribers": None,
            "mentions": None,
            "source": "internal",
        }

    stats_rows = list(
        (
            await session.execute(
                select(ChatDailyStat).where(
                    ChatDailyStat.org_id == org.id,
                    ChatDailyStat.day >= start_day,
                )
            )
        )
        .scalars()
        .all()
    )
    for stat in stats_rows:
        target = rows_map.get(stat.day)
        if target is None:
            continue
        target["messages"] += int(stat.messages_total or 0)
        target["incidents"] += int(stat.incidents_total or 0)
        target["llm_calls"] += int(stat.llm_calls or 0)
        target["llm_cost_micros"] += int(stat.llm_cost_micros or 0)

    audience_rows = list(
        (
            await session.execute(
                select(AudienceEvent).where(
                    AudienceEvent.org_id == org.id,
                    AudienceEvent.joined_at >= start_dt,
                )
            )
        )
        .scalars()
        .all()
    )
    for event in audience_rows:
        moment = event.joined_at
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=UTC)
        day = moment.astimezone(UTC).strftime("%Y-%m-%d")
        target = rows_map.get(day)
        if target is None:
            continue
        if event.event_type in {"join", "chat_member"}:
            target["joins"] += 1
            if event.status in {"blocked", "raid", "captcha", "rejected"}:
                target["blocked"] += 1
            if event.status == "raid":
                target["raids"] += 1
        elif event.event_type == "leave":
            target["leaves"] += 1
        elif event.event_type == "join_request":
            target["join_requests"] += 1

    raid_incidents = list(
        (
            await session.execute(
                select(Incident).where(
                    Incident.org_id == org.id,
                    Incident.created_at >= start_dt,
                    Incident.source == "raid",
                )
            )
        )
        .scalars()
        .all()
    )
    for incident in raid_incidents:
        moment = incident.created_at
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=UTC)
        day = moment.astimezone(UTC).strftime("%Y-%m-%d")
        target = rows_map.get(day)
        if target is not None:
            target["raids"] += 1

    manual_rows = list(
        (
            await session.execute(
                select(AnalyticsMetric).where(
                    AnalyticsMetric.org_id == org.id,
                    AnalyticsMetric.day >= start_day,
                )
            )
        )
        .scalars()
        .all()
    )
    manual_days: set[str] = set()
    for record in manual_rows:
        target = rows_map.get(record.day)
        if target is None:
            continue
        metrics = record.metrics or {}
        for key in ("views", "reach", "subscribers", "mentions"):
            value = _number(metrics.get(key))
            if value is not None:
                target[key] = value
        target["source"] = record.source
        manual_days.add(record.day)

    settings_data = dict(org.analytics_settings or {})
    tgstat_key = decrypt_secret(org.tgstat_api_key_enc or "")
    tgstat_channel = settings_data.get("tgstat_channel")
    tgstat_enabled = bool(settings_data.get("tgstat_enabled", True))
    tgstat_result: dict[str, Any]
    if tgstat_enabled and tgstat_key and tgstat_channel:
        tgstat_result = await fetch_tgstat_analytics(
            cache,
            org_id=org.id,
            api_key=tgstat_key,
            channel=str(tgstat_channel),
            transport=transport,
        )
    elif not tgstat_key or not tgstat_channel:
        tgstat_result = {
            "source": "tgstat",
            "status": "not_configured",
            "cached": False,
            "items": [],
            "fallback": "manual",
        }
    else:
        tgstat_result = {
            "source": "tgstat",
            "status": "disabled",
            "cached": False,
            "items": [],
            "fallback": "manual",
        }
    vk_enabled = bool(settings_data.get("vk_stats_enabled", True))
    vk_token = decrypt_secret(org.vk_group_token_enc or "")
    if vk_enabled and org.vk_group_id and vk_token:
        vk_result = await fetch_vk_analytics(
            cache,
            org_id=org.id,
            group_id=org.vk_group_id,
            token=vk_token,
            transport=transport,
        )
    elif not org.vk_group_id or not vk_token:
        vk_result = {
            "source": "vk",
            "status": "not_configured",
            "cached": False,
            "items": [],
            "members": None,
        }
    else:
        vk_result = {
            "source": "vk",
            "status": "disabled",
            "cached": False,
            "items": [],
            "members": None,
        }
    external_sources: list[str] = []
    for result in (tgstat_result, vk_result):
        if result.get("status") not in {"ok", "not_configured", "disabled"}:
            continue
        if result.get("status") != "ok":
            continue
        source_name = str(result.get("source") or "")
        applied = False
        for item in result.get("items") or []:
            day = item.get("day")
            target = rows_map.get(str(day))
            if target is None:
                continue
            metrics = item.get("metrics") or {}
            for key in ("views", "reach", "subscribers", "mentions"):
                value = _number(metrics.get(key))
                if value is not None:
                    target[key] = value
            target["source"] = source_name
            applied = True
        if applied:
            external_sources.append(source_name)
    if tgstat_result.get("status") == "ok" and tgstat_result.get("mentions_total") is not None:
        today_row = rows_map.get(today.strftime("%Y-%m-%d"))
        if today_row is not None and today_row.get("mentions") is None:
            today_row["mentions"] = tgstat_result["mentions_total"]

    rows = [rows_map[day] for day in sorted(rows_map)]
    join_values = [row["joins"] for row in rows]
    avg_joins = sum(join_values) / len(join_values) if join_values else 0.0
    spike_threshold = max(3, math.ceil(avg_joins * 2)) if avg_joins > 0 else 3
    join_spike_days = [
        row["day"]
        for row in rows
        if row["joins"] >= spike_threshold or row["raids"] > 0 or row["blocked"] > 0
    ]
    antiraid_days = [row["day"] for row in rows if row["raids"] > 0 or row["blocked"] > 0]
    views_values = [row["views"] for row in rows if row["views"] is not None]
    avg_views = sum(views_values) / len(views_values) if views_values else 0.0
    external_spike_days = [
        row["day"]
        for row in rows
        if row["views"] is not None and avg_views > 0 and row["views"] >= avg_views * 1.5
    ]
    correlated_days = sorted(set(join_spike_days) & set(antiraid_days))
    join_external_correlated = sorted(set(join_spike_days) & set(external_spike_days))
    external_ok = bool(external_sources)
    tgstat_status = {
        "configured": bool(tgstat_key and tgstat_channel),
        "key_configured": bool(tgstat_key),
        "channel": str(tgstat_channel) if tgstat_channel else None,
        "enabled": tgstat_enabled,
        "status": tgstat_result.get("status"),
        "cached": bool(tgstat_result.get("cached")),
        "mentions_total": tgstat_result.get("mentions_total"),
    }
    vk_status = {
        "configured": bool(org.vk_group_id and vk_token),
        "group_id": org.vk_group_id,
        "token_configured": bool(vk_token),
        "enabled": vk_enabled,
        "status": vk_result.get("status"),
        "cached": bool(vk_result.get("cached")),
        "members": vk_result.get("members"),
    }
    return {
        "days": days,
        "rows": rows,
        "sources": {
            "tgstat": tgstat_status,
            "vk": vk_status,
            "manual": {"rows": len(manual_rows), "days": sorted(manual_days)},
            "fallback": "manual_csv" if not external_ok else "external",
            "external_active": external_sources,
        },
        "join_spikes": join_spike_days,
        "correlation": {
            "join_spike_days": join_spike_days,
            "antiraid_days": antiraid_days,
            "correlated_days": correlated_days,
            "external_spike_days": external_spike_days,
            "join_external_correlated_days": join_external_correlated,
            "has_antiraid_signal": bool(antiraid_days),
            "note": (
                "Всплески вступлений сопоставлены с анти-рейд событиями и внешними метриками"
                if rows
                else "Нет данных"
            ),
        },
    }


async def analytics_export_rows(
    session: AsyncSession,
    cache: Cache,
    org: Organization,
    *,
    days: int = 7,
    transport: httpx.AsyncBaseTransport | None = None,
) -> list[dict[str, Any]]:
    overview = await get_analytics_overview(session, cache, org, days=days, transport=transport)
    rows: list[dict[str, Any]] = []
    for row in overview["rows"]:
        rows.append(
            {
                "day": row["day"],
                "messages": row["messages"],
                "incidents": row["incidents"],
                "joins": row["joins"],
                "leaves": row["leaves"],
                "join_requests": row["join_requests"],
                "blocked": row["blocked"],
                "raids": row["raids"],
                "views": row["views"],
                "reach": row["reach"],
                "subscribers": row["subscribers"],
                "mentions": row["mentions"],
                "source": row["source"],
            }
        )
    return rows


async def events_export_rows(
    session: AsyncSession, *, org_id: int, days: int = 30
) -> list[dict[str, Any]]:
    days = max(1, min(int(days), 180))
    since = datetime.now(UTC) - timedelta(days=days)
    audience_rows = list(
        (
            await session.execute(
                select(AudienceEvent)
                .where(
                    AudienceEvent.org_id == org_id,
                    AudienceEvent.joined_at >= since,
                )
                .order_by(AudienceEvent.joined_at.desc())
                .limit(5000)
            )
        )
        .scalars()
        .all()
    )
    incident_rows = list(
        (
            await session.execute(
                select(Incident)
                .where(Incident.org_id == org_id, Incident.created_at >= since)
                .order_by(Incident.created_at.desc())
                .limit(5000)
            )
        )
        .scalars()
        .all()
    )
    events: list[dict[str, Any]] = []
    for row in audience_rows:
        events.append(
            {
                "timestamp": row.joined_at.isoformat(),
                "kind": "audience",
                "chat": row.external_chat_id,
                "user_id": row.platform_user_id,
                "username": row.username or "",
                "event_type": row.event_type,
                "status": row.status,
                "risk_score": row.risk_score,
                "category": "",
                "verdict": "",
            }
        )
    for row in incident_rows:
        events.append(
            {
                "timestamp": row.created_at.isoformat(),
                "kind": "incident",
                "chat": row.external_chat_id,
                "user_id": row.platform_user_id or "",
                "username": row.username or "",
                "event_type": row.source or "message",
                "status": row.status,
                "risk_score": row.score,
                "category": row.category or "",
                "verdict": row.verdict or "",
            }
        )
    events.sort(key=lambda item: str(item.get("timestamp") or ""), reverse=True)
    return events


async def analytics_counts(session: AsyncSession, *, org_id: int) -> dict[str, int]:
    manual_count = (
        await session.execute(
            select(func.count())
            .select_from(AnalyticsMetric)
            .where(AnalyticsMetric.org_id == org_id)
        )
    ).scalar_one()
    return {"manual_rows": int(manual_count or 0)}
