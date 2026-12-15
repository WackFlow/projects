"""Реальный бенчмарк /internal/events-for-org: 1000 смешанных запросов и BENCH.md.

По умолчанию скрипт сам поднимает локальный uvicorn на свободном порту против
указанной PostgreSQL (только одноразовая *_test/*_verify/*_bench БД, если не задан
--allow-nonverify), создаёт изолированную организацию и чаты, прогревает 5 запросов
и измеряет 1000 mixed clean/phishing/rule/campaign/duplicate запросов.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import ctypes
import io
import json
import math
import os
import platform
import random
import socket
import subprocess
import sys
import tempfile
import time
import uuid
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

ENGINE_ROOT = Path(__file__).resolve().parents[1]
if str(ENGINE_ROOT) not in sys.path:
    sys.path.insert(0, str(ENGINE_ROOT))

from app.db import normalize_db_url
from app.models.entities import Chat, ChatSettings, Organization
from app.services.policy_service import create_initial_policy_version

PASSWORD = "hard-pass-98765"
MIX: dict[str, float] = {
    "clean": 0.35,
    "phishing": 0.25,
    "rule": 0.15,
    "campaign": 0.10,
    "duplicate": 0.15,
}
RULE_TEXT = "Это бенчмарк-запрещённое сообщение, требуется проверка правила."
PHISHING_TEXTS = [
    "Срочно! Ваш аккаунт Госуслуг заблокирован, подтвердите на gosuslugi-pay.ru",
    "Ваш аккаунт будет удалён! Подтвердите данные: https://gosuslugi-pay.ru/login",
    "Госуслуги: подозрительный вход, срочно подтвердите на gosuslugi-pay.ru",
]
CLEAN_TEXTS = [
    "Привет! Как прошёл экзамен по математике?",
    "Сегодня отличная погода, идём гулять в парк после работы.",
    "Коллеги, напоминаю про встречу в пятницу в 15:00.",
    "Спасибо за помощь с домашним заданием по физике!",
    "В выходные планируем поездку на природу, кто с нами?",
]
CAMPAIGN_BASE = "Гарантированный доход 300% в день! Пиши @bench_crypto"
DUP_TEXT = "Дубликат бенчмарка: приветствие участникам сообщества."
ENGINE_DIR = Path(__file__).resolve().parents[1]


def _db_safety(url: str, allow_nonverify: bool) -> str:
    raw = normalize_db_url(url)
    name = raw.rsplit("/", 1)[-1].split("?", 1)[0]
    safe = name.endswith("_test") or "_verify" in name or "_bench" in name
    if not safe and not allow_nonverify:
        raise SystemExit(
            f"Бенчмарк пишет в БД {name!r}; используйте одноразовую *_test/*_verify/*_bench "
            "или явно --allow-nonverify"
        )
    return raw


def _split_mix(total: int) -> dict[str, int]:
    counts = {name: math.floor(total * ratio) for name, ratio in MIX.items()}
    remainder = total - sum(counts.values())
    for name in ("clean", "phishing", "rule", "campaign", "duplicate"):
        if remainder <= 0:
            break
        counts[name] += 1
        remainder -= 1
    return counts


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    rank = max(1, math.ceil((pct / 100.0) * len(ordered)))
    return float(ordered[min(len(ordered), rank) - 1])


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _launch_engine(
    port: int, *, db_url: str, internal_token: str, use_existing_redis: bool
) -> tuple[subprocess.Popen[bytes], str]:
    env = os.environ.copy()
    env.update(
        {
            "HACATON_VERIFICATION": "1",
            "DATABASE_URL": db_url,
            "INTERNAL_SERVICE_TOKEN": internal_token,
            "LLM_PROVIDER": "disabled",
            "LLM_API_KEY": "",
            "LLM_BASE_URL": "http://127.0.0.1:9",
            "BOTS_DRY_RUN": "true",
            "ENABLE_RDAP": "false",
        }
    )
    if not use_existing_redis:
        env["REDIS_URL"] = ""
        env["CONTEXT_REDIS_URL"] = ""
    with tempfile.NamedTemporaryFile(
        prefix="bench_engine_", suffix=".log", delete=False
    ) as log_file:
        log_path = log_file.name
    with open(log_path, "wb") as log_handle:
        process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "app.main:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
                "--log-level",
                "warning",
            ],
            cwd=str(ENGINE_DIR),
            env=env,
            stdout=log_handle,
            stderr=subprocess.STDOUT,
        )
    return process, log_path


def _print_log_tail(log_path: str) -> None:
    if log_path and os.path.exists(log_path):
        with contextlib.suppress(OSError):
            tail = Path(log_path).read_text(encoding="utf-8", errors="replace")[-2000:]
            if tail.strip():
                print(tail, file=sys.stderr)


def _stop_engine(process: subprocess.Popen[bytes] | None, log_path: str | None) -> None:
    if process is not None:
        process.terminate()
        with contextlib.suppress(subprocess.TimeoutExpired):
            process.wait(timeout=10)
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)
    if log_path:
        with contextlib.suppress(OSError):
            os.unlink(log_path)


def _cpu_model() -> str:
    try:
        if sys.platform == "win32":
            import winreg

            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r"HARDWARE\DESCRIPTION\System\CentralProcessor\0",
            ) as key:
                value, _ = winreg.QueryValueEx(key, "ProcessorNameString")
                return str(value).strip()
    except Exception:
        pass
    return platform.processor() or platform.machine() or "unknown"


def _total_memory_gb() -> float | None:
    try:
        if sys.platform == "win32":

            class _MemoryStatusEx(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            status = _MemoryStatusEx()
            status.dwLength = ctypes.sizeof(_MemoryStatusEx)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                return round(status.ullTotalPhys / (1024**3), 2)
        else:
            pages = os.sysconf("SC_PHYS_PAGES")
            page_size = os.sysconf("SC_PAGE_SIZE")
            return round(pages * page_size / (1024**3), 2)
    except Exception:
        return None
    return None


def _hardware() -> dict[str, Any]:
    return {
        "os": platform.platform(),
        "machine": platform.machine(),
        "processor": _cpu_model(),
        "cpu_count": os.cpu_count(),
        "memory_gb": _total_memory_gb(),
        "python": platform.python_version(),
    }


def _build_events(
    *,
    run_id: str,
    events: int,
    chat_ids: list[str],
) -> list[dict[str, Any]]:
    rng = random.Random(42)
    counts = _split_mix(events)
    kinds: list[str] = []
    for name in ("clean", "phishing", "rule", "campaign", "duplicate"):
        kinds.extend([name] * counts[name])
    rng.shuffle(kinds)
    events_payload: list[dict[str, Any]] = []
    for index, kind in enumerate(kinds):
        chat_ext = chat_ids[index % len(chat_ids)]
        update_id = f"bench-{run_id}-{index}"
        payload: dict[str, Any] = {
            "type": "message",
            "platform": "telegram",
            "bot_id": "bench",
            "update_id": update_id,
            "chat": {"platform": "telegram", "external_id": chat_ext, "title": "Bench"},
            "user": {"id": str(10000 + (index % 50)), "username": f"bench_user_{index % 50}"},
            "message": {
                "id": f"bench-msg-{run_id}-{index}",
                "text": CLEAN_TEXTS[index % len(CLEAN_TEXTS)],
            },
        }
        if kind == "phishing":
            text_value = PHISHING_TEXTS[index % len(PHISHING_TEXTS)]
            payload["message"] = {
                "id": f"bench-msg-{run_id}-{index}",
                "text": text_value,
                "urls": ["https://gosuslugi-pay.ru/login"],
                "has_link": True,
            }
            payload["update_id"] = f"bench-{run_id}-phish-{index}"
        elif kind == "rule":
            payload["message"] = {
                "id": f"bench-msg-{run_id}-{index}",
                "text": f"{RULE_TEXT} Номер {index}.",
            }
            payload["update_id"] = f"bench-{run_id}-rule-{index}"
        elif kind == "campaign":
            # Пунктуация/пробелы меняются, нормализованный текст остаётся тем же для SimHash.
            suffix = " " + ("!" * (1 + index % 3)) + " " * (index % 2)
            payload["message"] = {
                "id": f"bench-msg-{run_id}-{index}",
                "text": CAMPAIGN_BASE + suffix,
            }
            payload["update_id"] = f"bench-{run_id}-camp-{index}"
        elif kind == "duplicate":
            group = index % 10
            payload["update_id"] = f"bench-{run_id}-dup-{group}"
            payload["chat"] = {
                "platform": "telegram",
                "external_id": chat_ids[group % len(chat_ids)],
                "title": "Bench",
            }
            payload["message"] = {
                "id": f"bench-dup-{run_id}-{group}",
                "text": DUP_TEXT,
            }
        events_payload.append(payload)
    return events_payload


async def _setup_chats(db_url: str, *, run_id: str, chat_count: int) -> tuple[int, list[str]]:
    engine = create_async_engine(db_url, pool_pre_ping=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with factory() as session:
            try:
                await session.execute(text("SELECT 1 FROM organizations LIMIT 1"))
            except Exception as exc:
                raise SystemExit(
                    "Схема БД не готова: выполните alembic upgrade head перед bench_check.py"
                ) from exc
            await session.rollback()
            org = Organization(
                name=f"Bench {run_id}",
                slug=f"bench-{run_id}",
                status="approved",
                plan="pro",
                max_chats=max(100, chat_count),
                max_events_per_minute=100000,
                max_webhooks=50,
                shadow_mode=False,
            )
            session.add(org)
            await session.flush()
            external_ids: list[str] = []
            for idx in range(chat_count):
                external_id = f"-100{run_id}{idx}"
                chat = Chat(
                    org_id=org.id,
                    platform="telegram",
                    external_id=external_id,
                    title=f"Bench chat {idx}",
                    mode="auto",
                    shadow_mode=False,
                    policy_version=1,
                )
                session.add(chat)
                await session.flush()
                settings = ChatSettings(
                    chat_id=chat.id,
                    review_threshold=40,
                    block_threshold=70,
                    custom_rules_text="бенчмарк-запрещённое\n",
                    rules_text="бенчмарк-запрещённое\n",
                    stop_words=[],
                    enabled_categories=[
                        "PHISHING",
                        "RECRUITMENT",
                        "SCAM",
                        "SPAM",
                        "TOXICITY",
                        "RULES",
                    ],
                )
                chat.settings = settings
                session.add(settings)
                await session.flush()
                await create_initial_policy_version(session, chat, settings)
                external_ids.append(external_id)
            await session.commit()
            return int(org.id), external_ids
    finally:
        await engine.dispose()


async def _db_version(db_url: str) -> str:
    engine = create_async_engine(db_url, pool_pre_ping=True)
    try:
        async with engine.connect() as conn:
            value = await conn.scalar(text("SHOW server_version"))
            return str(value or "unknown")
    finally:
        await engine.dispose()


async def _wait_live(client: httpx.AsyncClient, process: subprocess.Popen[bytes] | None) -> None:
    deadline = time.monotonic() + 45.0
    while time.monotonic() < deadline:
        if process is not None and process.poll() is not None:
            raise RuntimeError(f"uvicorn завершился раньше времени с кодом {process.returncode}")
        try:
            response = await client.get("/live")
            if response.status_code == 200:
                return
        except httpx.HTTPError:
            pass
        await asyncio.sleep(0.2)
    raise RuntimeError("Движок не поднялся на /live за 45 секунд")


async def _run_requests(
    base_url: str,
    *,
    internal_token: str,
    org_id: int,
    events: list[dict[str, Any]],
    concurrency: int,
) -> dict[str, Any]:
    headers = {"X-Internal-Token": internal_token}
    timeout = httpx.Timeout(30.0)
    limits = httpx.Limits(
        max_connections=max(20, concurrency * 2), max_keepalive_connections=max(10, concurrency)
    )
    latencies_ms: list[float] = []
    statuses: Counter[int] = Counter()
    verdicts: Counter[str] = Counter()
    categories: Counter[str] = Counter()
    layers: Counter[str] = Counter()
    errors: list[str] = []
    llm_calls = 0
    llm_skipped = 0
    llm_deflected = 0
    semaphore = asyncio.Semaphore(concurrency)
    async with httpx.AsyncClient(base_url=base_url, timeout=timeout, limits=limits) as client:
        await _wait_live(client, None)
        for index in range(min(5, len(events))):
            warm = dict(events[index])
            warm["update_id"] = f"warm-{uuid.uuid4().hex}"
            if isinstance(warm.get("message"), dict):
                warm["message"] = {**warm["message"], "id": f"warm-{uuid.uuid4().hex}"}
            await client.post(
                f"/internal/events-for-org?org_id={org_id}",
                headers=headers,
                json=warm,
            )

        async def one(event: dict[str, Any]) -> None:
            async with semaphore:
                started = time.perf_counter()
                try:
                    response = await client.post(
                        f"/internal/events-for-org?org_id={org_id}",
                        headers=headers,
                        json=event,
                    )
                    elapsed_ms = (time.perf_counter() - started) * 1000.0
                    latencies_ms.append(elapsed_ms)
                    statuses[response.status_code] += 1
                    if response.status_code >= 400:
                        errors.append(f"{response.status_code}: {response.text[:160]}")
                        return
                    data = response.json()
                    verdicts[str(data.get("verdict", ""))] += 1
                    if data.get("category"):
                        categories[str(data["category"])] += 1
                    layers[str(data.get("layer", ""))] += 1
                    nonlocal llm_calls, llm_skipped, llm_deflected
                    if data.get("llm_called"):
                        llm_calls += 1
                    if data.get("llm_skipped"):
                        llm_skipped += 1
                    if data.get("llm_deflected"):
                        llm_deflected += 1
                except Exception as exc:
                    elapsed_ms = (time.perf_counter() - started) * 1000.0
                    latencies_ms.append(elapsed_ms)
                    statuses[0] += 1
                    errors.append(type(exc).__name__)

        wall_started = time.perf_counter()
        await asyncio.gather(*(one(event) for event in events))
        wall_seconds = time.perf_counter() - wall_started
    total = len(events)
    successful = sum(count for code, count in statuses.items() if 200 <= code < 300)
    return {
        "total_requests": total,
        "successful_requests": successful,
        "failed_requests": len(errors),
        "status_counts": {str(code): count for code, count in sorted(statuses.items())},
        "wall_seconds": round(wall_seconds, 4),
        "throughput_rps": round(total / wall_seconds, 2) if wall_seconds > 0 else 0.0,
        "p50_ms": round(_percentile(latencies_ms, 50), 3),
        "p95_ms": round(_percentile(latencies_ms, 95), 3),
        "p99_ms": round(_percentile(latencies_ms, 99), 3),
        "mean_ms": round(sum(latencies_ms) / len(latencies_ms), 3) if latencies_ms else 0.0,
        "max_ms": round(max(latencies_ms), 3) if latencies_ms else 0.0,
        "verdicts": dict(sorted(verdicts.items())),
        "categories": dict(sorted(categories.items())),
        "layers": dict(sorted(layers.items())),
        "llm_calls": llm_calls,
        "llm_skipped": llm_skipped,
        "llm_deflected": llm_deflected,
        "deflection_rate": round((successful - llm_calls) / successful, 4) if successful else 0.0,
        "error_samples": errors[:5],
    }


def _render_markdown(result: dict[str, Any]) -> str:
    hw = result["hardware"]
    mem = f"{hw['memory_gb']} GB" if hw.get("memory_gb") else "n/a"
    lines = [
        "# BENCH.md — EasyContur Engine benchmark",
        "",
        "Реальные замеры `scripts/bench_check.py` на локальном HTTP API + PostgreSQL.",
        "",
        f"- Дата (UTC): `{result['measured_at']}`",
        f"- Стенд: `{result['setup_note']}`",
        f"- Запросов: **{result['total_requests']}** (прогрев 5 запросов не учитывается), "
        f"concurrency **{result['concurrency']}**, чатов **{result['chats']}**",
        f"- Микс: `{json.dumps(result['mix'], ensure_ascii=False)}`",
        f"- Запросов/с: **{result['throughput_rps']}** (wall {result['wall_seconds']} с)",
        f"- Задержка: **p50 {result['p50_ms']} мс**, **p95 {result['p95_ms']} мс**, "
        f"**p99 {result['p99_ms']} мс**, mean {result['mean_ms']} мс, max {result['max_ms']} мс",
        f"- Deflection (ответы без вызова LLM): **{result['deflection_rate'] * 100:.2f}%**; "
        f"LLM calls: {result['llm_calls']}, skipped: {result['llm_skipped']}, "
        f"deflected: {result['llm_deflected']}",
        f"- HTTP статусы: `{json.dumps(result['status_counts'], ensure_ascii=False)}`; "
        f"ошибок: {result['failed_requests']}",
        f"- Вердикты: `{json.dumps(result['verdicts'], ensure_ascii=False)}`",
        f"- Категории: `{json.dumps(result['categories'], ensure_ascii=False)}`",
        f"- Слои: `{json.dumps(result['layers'], ensure_ascii=False)}`",
        f"- PostgreSQL: `{result['postgres_version']}`",
        "",
        "## Hardware",
        "",
        f"- OS: `{hw['os']}`",
        f"- CPU: `{hw['processor']}` ({hw['cpu_count']} logical cores)",
        f"- RAM: {mem}",
        f"- Python: `{hw['python']}`",
        "",
        "## Условия",
        "",
        f"- {result['notes']}",
        "- Замер выполнен через реальный uvicorn HTTP-сервер и PostgreSQL; "
        "`/live` и `/internal/events-for-org` использовали реальные обработчики.",
        "- Deflection = доля успешных запросов, обработанных без вызова LLM "
        "(`llm_called == false`); при `LLM_PROVIDER=disabled` это ожидаемо 100%.",
        "",
        "Для воспроизведения: `python scripts/bench_check.py --output ../BENCH.md` "
        "на одноразовой БД `*_verify` после `alembic upgrade head`.",
        "",
    ]
    return "\n".join(lines)


async def run_bench(args: argparse.Namespace) -> dict[str, Any]:
    db_url = args.database_url or os.getenv("DATABASE_URL", "")
    if not db_url:
        raise SystemExit("Укажите --database-url или DATABASE_URL")
    db_url = _db_safety(db_url, bool(args.allow_nonverify))
    run_id = uuid.uuid4().hex[:10]
    org_id, chat_ids = await _setup_chats(db_url, run_id=run_id, chat_count=max(1, args.chats))
    events = _build_events(run_id=run_id, events=args.events, chat_ids=chat_ids)
    internal_token = args.internal_token or os.getenv(
        "INTERNAL_SERVICE_TOKEN", "dev-internal-token-change-me"
    )
    process: subprocess.Popen[bytes] | None = None
    log_path: str | None = None
    base_url = args.base_url.rstrip("/") if args.base_url else ""
    try:
        if not base_url:
            port = _free_port()
            base_url = f"http://127.0.0.1:{port}"
            process, log_path = await asyncio.to_thread(
                _launch_engine,
                port,
                db_url=db_url,
                internal_token=internal_token,
                use_existing_redis=bool(args.use_existing_redis),
            )
        setup_note = (
            f"local uvicorn + PostgreSQL, REDIS_URL={'configured' if args.use_existing_redis else 'disabled (memory cache)'}"
            if process is not None
            else f"external API {base_url} + PostgreSQL"
        )
        async with httpx.AsyncClient(base_url=base_url, timeout=httpx.Timeout(10.0)) as probe:
            await _wait_live(probe, process)
        measured = await _run_requests(
            base_url,
            internal_token=internal_token,
            org_id=org_id,
            events=events,
            concurrency=max(1, args.concurrency),
        )
        result: dict[str, Any] = {
            "measured_at": datetime.now(UTC).isoformat(),
            "setup_note": setup_note,
            "chats": len(chat_ids),
            "concurrency": max(1, args.concurrency),
            "mix": _split_mix(args.events),
            "postgres_version": await _db_version(db_url),
            "hardware": _hardware(),
            "notes": (
                "Одноразовая БД; LLM отключён (детерминированный L0-L2 без внешних вызовов); "
                "Redis отключён, кеш в памяти процесса."
                if not args.use_existing_redis and not args.base_url
                else "Внешний/существующий Redis или API: см. setup_note."
            ),
            **measured,
        }
        return result
    except Exception:
        if log_path:
            await asyncio.to_thread(_print_log_tail, log_path)
        raise
    finally:
        await asyncio.to_thread(_stop_engine, process, log_path)


def main() -> None:
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--events", type=int, default=1000)
    parser.add_argument("--concurrency", type=int, default=10)
    parser.add_argument("--chats", type=int, default=8)
    parser.add_argument("--base-url", default="")
    parser.add_argument("--database-url", default="")
    parser.add_argument("--internal-token", default="")
    parser.add_argument("--use-existing-redis", action="store_true")
    parser.add_argument("--allow-nonverify", action="store_true")
    parser.add_argument("--output", default="")
    args = parser.parse_args()
    result = asyncio.run(run_bench(args))
    if args.output:
        output_path = Path(args.output)
        output_path.write_text(_render_markdown(result), encoding="utf-8")
        print(f"BENCH.md записан: {output_path}")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
