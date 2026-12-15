"""Cheap readiness checks: PostgreSQL, Redis and Alembic migration head."""

from __future__ import annotations

import ast
import time
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.cache.base import RedisCache, get_cache
from app.config import get_settings

VERSIONS_DIR = Path(__file__).resolve().parents[2] / "migrations" / "versions"


def migration_head() -> str | None:
    revisions: set[str] = set()
    down_revisions: set[str] = set()
    for path in VERSIONS_DIR.glob("*.py"):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (OSError, SyntaxError):
            continue
        revision: str | None = None
        downs: list[str] = []
        for node in tree.body:
            targets: list[ast.expr] = []
            value: ast.expr | None = None
            if isinstance(node, ast.Assign):
                targets = list(node.targets)
                value = node.value
            elif isinstance(node, ast.AnnAssign) and node.value is not None:
                targets = [node.target]
                value = node.value
            if value is None:
                continue
            for target in targets:
                if not isinstance(target, ast.Name):
                    continue
                if target.id == "revision" and isinstance(value, ast.Constant):
                    revision = str(value.value)
                if target.id == "down_revision":
                    if isinstance(value, ast.Constant) and value.value:
                        downs.append(str(value.value))
                    elif isinstance(value, (ast.Tuple, ast.List)):
                        for item in value.elts:
                            if isinstance(item, ast.Constant) and item.value:
                                downs.append(str(item.value))
        if revision:
            revisions.add(revision)
            down_revisions.update(downs)
    heads = sorted(revisions - down_revisions)
    return heads[-1] if len(heads) == 1 else (",".join(heads) if heads else None)


async def check_readiness(session: AsyncSession) -> dict[str, Any]:
    settings = get_settings()
    checks: dict[str, Any] = {}
    started = time.perf_counter()
    db_ok = True
    current_revision: str | None = None
    try:
        await session.execute(text("SELECT 1"))
    except Exception as exc:
        db_ok = False
        checks["database"] = {
            "ok": False,
            "error": type(exc).__name__,
            "latency_ms": round((time.perf_counter() - started) * 1000, 2),
        }
    else:
        try:
            value = await session.scalar(text("SELECT version_num FROM alembic_version"))
            current_revision = str(value) if value is not None else None
        except Exception:
            current_revision = None
            with suppress(Exception):
                await session.rollback()
        checks["database"] = {
            "ok": True,
            "latency_ms": round((time.perf_counter() - started) * 1000, 2),
        }
    expected_head = migration_head()
    checks["migrations"] = {
        "ok": bool(db_ok and expected_head and current_revision == expected_head),
        "current": current_revision,
        "head": expected_head,
    }
    redis_configured = bool(settings.redis_url)
    redis_ok = True
    redis_mode = "memory"
    if redis_configured:
        cache = get_cache()
        if isinstance(cache, RedisCache):
            redis_ok = await cache.health()
            redis_mode = "redis"
        else:
            redis_ok = False
            redis_mode = "memory-fallback"
    checks["redis"] = {
        "ok": redis_ok if redis_configured else True,
        "configured": redis_configured,
        "mode": redis_mode,
    }
    critical_ok = bool(db_ok and checks["migrations"]["ok"] and checks["redis"]["ok"])
    return {
        "status": "ready" if critical_ok else "not_ready",
        "ready": critical_ok,
        "checked_at": datetime.now(UTC).isoformat(),
        "checks": checks,
    }
