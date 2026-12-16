# EasyContur overnight release QA

## CURRENT_PASS

All four local passes complete within the scope below. Review `git log --oneline main..overnight-polish`. Base `main` = `release-phase8-green` = `88ab047`. No push, merge, live services or deployment. Preserve unrelated root AGENTS.md. Hosted CI and operator acceptance remain open in [STATE](hacaton/STATE.md).

- [x] Pass 1: populated 0008 -> head -> 0008 -> head and functional integration. Full verification 8/8 exit 0 including repository scan, workspace 483 passed/1 skipped, 0 type errors. Historical Column.copy deprecation: 98 warnings.
- [x] Pass 2 (reliability only): synthetic concurrency and failure handling. Full verification 8/8 exit 0 including scan, workspace 488 passed/1 skipped, 0 type errors. Offensive red-team and bypass testing not performed.
- [x] Pass 3: offline moderation quality, clean holdout, profile and benchmark. Full rerun 8/8 exit 0 including both builds and scan, 358 engine and 143 bot tests passed, one skipped. Workspace zero type errors. Not exhaustive adversarial coverage.
- [x] Pass 4: local browser QA, [pitch](hacaton/docs/PITCH_AND_QA.md), [upgrade runbook](hacaton/docs/VPS_UPGRADE_RUNBOOK.md) and release checks. Ready for review, not deployed.

Each gate: isolated `ws check` from hacaton, synchronous `pwsh -NoProfile -File W:\projects\hacaton\verify.ps1` without skips, `ws scan W:\projects`, staged diff check. Never overlap PostgreSQL suites.

## FINDINGS_LOG

- P4 final: isolated `ws check` 501 passed/1 skipped, Ruff clean, basedpyright 0 errors/warnings, 98 historical SQLAlchemy deprecations. Synchronous `verify.ps1` without skip flags: 8/8 exit 0. Engine 358 passed/1 skipped, bots 143 passed (acceptance reruns 34 and 24, not additive); holdout unchanged, mock L2 passed. Migration cycle, encrypted restore (61 tables, 46 rows), both builds, Chromium and separate `ws scan W:\projects` passed. Existing pytest-asyncio, Biome (4 CSS warnings and config notices), npm and Vite import/chunk warnings remain.
- P4: both Vite builds and real local Chromium desktop/mobile rerun passed, including returning login and authenticated trainer. Added two-minute demo, verified-only metrics and 15 judge answers. Existing template assignments unchanged; runbook now checks both template revisions before comparison.
- P4: login regression passed. Mobile public Playground then logged a failed trainer scenarios request; the trainer requires an organization but rendered only on the public page. Moved it to console Playground and check for loaded scenarios there and no anonymous trainer.
- P4: added console error assertions. Initial onboarding failed on the anonymous login page's unnecessary `/api/panel/me` request. Guarded the probe with the console's session hint; added anonymous and returning-user checks. The offline Space check permits only the explicitly aborted branding request's blocked-client console diagnostic.
- P4: local Chromium reproduced stale Rules values after import. Refresh after import/rollback and per-chat draft isolation passed real-stack regression. Desktop/mobile, public, auth, onboarding, diagnostics, usage, policy, incident, outbox, superadmin and offline Space smoke passed. Shadow and appeal mutations used browser API, not dedicated controls. No live messaging or exhaustive accessibility audit.
- P4: tracked environment template adds 21 unique names vs 5ffb798, removes none, duplicates VK_GROUPS. Runbook requires an operator-approved release SHA, verified restore before upgrade and schema compatibility before image rollback. No remote commands executed.

- P3: second verification exited 1 in the Space build. Standalone `npm.cmd run build:space` immediately succeeded and regenerated the same asset names. Cause not isolated; no suppression or build changes.

- P3: ws check 501 passed/1 skipped, 0 type errors. First full verification timed out after 25 minutes in section 3; no pytest process or active verification DB connections remained. Not counted as a pass.

- P3: regenerated BENCH.md on /internal/events-for-org (1,000 HTTP 200, concurrency 10, local memory cache). 15.06 req/s, p50/95/99 625.191/1176.782/1485.99 ms, L0 140/L1 860, no LLM calls by configuration. One run, not causal evidence of a speedup.

- P3: synthetic announcement variants at Hamming distances 9 and 11 fit the existing 12-bit radius. Added organization-wide grouping and unrelated-conversation controls; no reason to widen the threshold.

- P3: five initial normalization failures; fixed canonical equivalence, Latin accents and two false blocks in technical discussion. 12 offline cases passed, TF-IDF artifact loaded. Unchanged holdout: 271/300 threats flagged, 0/100 clean FP; binary P/R/F1 1.0000/0.9033/0.9492, macro F1 0.7332. Mock L2 passed. No holdout recall gain demonstrated.
- P3: disposable ASGI/NullPool profile, 3 warm-ups then 20 sequential HTTP 200 requests each. Anonymous check 2 SQL statements, p50/p95 93.8/201.3 ms; tenant check 8, 101.9/211.5 ms; tenant ingest 30, 126.3/232.4 ms. Connection setup included, first anonymous 2435 ms excluded. Not production latency. No specific query defect established.

- P2: 9/9 focused resilience tests passed. Added five bounded scenarios for edit revisions, concurrent link/policy writes, one effective dead-letter requeue, mocked provider faults/recovery and isolated pool recovery. No production defect reproduced. No route-by-route vulnerability or bypass audit; do not infer security clearance.

- P1 fixed: protected incident and audit envelopes included in rotation with bounded streaming, dry-run and original-value checks. Synthetic DSR export after retiring old key passed; mocked connection, not a production rotation drill.

- P1 fixed: shadow threshold decisions suppress execution and mark incidents, replay retains dry_run, Redis JSON writes now pair with GET, rolling SimHash counts active members. All seven integration and twelve related tests passed. Wipe inline contract retained; actual duplicate dispatch unconfirmed.
- P1: transaction-local tenant context, not database RLS; existing maintenance/bot/superadmin tests exercise separate flows. Explicit SPA/Space origins and DSR key overlap passed offline. Wildcard cross-site cookie flows not established. Initial rotation omission fixed above.

- P1: fresh 0001 uses current ORM metadata, so test derives and checks the 0008 schema by downgrade before seeding. Populated 22 synthetic rows in 11 tables; head -> 0008 -> head after seeding, API reads and committed incident PATCH passed locally. No migration fix indicated.
- P1 candidates: early raid/flood decisions in shadow, missing replay flag, duplicate-author Redis representation, SimHash counts, inline versus persisted wipe dispatch. Confirm with focused tests before patching.
- P1 reproductions: 6 failed, 1 passed. Flood, duplicate and join thresholds returned live decisions in shadow; replay lost dry_run; Redis missed the third distinct author; cluster size stalled at two. Shared Telegram/VK budget test passed.

- Baseline: corrected four inaccurate column type annotations without changing SQL, formatted three files. Workspace 473 passed/1 skipped, zero type errors. Full verification 8/8 exit 0, two browser flows, four Biome warnings. Repository scan clean. Pre-existing unrelated working-tree change: root AGENTS.md.
