# EasyContur hardening

## CURRENT_STATE

- VK/Max: проверять отдельно привязку беседы, разрешения профиля, журнал исполнения и отсутствие внешних действий в `dry_run`. Тесты с имитацией HTTP не подтверждают права на живой площадке.

### Split moderation and chat analyst

Regression coverage: encrypted fragment expiry and isolation, joined/glued detection, one incident with per-target deletion, shadow mode, ordinary replies, analyst authorization, tenant scope, masked provider payloads, deadlines and fallback. No new durable state or migration. Rollback uses the previous application images; split keys expire in 15 seconds.

### Telegram live-test fixes and active sessions

`verify.ps1` passed 8/8 after preserving delivery IDs for `bot_added` and testing LLM failure notifications with an explicit log chat. Engine: 700 passed, 1 skipped; bots: 261 passed; acceptance reruns: 36 and 26. Zero basedpyright errors. Holdout: 0/100 safe false positives, 283/300 threats detected (94.33%). Both builds, migration cycle, encrypted backup restore, desktop/mobile Playwright and secret scan passed. Non-blocking warnings: pytest-asyncio loop scope, Biome schema, npm devdir and Vite chunks.

Regression coverage: unlinked groups, explicit admin grants, private reply failures, multilingual detection, soft moderation, per-chat incident destinations and session revocation. No new database revision or environment variable. Live Telegram delivery is separate from local verification.

### Configurator organization card

`verify.ps1` passed 8/8 after normalizing line endings in the bot client. Engine: 652 passed, 1 skipped; bots: 240 passed; acceptance reruns: 34 and 26. Zero basedpyright errors, holdout FP 0/100, recall 94.33%. Both web builds and desktop/mobile Playwright passed. Non-blocking warnings: pytest-asyncio loop scope, Biome schema, npm devdir and Vite chunks. Tests cover owner-only preview, rename, stale selection, foreign account, pending approval, bot identity and reply binding. No schema change. Live menu rollout is separate from historical chat recovery.

### Owner profile and Telegram group migration

Local `verify.ps1` passed 8/8: engine 651 passed, 1 skipped; bots 239 passed; acceptance reruns 34 and 26; basedpyright 0 errors. Holdout FP 0/100, recall 94.33%. The PostgreSQL tests cover owner registration via the Configurator, linking, magic login, agreement between bot and panel, organization switching, and migration into a supergroup. Playwright covered profile refresh on focus and navigation with API doubles and desktop/mobile flows with the local stack. No new database revisions or environment variables. Live Telegram and VPS checks are separate.

### Telegram login identity (local)

Configurator: 63 tests passed. Engine Telegram authentication: 9 tests passed on disposable PostgreSQL, including cookie replacement, organization isolation, single use and denial of legacy bot sessions. Chromium onboarding smoke: 11 flows passed with API doubles. No live Telegram or production data used.

### Wave 3: local verification

