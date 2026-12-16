# EasyContur final demo polish

Branch `final-demo-polish`, base `overnight-polish` at `d6c2ea4`. Local verification only. No merge, push, live providers or deployment. Root `AGENTS.md` is an unrelated local edit.

Each gate uses synchronous `pwsh -NoProfile -File ./verify.ps1` without skips (including SPA + Space rebuilds, PostgreSQL migration cycle, browser tests and scan), then isolated `ws check` in `hacaton/`. The disposable database suites never run together. Acceptance reruns are not counted twice.

- [x] 1. Chat ranks, moderator commands, interactive review and Telegram appeals. Head `0016_chat_ranks`. Fixed callback guard scope, assertion for the new head and Ruff formatting. Full gate exit 0; workspace 518 passed / 1 skipped, 0 type errors. Adapter tests are offline, not live Telegram.
- [x] 2. Primary Войти and one secondary Demo entry. Five temporary chats, 70 daily rows, 15 ranks, 46 incidents, four appeals, 12 historical delivery logs and two non-requeueable dead letters. IP limits, tenant isolation and TTL tested. Full gate exit 0 including desktop/mobile and Space; workspace 520 passed / 1 skipped, 0 type errors.
- [x] 3. Dashboard with four UTC windows and chat filter; staff, shadow and appeal controls. No fabricated hourly history for pre-counter rows. Operational totals exclude Demo; E2E distinguishes appeal and incident cards. Full gate exit 0 including Playwright rank lifecycle, shadow reload, both resolutions and nonzero chart. Workspace 524 passed / 1 skipped, 0 type errors. `biome check src --error-on-warnings` passed.
- [x] 4. Structural normalization and contextual offers recovered 1 phishing, 2 recruitment, 6 scam and 3 spam misses. Remaining: 5 recruitment, 12 toxicity. Unchanged holdout 283/300, 0/100 clean FP, macro F1 .7496, mock L2 passed. Cross-category predictions 160 to 164. Holdout informed error analysis; confirm on independent data before recalibration. [BENCH](hacaton/BENCH.md): 19.46 vs 16.43 req/s (1,000 each, LLM disabled, ingest includes duplicate receipts). Full gate exit 0; workspace 557 passed / 1 skipped, 0 type errors.
- [ ] 5. Real rotation, warning hygiene, rollout and defense documentation, final gate.
