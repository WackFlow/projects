"""Prometheus/JSON-метрики и latency-гистограммы проверок."""

from __future__ import annotations

import time
from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.entities import (
    ActionExecution,
    ChatDailyStat,
    Incident,
    LlmSpendDaily,
    LlmUsageDaily,
    WebhookDelivery,
)
from app.services.llm_budget import utc_day

PROCESS_START = time.monotonic()
_LAYERS: Counter[tuple[str, str]] = Counter()
_CACHE_HITS: Counter[str] = Counter()
_DECISIONS: Counter[str] = Counter()

LATENCY_BUCKETS = (0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0)
CHECK_PATHS = frozenset({"/api/v1/check", "/api/v1/ingest", "/api/panel/playground/check"})
_LATENCY_BUCKET_COUNTS: dict[str, list[int]] = defaultdict(lambda: [0] * (len(LATENCY_BUCKETS) + 1))
_LATENCY_SUM: dict[str, float] = defaultdict(float)
_LATENCY_COUNT: Counter[str] = Counter()


def reset_metrics() -> None:
    _LAYERS.clear()
    _CACHE_HITS.clear()
    _DECISIONS.clear()
    _LATENCY_BUCKET_COUNTS.clear()
    _LATENCY_SUM.clear()
    _LATENCY_COUNT.clear()


def record_layer(layer: str, action: str) -> None:
    normalized_layer = str(layer).upper()
    normalized_action = str(action).lower()
    _LAYERS[(normalized_layer, normalized_action)] += 1
    _DECISIONS[normalized_action] += 1


def record_cache_hit(name: str) -> None:
    _CACHE_HITS[str(name)] += 1


def record_check_latency(path: str, seconds: float) -> None:
    if path not in CHECK_PATHS:
        return
    value = max(0.0, float(seconds))
    buckets = _LATENCY_BUCKET_COUNTS[path]
    for index, upper in enumerate(LATENCY_BUCKETS):
        if value <= upper:
            buckets[index] += 1
    buckets[-1] += 1
    _LATENCY_SUM[path] += value
    _LATENCY_COUNT[path] += 1


async def _scalar(session: AsyncSession, stmt: Any) -> int:
    value = await session.scalar(stmt)
    return int(value or 0)


def _escape_label(value: str) -> str:
    return value.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