Source migration chain: `0019_byok` → `0020_advanced` → `0021_antivirus` → `0022_protection` → `0023_trust`. [Panel and adapter contracts](docs/API_GUIDE.md#панель-wave-3).

- Local verification: engine 600 passed, 1 skipped; bots 218 passed. Acceptance reruns: 34 engine, 26 bot. Holdout: 0/100 false positives, 94.33% recall.
- Disposable Alembic cycle, both web builds and desktop/mobile browser checks passed with local PostgreSQL and Redis. Provider and Telegram calls used offline doubles; live checks and deployment remain separate operator gates.

### Earlier waves and historical results

- Wave 2: mandatory Telegram identity, SMTP email verification and recovery, organization BYOK and owner-granted panel ranks. Release gates include loopback SMTP delivery, Telegram binding, rank boundaries and the Alembic cycle. Live mail, bot and model provider checks require separate operator approval.

- Wave 1: Telegram permissions and delivery, explicit group linking, private command replies, transliteration, panel integrations and rules. Organization sync covered by both code and deep-link tests on disposable PostgreSQL. Live provider checks and VPS rollout are separate operator gates.

- Phase 8 local release baseline: `release-phase8-green` (parent `ab89074`). Benchmark: 1,000 requests at 12.0 req/s with LLM disabled (BENCH.md). Hosted CI and live rollout not verified.
- Phase 7 full synchronous `verify.ps1` exit 0: engine 330 passed/1 skipped, vertical slice 34 passed, bots 143 passed, moderator 24 passed, basedpyright 0 errors/0 warnings, web + Space builds (4 Biome warnings), eval + mock L2, smoke, two real-stack browser flows, secret scan and Git checks passed. Alembic `base -> head -> base -> head` on disposable DB.
- Phase 8 Alembic baseline: `0015_integrations`.
- Phase 8: synchronous full verification exit 0 with the same counts as Phase 7. Root `ws check`: 473 passed/1 skipped, zero basedpyright errors (including migrations, bots, scripts and tests), Ruff passed. Holdout binary P/R/F1 1.0000/0.9033/0.9492, 0/100 clean false positives.
- On resumption: read this file and `git log -n 5 --oneline` first. Continue at the first unchecked item. Update after each sub-deliverable and before each commit. Do not advance without a synchronous, full `verify.ps1` exit 0 and the named phase commit. Exercise every migration both ways on a disposable DB. Never inspect `.env` or credentials, spend on live providers, or deploy remotely.
- Preserve approval/onboarding, Playground, Demo, all three Telegram bots, VK, networks/gban, signed webhooks, BYOK analytics, and the Space build.

## Phase 1: concurrency and reliability

- [x] 1.1 Atomic PostgreSQL ingress insert/conflict/returning, scoped platform/bot/update and platform/chat/edit-message identities, revision-aware TTL.
- [x] 1.1 Roll back the claim before a pre-enqueue overload 503; retry loses no event (PostgreSQL test confirms unchanged receipt count after 503 and successful resubmission).
- [x] 1.1 Serialize concurrent updates per chat in database lock admission order, through commit.
- [x] 1.1 Test 20 concurrent redeliveries: one processed, zero duplicate strikes (one incident, one total strike, 19 action-free duplicates).
- [x] 1.2 Persistent ActionExecution outbox with per-chat 20/min and global 30/s token buckets.
- [x] 1.2 Jittered exponential backoff (300s cap, 5 attempts), Telegram 429 Retry-After, terminal dead status and structured diagnostics.
- [x] 1.2 Ordered per-chat dispatch and outbound idempotency keys.
- [x] 1.2 Authorized dead inspection/requeue and queue depth/oldest age in API and console/superadmin UI.
- [x] 1.3 Distributed locks around webhook dispatch, captcha/RO/join maintenance, retention and demo cleanup.
- [x] 1.3 Redis, LLM and TGStat/VK/CAS/Lols circuit breakers and graceful fallbacks.
- [x] Checkpoint: migration upgrade/downgrade/upgrade; tests for concurrency, unmark, buckets, DLQ/requeue, breakers and multi-worker exclusion.
- [x] Update tracker, full synchronous `verify.ps1` exit 0; commit `feat(core): atomic ingress dedup, action outbox rate-limit/DLQ, circuit breakers, and worker locks`.

## Phase 2: database scale

- [x] 2.1 Monthly partition lifecycle and migration for incidents, action_executions, audit_log, webhook_deliveries, audience_events.
- [x] 2.1 Locked scheduler and `scripts/db_maintenance.py`: provision -1..+3 months, prune expired partitions/rows by retention policy, clean dedup keys and sessions.
- [x] 2.2 EXPLAIN incidents, actions, audit, deliveries and chats; migrate appropriate composite/partial/BRIN indexes.
- [x] 2.2 Configurable `DB_SLOW_QUERY_MS` duration logging.
- [x] 2.2 Cursor pagination for incidents, audit and chats; preserve legacy offsets.
- [x] 2.3 Enforce org chat/event-per-minute/webhook/daily LLM quotas with 429/403.
- [x] 2.3 Advisory-locked migration runner and separate Compose entrypoint.
- [x] 2.3 RLS or strict DB session tenant context in addition to API filters.
- [x] Checkpoint: migration cycle and partition/retention, cursor, quota and DB isolation tests (`test_phase2_db_scale.py`).
- [x] Update tracker, full synchronous verification; commit `feat(db): partition lifecycle, EXPLAIN indexes, cursor pagination, tenant quotas, and DB isolation` (`fa33479`).

## Phase 3: security and privacy

- [x] 3.1 Caddy nosniff, DENY, strict-origin-when-cross-origin, Permissions-Policy and SPA/Space-compatible CSP.
- [x] 3.1 Mutating panel Origin/Referer and double-submit CSRF validation; HttpOnly/Secure/SameSite=Lax session cookies.
- [x] 3.1 SHA-256-only sessions, TTL/sliding expiry, IP/UA session list and single/all revoke API/UI.
- [x] 3.1 Password complexity/common breached-password blocklist, IP/account throttles and optional owner/superadmin TOTP.
- [x] 3.1 Disable legacy Telegram Login Widget; assert 404/410.
- [x] 3.2 MultiFernet comma-separated keyring, primary encrypt/any decrypt, `scripts/rotate_secrets.py`.
- [x] 3.2 Custom LLM URL SSRF protection: DNS/CIDRs, schemes, no redirects, explicit env-only local endpoint exceptions.
- [x] 3.2 Anonymous check/Playground deterministic-only; per-IP and global daily caps.
- [x] 3.2 API key scopes, expiry, last use, per-key limits, rotation and revocation audit.
- [x] 3.2 IP caps on demo creation/requests and demo TTL cleanup.
- [x] 3.3 Context limited to masked text/structural hashes, configurable `CONTEXT_CACHE_TTL_SECONDS=1800`.
- [x] 3.3 Volatile no-save context cache separate from persistent Redis in Compose and DEPLOY.
- [x] 3.3 Optional Fernet encryption for sensitive incident/audit excerpts.
- [x] 3.3 Authorized platform-user/org DSR export/purge endpoints and `scripts/dsr_tool.py`.
- [x] Checkpoint: `tests/test_security_hardening.py` covers headers, CSRF/Origin, hashed/revoked sessions, brute force, 2FA, disabled widget, rotation, SSRF, anonymous guard, masked TTL, purge and cross-tenant org/chat/incident/webhook/policy/key authorization matrix.
- [x] Rebuild web and dist-space, update tracker, full synchronous verification; commit `security: panel CSRF/CSP/hashed sessions/2FA, MultiFernet, SSRF/IDOR guards, and 152-FZ minimization`.

## Phase 4: moderation and LLM governance

- [x] 4.1 UTC daily org/global USD tracking (`AI_BUDGET_USD`, input/output per-MTok prices), separate platform/BYOK accounting.
- [x] 4.1 Pre-I/O hard stop, safe L1/review with budget reason.
- [x] 4.1 Idempotent request/dedup-ID token and USD ledger.
- [x] 4.1 Overall deadline propagation, skip network below safety threshold with degraded/deadline reason.
- [x] 4.2 Ambiguous-band FAST to STRONG routing, secondary provider; preserve org/chat/policy/context cache isolation.
- [x] 4.2 Offline-trained calibrated TF-IDF/n-gram artifact, low-overhead scoring and L1 vs L2 deflection measurement.
- [x] 4.2 Every L2 verdict/incident records prompt version, model, input/output tokens and USD; audit config/prompt changes.
- [x] 4.2 Ollama/vLLM-compatible on-prem presets.
- [x] 4.3 64-bit normalized-shingle SimHash, configurable Hamming radius, rolling org/network window, cluster ID in incident/metrics.
- [x] 4.3 Inspect attachment names/MIME/archive/executable/captions, sender_chat, topics and forward origins.
- [x] 4.3 Historical policy simulator endpoint/Playground, FP appeal feedback, verdict reason codes and SLA tracking.
- [x] 4.3 Deterministic mock L2 gate in eval/verify: strict schema, untrusted prompt handling, budget/deadline fallback.
- [x] Checkpoint: hard stop/UTC reset/idempotency/deadline/routing/clustering/metadata/simulator/offline eval tests.
- [x] Update tracker, full synchronous verification; commit `feat(ai): USD budget hard-stop, deadline propagation, two-tier routing, SimHash campaigns, and L2 gate`.

## Phase 5: product governance

- [x] 5.1 Manual approval default, verified-domain/invite auto-approval, onboarding progress, bot permissions/privacy diagnostics API/UI.
- [x] 5.1 Email verification/reset/change, password change, org deletion, ownership transfer, invitations and owner/admin/viewer API/UI enforcement.
- [x] 5.2 Configurable Trial/Free, Pro, Enterprise chat/messages-day/LLM tokens+USD/webhook quotas and Usage & Quotas console.
- [x] 5.2 Org/chat shadow mode evaluates full cascade, records dry_run incidents/traces and suppresses destructive TG/VK actions.
- [x] 5.2 One-click historical policy rollback and JSON import/export API/UI.
- [x] 5.3 Scheduled/on-demand incident digests and live dashboard refresh.
- [x] 5.3 Interactive hygiene/anti-phishing self-check trainer in security/Playground.
- [x] 5.3 Mobile, keyboard, ARIA and reduced-motion audit/fixes; ru/en dictionary and console navigation toggle.
- [x] Checkpoint: RBAC, recovery, tiers, dry-run, rollback and import/export tests.
- [x] Rebuild web/dist-space, update tracker, full synchronous verification; commit `feat(product): RBAC, account recovery, tier quotas, shadow dry-run mode, policy rollback & JSON export`.

## Phase 6: integrations

- [x] 6.1 Truthful Telegram/VK/Max capability API and badge table.
- [x] 6.1 Token-configured profiled Max service; resilient multi-community VK polling/reconnect.
- [x] 6.1 Org-scoped platform identity links and cross-platform gban/strikes.
- [x] 6.2 Outbound schema_version 1.0 and idempotency headers.
- [x] 6.2 Dual active signing secrets, endpoint breakers, jittered retries and console delivery requeue.
- [x] 6.2 JSON/CEF SIEM audit exports and Slack/Discord alert presets.
- [x] 6.3 Join-to-first-link velocity, multi-chat forwarded-channel blasts and per-rule FP rates.
- [x] Checkpoint: capability, dual HMAC, endpoint breaker, SIEM and join velocity tests.
- [x] Update tracker, full synchronous verification; commit `feat(integrations): versioned webhooks, dual-secret rotation, SIEM export, and behavioral anti-spam`.

## Phase 7: operations and quality

- [x] 7.1 Cheap liveness and `/ready` checking PG, Redis and migration head.
- [x] 7.1 Internal Prometheus and superadmin JSON: depth, oldest, dead, layer counters, campaigns, cache hits, daily tokens/USD, check latency buckets.
- [x] 7.1 X-Request-ID propagation and structured JSON engine/bot logs.
- [x] 7.1 Advisory-locked watchdog for stuck actions, stale deliveries, expired captchas and policy drift.
- [x] 7.2 `scripts/bench_check.py`: 1,000 mixed clean/phishing/rule/campaign/duplicate requests, actual throughput/p50/p95/p99/deflection and hardware in BENCH.md.
- [x] 7.2 Idempotent `scripts/seed_demo.py` with chats/rules/dry-run/incidents.
- [x] 7.2 `scripts/verify_backup_restore.py`: pg_dump, isolated restore, schema/row checks; optional BACKUP_ENCRYPTION_KEY documented backup procedure.
- [x] 7.3 Fix 27 baseline type errors without suppression; block verify on basedpyright.
- [x] 7.3 Reproducible backend/frontend locks and explicit Docker base versions.
- [x] 7.3 `tests/test_chaos_resilience.py`: Redis outage, LLM timeout, TG 429, replica contention.
- [x] 7.3 Playwright onboarding/console on real local API/PG/Redis, no mocked API.
- [x] 7.3 `.github/workflows/ci.yml`: ruff, basedpyright, pytest (PG16/Redis7), migration cycle, eval --enforce, web lint/types/build/Space, E2E, dependency/secret audit.
- [x] 7.3 CHANGELOG through hardened release.
- [x] Checkpoint: ready/metrics 401/200, BENCH.md, idempotent seed (15 incidents), encrypted restore (61 tables/46 rows) and zero type errors.
- [x] Update tracker, full synchronous verification; commit `feat(ops): /ready, Prometheus metrics, p50/p95 benchmark, backup verify, zero type errors, and CI`.

## Phase 8: documentation and release

- [x] 8.1 docs/ARCHITECTURE.md: component/dataflow Mermaid, trust boundaries, multi-VPS HA roadmap (managed PG/Redis, object backups, worker separation), FastAPI/PG/Alembic/cache/cascade/Fernet/scrypt/HMAC ADRs.
- [x] 8.1 docs/PRIVACY_152FZ.md: DPIA/threats, per-table retention, masking, LLM/TGStat/VK Stats/CAS/Lols subprocessors, residency and DSR.
- [x] 8.1 docs/USER_GUIDE.md: TG/VK setup, thresholds, shadow rollout and appeals.
- [x] 8.1 docs/DEMO_RUNBOOK.md: live walkthrough, seed warmup, offline fallback.
- [x] 8.1 docs/API_GUIDE.md: errors, limits, dual-signature verification examples in Python/JS/curl; synthetic Python/Node signature checks passed.
- [x] 8.1 Application-root AGENTS.md (map, ownership, invariants, DoD, forbidden ops), MIT LICENSE, docs/TERMS.md and docs/SLA.md.
- [x] 8.2 Reconcile README/SPEC/PLAN/STATE/DEPLOY; verify SPEC and PLAN checkboxes against evidence. Live acceptance remains open.
- [x] 8.2 Align README/SPEC/DEPLOY on 30-minute masked volatile cache and AOF separation.
- [x] 8.2 Document actual Max capabilities/profile versus post-cutover live token rollout.
- [x] 8.2 Add DEADENDS operational incident/postmortem log.
- [x] 8.2 Reorganize STATE into head/invariants, automated verify/benchmark/types/IDOR/security/chaos, and manual VPS/live TG/live LLM/token rotation gates.
- [x] Checkpoint: rebuild web/Space, synchronous full verify exit 0 and clean repository scan; manual checks remain in STATE.md.
- [x] Local release checkpoint: `docs: add complete architecture, 152-FZ, user/demo/API guides, AGENTS.md, and sync project status`. Identify by tag `release-phase8-green`; no publication or deployment in overnight mode. Unrelated Git-root AGENTS.md excluded.
- [x] Release evidence: `git log --oneline 5ffb798..release-phase8-green`, BENCH.md, STATE.md and DEPLOY.md. Further work isolated on `overnight-polish`.
