# EasyContur final demo polish

Branch `final-demo-polish`, base `overnight-polish` at `d6c2ea4`. Local verification only. No merge, push, live providers or deployment. Root `AGENTS.md` is an unrelated local edit.

Each gate uses synchronous `pwsh -NoProfile -File ./verify.ps1` without skips (including SPA + Space rebuilds, PostgreSQL migration cycle, browser tests and scan), then isolated `ws check` in `hacaton/`. The disposable database suites never run together. Acceptance reruns are not counted twice.

- [x] 1. Chat ranks, moderator commands, interactive review and Telegram appeals. Head `0016_chat_ranks`. Fixed callback guard scope, assertion for the new head and Ruff formatting. Full gate exit 0; workspace 518 passed / 1 skipped, 0 type errors. Adapter tests are offline, not live Telegram.
- [ ] 2. Sign-in hierarchy, rich isolated 14-day Demo and tests.
- [ ] 3. Analytics, staff, shadow and appeal controls, real-stack Playwright, CSS hygiene.
- [ ] 4. Generalized detection, offline quality and dual benchmarks.
- [ ] 5. Real rotation, warning hygiene, rollout and defense documentation, final gate.