async def snapshot(session: AsyncSession, *, now: datetime | None = None) -> dict[str, Any]:
    moment = now or datetime.now(UTC)
    day = utc_day(moment)
    action_rows = (
        await session.execute(
            select(ActionExecution.status, func.count()).group_by(ActionExecution.status)
        )
    ).all()
    actions = {str(status): int(count) for status, count in action_rows}
    oldest_pending_row = (
        await session.execute(
            select(func.min(ActionExecution.created_at)).where(
                ActionExecution.status.in_(("pending", "in_progress"))
            )
        )
    ).scalar()
    oldest_pending_seconds = (
        max(0.0, (moment - oldest_pending_row).total_seconds())
        if oldest_pending_row is not None
        else 0.0
    )
    delivery_rows = (
        await session.execute(
            select(WebhookDelivery.status, func.count()).group_by(WebhookDelivery.status)
        )
    ).all()
    deliveries = {str(status): int(count) for status, count in delivery_rows}
    oldest_delivery = (
        await session.execute(
            select(func.min(WebhookDelivery.created_at)).where(WebhookDelivery.status == "pending")
        )
    ).scalar()
    oldest_delivery_seconds = (
        max(0.0, (moment - oldest_delivery).total_seconds()) if oldest_delivery is not None else 0.0
    )
    clusters_today = await _scalar(
        session,
        select(func.coalesce(func.sum(ChatDailyStat.clusters_total), 0)).where(
            ChatDailyStat.day == day
        ),
    )
    campaigns_recent = await _scalar(
        session,
        select(func.count(func.distinct(Incident.cluster_id))).where(
            Incident.created_at >= moment - timedelta(days=30),
            Incident.cluster_id.is_not(None),
        ),
    )
    usage_row = (
        await session.execute(
            select(
                func.coalesce(func.sum(LlmUsageDaily.llm_prompt_tokens), 0),
                func.coalesce(func.sum(LlmUsageDaily.llm_completion_tokens), 0),
                func.coalesce(func.sum(LlmUsageDaily.llm_cached_calls), 0),
                func.coalesce(func.sum(LlmUsageDaily.llm_deflected_calls), 0),
            ).where(LlmUsageDaily.day == day)
        )
    ).one()
    spend_micros = await _scalar(
        session,
        select(func.coalesce(func.sum(LlmSpendDaily.total_cost_micros), 0)).where(
            LlmSpendDaily.day == day
        ),
    )
    platform_micros = await _scalar(
        session,
        select(func.coalesce(func.sum(LlmSpendDaily.platform_cost_micros), 0)).where(
            LlmSpendDaily.day == day
        ),
    )
    byok_micros = await _scalar(
        session,
        select(func.coalesce(func.sum(LlmSpendDaily.byok_cost_micros), 0)).where(
            LlmSpendDaily.day == day
        ),
    )
    latency: dict[str, Any] = {}
    for path in sorted(CHECK_PATHS):
        buckets = _LATENCY_BUCKET_COUNTS.get(path, [0] * (len(LATENCY_BUCKETS) + 1))
        latency[path] = {
            "buckets": {f"{upper:g}": buckets[index] for index, upper in enumerate(LATENCY_BUCKETS)}
            | {"+Inf": buckets[-1]},
            "sum": round(_LATENCY_SUM.get(path, 0.0), 6),
            "count": int(_LATENCY_COUNT.get(path, 0)),
        }
    return {
        "generated_at": moment.isoformat(),
        "uptime_seconds": round(time.monotonic() - PROCESS_START, 3),
        "actions": {
            "by_status": actions,
            "depth": int(actions.get("pending", 0) + actions.get("in_progress", 0)),
            "dead": int(actions.get("dead", 0)),
            "oldest_seconds": round(oldest_pending_seconds, 3),
        },
        "webhooks": {
            "by_status": deliveries,
            "pending": int(deliveries.get("pending", 0)),
            "failed": int(deliveries.get("failed", 0)),
            "oldest_pending_seconds": round(oldest_delivery_seconds, 3),
        },
        "layers": {
            "counters": [
                {"layer": layer, "action": action, "count": count}
                for (layer, action), count in sorted(_LAYERS.items())
            ],
            "decisions": dict(_DECISIONS),
        },
        "campaigns": {"clusters_today": clusters_today, "distinct_clusters_30d": campaigns_recent},
        "cache": {
            "hits": dict(_CACHE_HITS),
            "llm_cached_today": int(usage_row[2] or 0),
            "llm_deflected_today": int(usage_row[3] or 0),
        },
        "llm_daily": {
            "day": day,
            "prompt_tokens": int(usage_row[0] or 0),
            "completion_tokens": int(usage_row[1] or 0),
            "total_tokens": int((usage_row[0] or 0) + (usage_row[1] or 0)),
            "cost_micros": spend_micros,
            "cost_usd": round(spend_micros / 1_000_000, 6),
            "platform_cost_micros": platform_micros,
            "byok_cost_micros": byok_micros,
        },
        "check_latency": latency,
    }


