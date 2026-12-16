# BENCH.md — EasyContur Engine benchmark

Реальные замеры `scripts/bench_check.py` на локальном HTTP API + PostgreSQL.

- Дата (UTC): `2026-12-15T23:03:36.002802+00:00`
- Стенд: `local uvicorn + PostgreSQL, REDIS_URL=disabled (memory cache)`
- Запросов: **1000** (прогрев 5 запросов не учитывается), concurrency **10**, чатов **8**
- Микс: `{"clean": 350, "phishing": 250, "rule": 150, "campaign": 100, "duplicate": 150}`
- Запросов/с: **15.06** (wall 66.4074 с)
- Задержка: **p50 625.191 мс**, **p95 1176.782 мс**, **p99 1485.99 мс**, mean 662.604 мс, max 2154.821 мс
- Deflection (ответы без вызова LLM): **100.00%**; LLM calls: 0, skipped: 860, deflected: 0
- HTTP статусы: `{"200": 1000}`; ошибок: 0
- Вердикты: `{"allow": 500, "block": 500}`
- Категории: `{"PHISHING": 250, "RECRUITMENT": 150, "SCAM": 100}`
- Слои: `{"L0": 140, "L1": 860}`
- PostgreSQL: `18.7`

## Hardware

- OS: `Windows-11-10.0.26300-SP0`
- CPU: `13th Gen Intel(R) Core(TM) i5-13400F` (16 logical cores)
- RAM: 47.84 GB
- Python: `3.12.16`

## Условия

- Одноразовая БД; LLM отключён (детерминированный L0-L2 без внешних вызовов); Redis отключён, кеш в памяти процесса.
- Замер выполнен через реальный uvicorn HTTP-сервер и PostgreSQL; `/live` и `/internal/events-for-org` использовали реальные обработчики.
- Deflection = доля успешных запросов, обработанных без вызова LLM (`llm_called == false`); при `LLM_PROVIDER=disabled` это ожидаемо 100%.

Для воспроизведения: `python scripts/bench_check.py --output ../BENCH.md` на одноразовой БД `*_verify` после `alembic upgrade head`.
