"""Два локальных HTTP-профиля по 1000 запросов. Только одноразовая chat_shield_verify."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import math
import os
import platform
import random
import socket
import sys
import time
import uuid
from collections import Counter
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine

ENGINE = Path(__file__).resolve().parents[1]
DATABASE = "postgresql+asyncpg://postgres@127.0.0.1:5432/chat_shield_verify"
CHECK = "/api/v1/check"
EVENT = "/internal/events-for-org"
WARMUP = 5
LIMIT = 10000
MIX = {"clean": 350, "phishing": 250, "rule": 150, "campaign": 100, "duplicate": 150}
RULE = "бенчмарк-запрещённое"
CLEAN = (
    "Привет! Как прошёл экзамен по математике?",
    "Сегодня отличная погода, идём гулять в парк после работы.",
    "Коллеги, напоминаю про встречу в пятницу в 15:00.",
    "Спасибо за помощь с домашним заданием по физике!",
    "В выходные планируем поездку на природу, кто с нами?",
)
PHISHING = (
    "Срочно! Ваш аккаунт Госуслуг заблокирован, подтвердите на gosuslugi-pay.ru",
    "Ваш аккаунт будет удалён! Подтвердите данные: https://gosuslugi-pay.ru/login",
    "Госуслуги: подозрительный вход, срочно подтвердите на gosuslugi-pay.ru",
)
type Payload = dict[str, Any]


def _environment() -> dict[str, str]:
    # No inherited app, proxy, PostgreSQL or provider settings. Do not consult ~/.pgpass.
    return {
        **{
            k: os.environ[k]
            for k in (
                "SYSTEMROOT",
                "TEMP",
                "TMP",
                "WINDIR",
                "PROCESSOR_IDENTIFIER",
                "PROCESSOR_ARCHITECTURE",
            )
            if k in os.environ
        },
        "USERPROFILE": str(ENGINE / f"absent-{uuid.uuid4().hex}"),
        "PGPASSFILE": str(ENGINE / f"absent-{uuid.uuid4().hex}"),
        "PGSSLMODE": "disable",
        "HACATON_VERIFICATION": "1",
        "DATABASE_URL": DATABASE,
        "INTERNAL_SERVICE_TOKEN": uuid.uuid4().hex,
        "SECRET_KEY": uuid.uuid4().hex,
        "LLM_PROVIDER": "disabled",
        "LLM_BASE_URL": "http://127.0.0.1:9",
        "LLM_API_KEY": "",
        "REDIS_URL": "",
        "CONTEXT_REDIS_URL": "",
        "ENABLE_RDAP": "false",
        "BOTS_DRY_RUN": "true",
        "MAX_ENABLED": "false",
        "RATE_LIMIT_ANONYMOUS_PER_MINUTE": str(LIMIT),
        "ANONYMOUS_CHECK_PER_IP_DAILY_LIMIT": str(LIMIT),
        "ANONYMOUS_CHECK_GLOBAL_DAILY_LIMIT": str(LIMIT),
    }


def _event(kind: str, i: int, chats: list[str], run: str) -> Payload:
    # Ten distinct deliveries in the replay group; identical retries including author.
    if kind == "duplicate":
        i %= 10
    key = f"{run}-{kind}-{i}"
    message: Payload = {"id": key, "text": CLEAN[i % len(CLEAN)]}
    if kind == "phishing":
        message.update(text=PHISHING[i % 3], urls=["https://gosuslugi-pay.ru/login"], has_link=True)
    elif kind == "rule":
        message["text"] = f"Это {RULE} сообщение, требуется проверка правила. Номер {i}."
    elif kind == "campaign":
        message["text"] = "Гарантированный доход 300% в день! Пиши @bench_crypto" + "!" * (
            1 + i % 3
        )
    elif kind == "duplicate":
        message["text"] = "Дубликат бенчмарка: приветствие участникам сообщества."
    return {
        "type": "message",
        "platform": "telegram",
        "bot_id": "bench",
        "update_id": key,
        "chat": {"platform": "telegram", "external_id": chats[i % len(chats)], "title": "Bench"},
        "user": {"id": str(10000 + i % 50), "username": f"bench_user_{i % 50}"},
        "message": message,
    }


def _events(run: str, chats: list[str]) -> list[Payload]:
    kinds = list(Counter(MIX).elements())
    random.Random(42).shuffle(kinds)
    return [_event(kind, i, chats, run) for i, kind in enumerate(kinds)]


def _check(event: Payload) -> Payload:
    message = event["message"]
    return {
        "text": message["text"],
        "urls": message.get("urls", []),
        "rules_text": RULE,
        "stop_words": [RULE],
        "use_llm": False,
    }


async def _setup(engine: AsyncEngine, run: str, count: int) -> tuple[int, list[str]]:
    from app.models.entities import Chat, ChatSettings, Organization, Webhook
    from app.services.policy_service import create_initial_policy_version

    async with async_sessionmaker(engine, expire_on_commit=False).begin() as session:
        if await session.scalar(text("SELECT 1 FROM platform_settings WHERE key = 'llm'")):
            raise RuntimeError("Нужна одноразовая БД без переопределения platform_settings.llm")
        org = Organization(
            name=f"Bench {run}",
            slug=f"bench-{run}",
            status="approved",
            plan="pro",
            max_chats=count + 1,
            max_events_per_minute=LIMIT,
            max_messages_per_day=LIMIT,
            shadow_mode=False,
        )
        session.add(org)
        await session.flush()
        # Enqueue only: no lifespan tasks, DNS resolution or webhook delivery.
        session.add(Webhook(org_id=org.id, url="https://events.invalid/bench", events=["incident"]))
        chats = [f"-100{run}{i}" for i in range(count + 1)]
        for external_id in chats:
            chat = Chat(
                org_id=org.id,
                platform="telegram",
                external_id=external_id,
                title="Bench",
                mode="auto",
                shadow_mode=False,
                policy_version=1,
            )
            settings = ChatSettings(
                review_threshold=40,
                block_threshold=70,
                custom_rules_text=RULE,
                rules_text=RULE,
                stop_words=[RULE],
                antiraid={"enabled": False},
            )
            chat.settings = settings
            session.add(chat)
            await session.flush()
            await create_initial_policy_version(session, chat, settings)
        return org.id, chats


def _validate(
    unique: int, receipts: int, incidents: set[int], stored: list[int], pending: list[int]
) -> None:
    if receipts != unique:
        raise RuntimeError(f"ingress_receipts: {receipts}, ожидалось {unique}")
    if not incidents or sorted(incidents) != sorted(stored) or sorted(stored) != sorted(pending):
        raise RuntimeError("Несовпадение или отсутствие incidents / pending webhook_deliveries")


async def _persistence(
    engine: AsyncEngine, org: int, warm_chat: str, unique: int, incidents: set[int]
) -> Payload:
    params = {"org": org, "warm": warm_chat}
    async with engine.connect() as conn:
        version = await conn.scalar(text("SHOW server_version"))
        receipts = await conn.scalar(
            text("""
            SELECT count(*) FROM ingress_receipts r JOIN chats c ON r.chat_id=c.id
            WHERE c.org_id=:org AND c.external_id<>:warm AND r.result->>'verdict' IS NOT NULL
        """),
            params,
        )
        stored = await conn.scalars(
            text("""
            SELECT i.id FROM incidents i JOIN chats c ON c.id=i.chat_id
            WHERE i.org_id=:org AND c.external_id<>:warm
        """),
            params,
        )
        pending = await conn.scalars(
            text("""
            SELECT (d.payload->>'incident_id')::bigint FROM webhook_deliveries d
            JOIN incidents i ON i.id=(d.payload->>'incident_id')::bigint
            JOIN chats c ON c.id=i.chat_id
            WHERE d.org_id=:org AND c.external_id<>:warm AND d.status='pending' AND d.attempts=0
        """),
            params,
        )
        _validate(unique, int(receipts or 0), incidents, list(stored), list(pending))
    return {
        "postgres": version,
        "receipts": receipts,
        "incidents": len(incidents),
        "pending": len(incidents),
    }


def _result(response: httpx.Response, route: str) -> Payload:
    if response.status_code != 200:
        raise RuntimeError(f"{route}: HTTP {response.status_code}")
    data = response.json()
    if data["llm_called"] is not False or data["llm_used"] or data["cost_micros"]:
        raise RuntimeError(f"{route}: неожиданный вызов LLM")
    layer = data["layers"][-1] if route == CHECK else data["layer"]
    if layer not in ("L0", "L1"):
        raise RuntimeError(f"{route}: неожиданный слой")
    return {**data, "layer": layer}


async def _profile(
    client: httpx.AsyncClient,
    route: str,
    org: int,
    warm: list[Payload],
    bodies: list[Payload],
    concurrency: int,
) -> tuple[Payload, set[int]]:
    headers = {} if route == CHECK else {"X-Internal-Token": os.environ["INTERNAL_SERVICE_TOKEN"]}
    path = route if route == CHECK else f"{route}?org_id={org}"
    if route == CHECK:
        warm, bodies = list(map(_check, warm)), list(map(_check, bodies))
    for body in warm:
        _result(await client.post(path, headers=headers, json=body), route)

    latencies: list[float] = []
    layers: Counter[str] = Counter()
    verdicts: Counter[str] = Counter()
    duplicates = deflected = skipped = overlap = 0
    incidents: set[int] = set()
    active: Counter[str] = Counter()
    queue = iter(bodies)

    async def worker() -> None:
        nonlocal duplicates, deflected, skipped, overlap
        for body in queue:
            if route == EVENT:
                chat = body["chat"]["external_id"]
                overlap += int(active[chat] > 0)
                active[chat] += 1
            start = time.perf_counter()
            response = await client.post(path, headers=headers, json=body)
            latencies.append((time.perf_counter() - start) * 1000)
            data = _result(response, route)
            if route == EVENT:
                active[body["chat"]["external_id"]] -= 1
                duplicates += int(data["trace"].get("L0", {}).get("duplicate", False))
                if data["incident_id"] is not None:
                    incidents.add(data["incident_id"])
            layers[data["layer"]] += 1
            verdicts[data["verdict"]] += 1
            deflected += int(data["llm_deflected"])
            skipped += int(data["llm_skipped"])

    start = time.perf_counter()
    async with asyncio.TaskGroup() as group:
        for _ in range(concurrency):
            group.create_task(worker())
    seconds = time.perf_counter() - start
    latencies.sort()
    n = len(latencies)
    return {
        "route": route,
        "http_200": n,
        "rps": round(n / seconds, 2),
        "seconds": round(seconds, 3),
        **{f"p{p}": round(latencies[math.ceil(n * p / 100) - 1], 3) for p in (50, 95, 99)},
        "L0": layers["L0"],
        "L1": layers["L1"],
        "verdicts": dict(sorted(verdicts.items())),
        "deflection": (layers["L0"] + layers["L1"]) / n,
        "llm_deflected": deflected,
        "llm_skipped": skipped,
        "duplicates": duplicates,
        "overlap": overlap,
    }, incidents


async def _run(concurrency: int, chats: int) -> Payload:
    engine = create_async_engine(DATABASE)
    run = uuid.uuid4().hex[:12]
    try:
        org, ids = await _setup(engine, run, chats)
        warm_chat = ids.pop()
        warm = [_event("clean", i, [warm_chat], run + "warm") for i in range(WARMUP)]
        events = _events(run, ids)
        unique = len({e["update_id"] for e in events})
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        # Pydantic may construct the dotenv source even when verification excludes it.
        bootstrap = (
            "import sys, uvicorn; sys.path.insert(0, '.'); from app.config import Settings; "
            "Settings.model_config['env_file']=None; "
            f"uvicorn.run('app.main:app', host='127.0.0.1', port={port}, lifespan='off', "
            "access_log=False, log_level='warning')"
        )
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-I", "-c", bootstrap, cwd=ENGINE
        )
        try:
            async with httpx.AsyncClient(
                base_url=f"http://127.0.0.1:{port}", trust_env=False, timeout=30
            ) as client:
                deadline = time.monotonic() + 45
                while process.returncode is None and time.monotonic() < deadline:
                    try:
                        if (await client.get("/live")).status_code != 200:
                            raise RuntimeError("/live: ожидался HTTP 200")
                        break
                    except httpx.ConnectError:
                        await asyncio.sleep(0.2)
                else:
                    raise RuntimeError("uvicorn не запустился")
                public, _ = await _profile(client, CHECK, org, warm, events, concurrency)
                internal, incidents = await _profile(client, EVENT, org, warm, events, concurrency)
                if internal["duplicates"] != len(events) - unique:
                    raise RuntimeError("Число повторных доставок не совпадает с миксом")
        finally:
            if process.returncode is None:
                process.terminate()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(process.wait(), timeout=10)
            if process.returncode is None:
                process.kill()
                await process.wait()
        db = await _persistence(engine, org, warm_chat, unique, incidents)
        return {
            "check": public,
            "event": internal,
            "db": db,
            "concurrency": concurrency,
            "chats": chats,
        }
    finally:
        await engine.dispose()


def _render_markdown(result: Payload) -> str:
    event, db = result["event"], result["db"]
    rows = []
    for profile in (result["check"], event):
        rows.append(
            "| `{route}` | {http_200} | {seconds} | {rps} | {p50} | {p95} | {p99} | "
            "{L0} | {L1} | {deflection:.1%} | {llm_skipped} | {llm_deflected} |".format(**profile)
        )
    return f"""# EasyContur — два локальных HTTP-профиля