def render_prometheus(data: dict[str, Any]) -> str:
    lines: list[str] = []
    actions = data["actions"]
    lines.append("# HELP easycontur_actions_depth Depth of action outbox by status")
    lines.append("# TYPE easycontur_actions_depth gauge")
    for status, count in sorted(actions["by_status"].items()):
        lines.append(f'easycontur_actions_depth{{status="{_escape_label(status)}"}} {count}')
    lines.append("# HELP easycontur_actions_dead Dead actions count")
    lines.append("# TYPE easycontur_actions_dead gauge")
    lines.append(f"easycontur_actions_dead {actions['dead']}")
    lines.append("# HELP easycontur_actions_oldest_seconds Age of oldest queued/in-flight action")
    lines.append("# TYPE easycontur_actions_oldest_seconds gauge")
    lines.append(f"easycontur_actions_oldest_seconds {actions['oldest_seconds']}")

    webhooks = data["webhooks"]
    lines.append("# HELP easycontur_webhook_deliveries Webhook deliveries by status")
    lines.append("# TYPE easycontur_webhook_deliveries gauge")
    for status, count in sorted(webhooks["by_status"].items()):
        lines.append(f'easycontur_webhook_deliveries{{status="{_escape_label(status)}"}} {count}')
    lines.append("# HELP easycontur_webhook_deliveries_pending Pending webhook deliveries")
    lines.append("# TYPE easycontur_webhook_deliveries_pending gauge")
    lines.append(f"easycontur_webhook_deliveries_pending {webhooks['pending']}")
    lines.append("# HELP easycontur_webhook_deliveries_failed Failed webhook deliveries")
    lines.append("# TYPE easycontur_webhook_deliveries_failed gauge")
    lines.append(f"easycontur_webhook_deliveries_failed {webhooks['failed']}")
    lines.append(
        "# HELP easycontur_webhook_oldest_pending_seconds Age of oldest pending webhook delivery"
    )
    lines.append("# TYPE easycontur_webhook_oldest_pending_seconds gauge")
    lines.append(f"easycontur_webhook_oldest_pending_seconds {webhooks['oldest_pending_seconds']}")

    lines.append("# HELP easycontur_layer_total Analysis decisions by layer and action")
    lines.append("# TYPE easycontur_layer_total counter")
    for row in data["layers"]["counters"]:
        layer = _escape_label(str(row["layer"]))
        action = _escape_label(str(row["action"]))
        lines.append(f'easycontur_layer_total{{layer="{layer}",action="{action}"}} {row["count"]}')

    lines.append("# HELP easycontur_campaigns_clusters_today SimHash clusters created today")
    lines.append("# TYPE easycontur_campaigns_clusters_today gauge")
    lines.append(f"easycontur_campaigns_clusters_today {data['campaigns']['clusters_today']}")
    lines.append("# HELP easycontur_campaigns_distinct_30d Distinct campaigns in last 30 days")
    lines.append("# TYPE easycontur_campaigns_distinct_30d gauge")
    lines.append(f"easycontur_campaigns_distinct_30d {data['campaigns']['distinct_clusters_30d']}")

    lines.append("# HELP easycontur_cache_hits_total Process cache hits by cache name")
    lines.append("# TYPE easycontur_cache_hits_total counter")
    for name, count in sorted(data["cache"]["hits"].items()):
        lines.append(f'easycontur_cache_hits_total{{name="{_escape_label(str(name))}"}} {count}')
    lines.append("# HELP easycontur_llm_cached_today Cached LLM responses today")
    lines.append("# TYPE easycontur_llm_cached_today gauge")
    lines.append(f"easycontur_llm_cached_today {data['cache']['llm_cached_today']}")
    lines.append("# HELP easycontur_llm_deflected_today LLM calls deflected today")
    lines.append("# TYPE easycontur_llm_deflected_today gauge")
    lines.append(f"easycontur_llm_deflected_today {data['cache']['llm_deflected_today']}")

    llm = data["llm_daily"]
    lines.append("# HELP easycontur_daily_llm_tokens Daily LLM tokens")
    lines.append("# TYPE easycontur_daily_llm_tokens gauge")
    lines.append(f"easycontur_daily_llm_tokens {llm['total_tokens']}")
    lines.append(
        "# HELP easycontur_daily_llm_tokens_split Daily LLM prompt/completion tokens by kind"
    )
    lines.append("# TYPE easycontur_daily_llm_tokens_split gauge")
    lines.append(f'easycontur_daily_llm_tokens_split{{kind="prompt"}} {llm["prompt_tokens"]}')
    lines.append(
        f'easycontur_daily_llm_tokens_split{{kind="completion"}} {llm["completion_tokens"]}'
    )
    lines.append("# HELP easycontur_daily_llm_cost_micros Daily LLM spend in USD micros")
    lines.append("# TYPE easycontur_daily_llm_cost_micros gauge")
    lines.append(f"easycontur_daily_llm_cost_micros {llm['cost_micros']}")
    lines.append("# HELP easycontur_daily_llm_cost_usd Daily LLM spend in USD")
    lines.append("# TYPE easycontur_daily_llm_cost_usd gauge")
    lines.append(f"easycontur_daily_llm_cost_usd {llm['cost_usd']}")

    lines.append("# HELP easycontur_check_latency_seconds Check request latency")
    lines.append("# TYPE easycontur_check_latency_seconds histogram")
    for path, hist in data["check_latency"].items():
        safe_path = _escape_label(path)
        for bound, count in hist["buckets"].items():
            lines.append(
                f'easycontur_check_latency_seconds_bucket{{path="{safe_path}",le="{bound}"}} {count}'
            )
        lines.append(f'easycontur_check_latency_seconds_sum{{path="{safe_path}"}} {hist["sum"]}')
        lines.append(
            f'easycontur_check_latency_seconds_count{{path="{safe_path}"}} {hist["count"]}'
        )
    return "\n".join(lines) + "\n"
