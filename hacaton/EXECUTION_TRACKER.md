# EasyContur hardening

## CURRENT_STATE

- Current phase: 4, starting LLM economics. Phase 3 complete and verified: Caddy CSP/Permissions-Policy, HttpOnly/Secure/SameSite=Lax cookie sessions with Origin/Referer + double-submit CSRF, SHA-256-only sessions with IP/UA/sliding TTL/list/single+all revoke, password blocklist+complexity, login IP/account throttles, optional owner/superadmin TOTP, legacy Telegram widget disabled (410), MultiFernet keyring + scripts/rotate_secrets.py, custom LLM URL SSRF (scheme/DNS/CIDR/no-redirect/env-only local allowlist), anonymous check deterministic + daily caps, demo IP caps, API key scopes/expiry/per-key limits/rotation/revocation audit, masked ephemeral context cache TTL 1800 + separate volatile redis_context, optional Fernet encryption for incident/audit excerpts, DSR export/purge endpoints + scripts/dsr_tool.py, cross-tenant authorization matrix.
- Last green commit: Phase 3 checkpoint commit (see `git log -n 1 --oneline`), full synchronous `verify.ps1` exit 0 (engine 299 passed/1 skipped, vertical slice 34 passed, bots 137 passed, moderator 24 passed, web build + Space build, smoke, secret scan); Alembic `base -> head -> base -> head` cycle verified on disposable DB.
- Current Alembic source head: `0012_security_phase3`; committed head `0012_security_phase3`.
- Remaining: Phase 4-8 unchecked items below.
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
- [ ] Checkpoint: migration cycle and partition/retention, cursor, quota and DB isolation tests.
- [ ] Update tracker, full synchronous verification; commit `feat(db): partition lifecycle, EXPLAIN indexes, cursor pagination, tenant quotas, and DB isolation`.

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
- [ ] Checkpoint: `tests/test_security_hardening.py` covers headers, CSRF/Origin, hashed/revoked sessions, brute force, 2FA, disabled widget, rotation, SSRF, anonymous guard, masked TTL, purge and cross-tenant org/chat/incident/webhook/policy/key authorization matrix.
- [ ] Rebuild web and dist-space, update tracker, full synchronous verification; commit `security: panel CSRF/CSP/hashed sessions/2FA, MultiFernet, SSRF/IDOR guards, and 152-FZ minimization`.

## Phase 4: moderation and LLM governance

- [ ] 4.1 UTC daily org/global USD tracking (`AI_BUDGET_USD`, input/output per-MTok prices), separate platform/BYOK accounting.
- [ ] 4.1 Pre-I/O hard stop, safe L1/review with budget reason.
- [ ] 4.1 Idempotent request/dedup-ID token and USD ledger.
- [ ] 4.1 Overall deadline propagation, skip network below safety threshold with degraded/deadline reason.
- [ ] 4.2 Ambiguous-band FAST to STRONG routing, secondary provider; preserve org/chat/policy/context cache isolation.
- [ ] 4.2 Offline-trained calibrated TF-IDF/n-gram artifact, low-overhead scoring and L1 vs L2 deflection measurement.
- [ ] 4.2 Every L2 verdict/incident records prompt version, model, input/output tokens and USD; audit config/prompt changes.
- [ ] 4.2 Ollama/vLLM-compatible on-prem presets.
- [ ] 4.3 64-bit normalized-shingle SimHash, configurable Hamming radius, rolling org/network window, cluster ID in incident/metrics.
- [ ] 4.3 Inspect attachment names/MIME/archive/executable/captions, sender_chat, topics and forward origins.
- [ ] 4.3 Historical policy simulator endpoint/Playground, FP appeal feedback, verdict reason codes and SLA tracking.
- [ ] 4.3 Deterministic mock L2 gate in eval/verify: strict schema, untrusted prompt handling, budget/deadline fallback.
- [ ] Checkpoint: hard stop/UTC reset/idempotency/deadline/routing/clustering/metadata/simulator/offline eval tests.
- [ ] Update tracker, full synchronous verification; commit `feat(ai): USD budget hard-stop, deadline propagation, two-tier routing, SimHash campaigns, and L2 gate`.

## Phase 5: product governance

- [ ] 5.1 Manual approval default, verified-domain/invite auto-approval, onboarding progress, bot permissions/privacy diagnostics API/UI.
- [ ] 5.1 Email verification/reset/change, password change, org deletion, ownership transfer, invitations and owner/admin/viewer API/UI enforcement.
- [ ] 5.2 Configurable Trial/Free, Pro, Enterprise chat/messages-day/LLM tokens+USD/webhook quotas and Usage & Quotas console.
- [ ] 5.2 Org/chat shadow mode evaluates full cascade, records dry_run incidents/traces and suppresses destructive TG/VK actions.
- [ ] 5.2 One-click historical policy rollback and JSON import/export API/UI.
- [ ] 5.3 Scheduled/on-demand incident digests and live dashboard refresh.
- [ ] 5.3 Interactive hygiene/anti-phishing self-check trainer in security/Playground.
- [ ] 5.3 Mobile, keyboard, ARIA and reduced-motion audit/fixes; ru/en dictionary and console navigation toggle.
- [ ] Checkpoint: RBAC, recovery, tiers, dry-run, rollback and import/export tests.
- [ ] Rebuild web/dist-space, update tracker, full synchronous verification; commit `feat(product): RBAC, account recovery, tier quotas, shadow dry-run mode, policy rollback & JSON export`.