{time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime())} · {platform.platform()} · {platform.processor() or platform.machine()} ({os.cpu_count()} логических CPU) · Python {platform.python_version()} · PostgreSQL {db["postgres"]}.

| POST | HTTP 200 | с | запросов/с | p50 мс | p95 мс | p99 мс | L0 | L1 | Deflection L0/L1 | llm_skipped | llm_deflected |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
{chr(10).join(rows)}

## Методика

- Один локальный uvicorn, HTTPX keep-alive по loopback. Профили последовательно, по {WARMUP} нетаймируемых запросов перед каждым (для событий отдельный чат). По 1000 запросов, concurrency {result["concurrency"]} без пауз. Задержка от начала POST до получения тела, без ожидания свободного клиента; процентили nearest-rank. Throughput = запросы / полное время серии, включая разбор ответов. Любой не-200 прерывает прогон.
- Один порядок (seed 42): `{json.dumps(MIX)}`. Анонимные минутный и оба дневных лимита, минутная и дневная квоты организации подняты до {LIMIT}; счётчики работают в памяти. Redis, RDAP, LLM и фоновые задачи отключены. Это не SLA и не замер провайдера.
- `{CHECK}`: анонимный stateless L0+L1, без ключа, состояния чата, дедупликации и записи событий. Повторный текст анализируется заново. Это не чистое CPU-время: включены HTTP/JSON, middleware, валидация, лимиты, сессия и чтение из PostgreSQL двух списков (домены и каналы), нормализация, правила и TF-IDF. Вердикты: `{result["check"]["verdicts"]}`.
- `{EVENT}`: одна организация, {result["chats"]} чатов по кругу, повторы закреплены за чатом. При старте {event["overlap"]} запросов уже был запрос в тот же чат (клиентское пересечение, не измерение ожидания блокировки). Время включает проверку токена, квоты, конкуренцию за транзакционную advisory-блокировку PostgreSQL на чат, дедупликацию по update_id, контекст, статистику и commit. Вердикты: `{event["verdicts"]}`.
- Проверка после commit без прогрева: {db["receipts"]} завершённых ingress_receipts, {event["duplicates"]} повторов, {db["incidents"]} инцидентов и {db["pending"]} соответствующих записей outbox webhook_deliveries (pending, 0 попыток). Только постановка в очередь для `.invalid`, без отправки и исполнения действий ботами.
- L0 и L1 — финальный слой (`layers[-1]` или `layer`), включая L0-повторы. Deflection = доля ответов L0/L1 без вызова модели. При отключённой модели 100% ожидаемы, не оценка экономии. `llm_deflected` — отдельный флаг маршрутизации TF-IDF, не синоним отсутствия вызова. Вызовов и затрат LLM: 0.

Из `engine/` на отдельной локальной `chat_shield_verify` после миграций, без других процессов: `python scripts/bench_check.py --database-url {DATABASE} --concurrency {result["concurrency"]} --chats {result["chats"]} --output ../BENCH.md`.
"""


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database-url", required=True, choices=[DATABASE])
    parser.add_argument("--concurrency", type=int, default=10, choices=range(1, 13))
    parser.add_argument("--chats", type=int, default=8, choices=range(1, 101))
    parser.add_argument("--output", type=Path, default=ENGINE.parent / "BENCH.md")
    args = parser.parse_args()
    env = _environment()
    os.environ.clear()
    os.environ.update(env)
    sys.path.insert(0, str(ENGINE))
    from app.config import Settings

    Settings.model_config["env_file"] = None
    result = asyncio.run(_run(args.concurrency, args.chats))
    args.output.write_text(_render_markdown(result), encoding="utf-8")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
