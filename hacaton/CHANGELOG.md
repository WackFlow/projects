# Changelog

Все значимые изменения EasyContur. Формат близок к Keep a Changelog.

## [1.0.0-hardened] — 2026-12-15

### Phase 1 — Reliability and concurrency
- Транзакционный ingress dedup с advisory-lock на чат и admission-слотами; `IngressReceipt` TTL и безопасные повторные ответы.
- Персистентный outbox действий (`ActionExecution`): lease, fencing `claim_generation`, идемпотентность, token-bucket лимиты, backoff, DLQ и requeue.
- Circuit breakers для Redis/LLM/внешних проверок, advisory-locked maintenance/demo cleanup, безопасное последовательное чтение Telegram при 503 и сохранение VK long-poll `ts`.

### Phase 2 — Database scale
- Месячные RANGE-партиции для `incidents`, `action_executions`, `audit_log`, `webhook_deliveries`, `audience_events`; конвертация/rollback и maintenance CLI.
- Составные/partial/BRIN индексы, EXPLAIN-проверки, cursor pagination с обратной совместимостью, квоты организаций, tenant context `SET LOCAL app.current_org_id`.
- Advisory-locked `scripts/run_migrations.py`, Compose migrate service и slow-query логирование.

### Phase 3 — Security and 152-FZ
- Cookie-сессии `ec_session`/`ec_csrf` (HttpOnly/Secure/SameSite=Lax), CSRF/Origin защита, SHA-256 хранение сессий, отзыв сессий, парольная политика, login throttles, TOTP.
- Caddy CSP/Permissions-Policy; отключение legacy Telegram widget; MultiFernet keyring и `scripts/rotate_secrets.py`.
- SSRF-защита LLM/вебхуков, анонимные/демо лимиты, scopes/expiry/rotation API-ключей, шифрование чувствительных полей, DSR endpoints и `scripts/dsr_tool.py`, матрица cross-tenant IDOR.

### Phase 4 — LLM economics
- UTC USD-бюджеты организации/платформы (platform/BYOK), pre-I/O hard-stop, ledger дедупликации, deadline propagation.
- Двухуровневый routing fast/strong с secondary provider, калиброванный TF-IDF deflection, метаданные prompt/model/tokens/cost в инцидентах, presets Ollama/vLLM.
- 64-bit SimHash кампании, проверка вложений/отправителя/пересылки, симулятор политик, апелляции/обратная связь, mock L2 gate в `eval.py`.

### Phase 5 — Product governance
- Ручное одобрение + auto-approval по verified domain/invite, onboarding прогресс, приглашения, RBAC owner/admin/viewer, transfer/soft-delete, email verification/password reset/change.
- Тарифы Trial/Free/Pro/Enterprise с квотами, консоль usage, shadow dry-run режим, JSON export/import/rollback политик, дайджесты, анти-фишинг тренажёр.
- Диагностика прав/приватности ботов, i18n ru/en, доступность и мобильные улучшения.

### Phase 6 — Integrations
- Честная матрица возможностей Telegram/VK/Max, Max service и подписанный webhook, мульти-сообщество VK (`VK_GROUPS`) с reconnect backoff.
- Кросс-платформенные identity links/gban/strikes; webhooks `schema_version 1.0`, dual-secret rotation, breaker, jitter retry, payload archive/requeue; JSON/CEF SIEM export и Slack/Discord presets.
- Поведенческий anti-spam: join-to-link velocity, forward blasts, FP rates.

### Phase 7 — Operations and quality
- `/live`, `/ready` (PostgreSQL, Redis, migration head), Prometheus `/metrics` и `/api/panel/superadmin/metrics`: outbox depth/dead/oldest, webhook backlog, layer counters, кампании, cache hits, дневные токены/USD, latency buckets.
- `X-Request-ID` propagation и структурированные JSON-логи движка и ботов; advisory-locked watchdog для зависших действий, доставок, капчи и дрейфа политик.
- `scripts/bench_check.py` (1 000 смешанных запросов, реальные throughput/p50/p95/p99/deflection, `BENCH.md`), идемпотентный `scripts/seed_demo.py`, `scripts/verify_backup_restore.py` с pg_dump/restore/сверкой схемы и строк + опциональный `BACKUP_ENCRYPTION_KEY`.
- Все ошибки basedpyright исправлены без suppression, проверка стала блокирующей; pinned lock-файлы Python, явные версии Docker base images, chaos-тесты (Redis outage, LLM timeout, TG 429, replica contention), Playwright E2E на реальных API/PG/Redis, CI workflow и CHANGELOG.