## Phase 6: integrations

- [ ] 6.1 Truthful Telegram/VK/Max capability API and badge table.
- [ ] 6.1 Token-configured profiled Max service; resilient multi-community VK polling/reconnect.
- [ ] 6.1 Org-scoped platform identity links and cross-platform gban/strikes.
- [ ] 6.2 Outbound schema_version 1.0 and idempotency headers.
- [ ] 6.2 Dual active signing secrets, endpoint breakers, jittered retries and console delivery requeue.
- [ ] 6.2 JSON/CEF SIEM audit exports and Slack/Discord alert presets.
- [ ] 6.3 Join-to-first-link velocity, multi-chat forwarded-channel blasts and per-rule FP rates.
- [ ] Checkpoint: capability, dual HMAC, endpoint breaker, SIEM and join velocity tests.
- [ ] Update tracker, full synchronous verification; commit `feat(integrations): versioned webhooks, dual-secret rotation, SIEM export, and behavioral anti-spam`.

## Phase 7: operations and quality

- [ ] 7.1 Cheap liveness and `/ready` checking PG, Redis and migration head.
- [ ] 7.1 Internal Prometheus and superadmin JSON: depth, oldest, dead, layer counters, campaigns, cache hits, daily tokens/USD, check latency buckets.
- [ ] 7.1 X-Request-ID propagation and structured JSON engine/bot logs.
- [ ] 7.1 Advisory-locked watchdog for stuck actions, stale deliveries, expired captchas and policy drift.
- [ ] 7.2 `scripts/bench_check.py`: 1,000 mixed clean/phishing/rule/campaign/duplicate requests, actual throughput/p50/p95/p99/deflection and hardware in BENCH.md.
- [ ] 7.2 Idempotent `scripts/seed_demo.py` with chats/rules/dry-run/incidents.
- [ ] 7.2 `scripts/verify_backup_restore.py`: pg_dump, isolated restore, schema/row checks; optional BACKUP_ENCRYPTION_KEY documented backup procedure.
- [ ] 7.3 Fix 27 baseline type errors without suppression; block verify on basedpyright.
- [ ] 7.3 Reproducible backend/frontend locks and explicit Docker base versions.
- [ ] 7.3 `tests/test_chaos_resilience.py`: Redis outage, LLM timeout, TG 429, replica contention.
- [ ] 7.3 Playwright onboarding/console on real local API/PG/Redis, no mocked API.
- [ ] 7.3 `.github/workflows/ci.yml`: ruff, basedpyright, pytest (PG16/Redis7), migration cycle, eval --enforce, web lint/types/build/Space, E2E, dependency/secret audit.
- [ ] 7.3 CHANGELOG through hardened release.
- [ ] Checkpoint: verify ready/metrics, measured benchmark, demo seed, restore and zero type errors.
- [ ] Update tracker, full synchronous verification; commit `feat(ops): /ready, Prometheus metrics, p50/p95 benchmark, backup verify, zero type errors, and CI`.

## Phase 8: documentation and release

- [ ] 8.1 docs/ARCHITECTURE.md: component/dataflow Mermaid, trust boundaries, multi-VPS HA roadmap (managed PG/Redis, object backups, worker separation), FastAPI/PG/Alembic/cache/cascade/Fernet/scrypt/HMAC ADRs.
- [ ] 8.1 docs/PRIVACY_152FZ.md: DPIA/threats, per-table retention, masking, LLM/TGStat/VK Stats/CAS/Lols subprocessors, residency and DSR.
- [ ] 8.1 docs/USER_GUIDE.md: TG/VK setup, thresholds, shadow rollout and appeals.
- [ ] 8.1 docs/DEMO_RUNBOOK.md: live walkthrough, seed warmup, offline fallback.
- [ ] 8.1 docs/API_GUIDE.md: errors, limits, dual-signature verification examples in Python/JS/curl.
- [ ] 8.1 Repository AGENTS.md (map, ownership, invariants, DoD, forbidden ops), MIT LICENSE, docs/TERMS.md and docs/SLA.md.
- [ ] 8.2 Reconcile README/SPEC/PLAN/STATE/DEPLOY; verify SPEC and PLAN checkboxes against evidence.
- [ ] 8.2 Align README/SPEC/DEPLOY on 30-minute masked volatile cache and AOF separation.
- [ ] 8.2 Document actual Max capabilities/profile versus post-cutover live token rollout.
- [ ] 8.2 Add DEADENDS operational incident/postmortem log.
- [ ] 8.2 Reorganize STATE into head/invariants, automated verify/benchmark/types/IDOR/security/chaos, and manual VPS/live TG/live LLM/token rotation gates.
- [ ] Checkpoint: rebuild web/Space, synchronous full verify exit 0 and ws scan; reconcile all tracker items with evidence.
- [ ] Commit `docs: add complete architecture, 152-FZ, user/demo/API guides, AGENTS.md, and sync project status`; check clean status, push origin main only if reachable and clean.
- [ ] Report eight hashes, measured req/s and percentiles, measured type error count and exact operator rollout commands; do not deploy.
