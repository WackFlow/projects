// Built SPA, intercepted in Chromium: no HTTP server, account, DB or provider required.
const assert = require("node:assert/strict");
const path = require("node:path");
const fs = require("node:fs");
if (!process.env.PLAYWRIGHT_BROWSERS_PATH && fs.existsSync("W:\\cache\\playwright")) {
  process.env.PLAYWRIGHT_BROWSERS_PATH = "W:\\cache\\playwright";
}
const cache = "W:\\cache\\npm\\_npx";
const paths =
  process.platform === "win32" && fs.existsSync(cache)
    ? fs.readdirSync(cache).map((entry) => path.join(cache, entry))
    : [];
const { chromium } = require(
  process.env.PLAYWRIGHT_MODULE || require.resolve("playwright", { paths: [__dirname, ...paths] }),
);
const origin = "https://console.invalid";
const dist = path.resolve(__dirname, "../dist");
const names = ["helper", "moderator", "senior", "admin", "director"];
const empty = {
  configured: false,
  enabled: false,
  protocol: null,
  base_url: null,
  key_masked: null,
  text_model: null,
  vision_model: null,
  stt_model: null,
};

async function scenario(browser, rank, owner = false) {
  const page = await browser.newPage({ serviceWorkers: "block" });
  page.setDefaultTimeout(5000);
  await page.context().addCookies([{ name: "ec_csrf", value: "fixture", url: origin }]);
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.name));
  const role = owner ? "owner" : "chat_moderator";
  const access = { role, panel_rank: rank, full_access: rank === 5 };
  const org = { id: 1, name: "Test", status: "approved", is_demo: false, ...access };
  const chat = {
    id: 42,
    title: "Assigned",
    platform: "telegram",
    external_id: "-123",
    status: "active",
    panel_rank: rank,
    mode: "balanced",
    policy_version: 1,
    settings: { review_threshold: 40, block_threshold: 75, rules_text: "Existing" },
  };
  const incident = {
    id: 8,
    verdict: "review",
    text: "Assigned incident",
    status: "new",
    platform: "telegram",
    chat_id: "-123",
    trace: { step: "fixture-trace" },
    created_at: new Date().toISOString(),
  };
  const staff = names.map((name, index) => ({
    user_id: String(201 + index),
    rank: name,
    panel_access: false,
  }));
  const calls = [];
  let resolved = false;
  let byok = empty;
  let fail = false;
  const sample = `fixture-only-${crypto.randomUUID()}`;
  const vtSample = require("node:crypto").randomBytes(32).toString("hex");
  let vtConfigured = false;
  await page.route("**/*", async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.origin !== origin) return route.abort();
    if (url.pathname.startsWith("/app/"))
      return route.fulfill({ path: path.join(dist, "index.html") });
    if (/^\/assets\/[\w.-]+$/.test(url.pathname))
      return route.fulfill({ path: path.join(dist, url.pathname) });
    if (!url.pathname.startsWith("/api/")) return route.abort();
    const method = request.method();
    const endpoint = url.pathname.replace(/^\/api\/panel/, "");
    const body = request.postDataJSON() || {};
    if (method !== "GET" && request.headers()["x-csrf-token"] !== "fixture") errors.push("csrf");
    const { api_key, virustotal_api_key, ...fields } = body;
    if (virustotal_api_key !== undefined && endpoint !== "/integrations") errors.push("VT scope");
    calls.push({ method, endpoint, fields, hasKey: api_key !== undefined });
    const ok = (json) => route.fulfill({ json });
    if (endpoint === "/api/public/config") return ok({});
    if (endpoint === "/me")
      return ok({
        ...access,
        org,
        onboarding_complete: true,
        user: { id: 101, telegram_id: 101, telegram_verified: true },
      });
    if (endpoint === "/organizations") return ok({ active_org_id: 1, organizations: [org] });
    if (endpoint === "/auth/sessions") return ok({ items: [] });
    if (endpoint === "/chats")
      return ok({
        items: [
          chat,
          ...(rank < 5
            ? [
                { ...chat, id: 43, title: "Junior", panel_rank: 1 },
                { ...chat, id: 44, title: "Unassigned", panel_rank: 0 },
              ]
            : [
                {
                  ...chat,
                  id: 45,
                  title: "Second",
                  settings: { ...chat.settings, advanced: { trust_threshold: 0 } },
                },
              ]),
        ],
      });
    if (rank === 5 && endpoint === "/chats/42/analyst") {
      const summary = {
        mood: "mixed",
        topics: ["Оплата"],
        risk: "medium",
        sample_size: 8,
        flagged: 2,
        byok_available: owner,
      };
      if (fail) return route.fulfill({ status: 403, json: { detail: sample } });
      if (method === "GET") return ok(summary);
      if (method === "POST")
        return ok({
          ...summary,
          source: owner ? "byok" : "fallback",
          reason: owner ? null : "no_byok",
          answer: `<b>Оплата</b> ${"я".repeat(150)}`,
        });
    }
    if (rank === 5 && endpoint === "/chats/45/analyst" && method === "GET")
      return ok({
        mood: "unknown",
        topics: [],
        risk: "unknown",
        sample_size: 0,
        flagged: 0,
        byok_available: false,
      });
    if (endpoint === "/chats/45/staff" && rank === 5) return ok({ items: [] });
    if (endpoint === "/chats/42/staff" && rank >= 3) return ok({ items: staff });
    if (endpoint.startsWith("/chats/42/staff/") && rank >= 3) return ok({ ok: true });
    if (endpoint === "/chats/42" && method === "PATCH" && rank >= 3)
      return ok(Object.assign(chat, body));
    if (owner && endpoint === "/chats/42/copy-to-org" && method === "POST") {
      if (request.postData()) errors.push("copy body");
      return fail ? route.fulfill({ status: 403, json: {} }) : ok({ copied: 1 });
    }
    if (rank === 5 && endpoint === "/integrations") {
      if (method === "PUT") {
        if (Object.keys(body).length !== 1 || ![vtSample, ""].includes(virustotal_api_key))
          errors.push("VT payload");
        if (fail) return route.fulfill({ status: 422, json: { detail: vtSample } });
        vtConfigured = Boolean(virustotal_api_key);
      }
      return ok({ ok: true, virustotal: { key_configured: vtConfigured } });
    }
    if (endpoint === "/incidents") return ok({ items: [incident], total: 1 });
    if (endpoint === "/incidents/8/executions") return ok({ items: [] });
    if (endpoint === "/appeals")
      return ok({
        items: resolved
          ? []
          : [
              {
                id: 3,
                incident_id: 8,
                incident,
                status: "open",
                reason: "Review",
                created_at: incident.created_at,
              },
            ],
        total: resolved ? 0 : 1,
        can_resolve: true,
      });
    if (endpoint === "/appeals/3" && method === "PATCH") {
      resolved = true;
      return ok({ ok: true });
    }
    if (rank === 5 && ["/byok", "/byok/models"].includes(endpoint)) {
      if (api_key !== undefined && api_key !== sample) errors.push("Unexpected key");
      if (
        ["POST", "PUT"].includes(method) &&
        !api_key &&
        (!byok.configured || fields.protocol !== byok.protocol || fields.base_url !== byok.base_url)
      )
        errors.push("Key reuse outside saved destination");
      if (fail) return route.fulfill({ status: 422, json: { detail: sample } });
      if (endpoint === "/byok/models" && method === "POST")
        return ok({
          models:
            fields.protocol === "anthropic"
              ? ["claude"]
              : ["org/model-v1", "vision", "whisper", "changed"],
        });
      if (method === "PUT") byok = { ...fields, configured: true, key_masked: "********1234" };
      if (method === "DELETE") byok = empty;
      return ok(byok);
    }
    errors.push(`${method} ${endpoint}`);
    return route.fulfill({ status: 403, json: { detail: "Denied" } });
  });
  const go = (section) => page.goto(`${origin}/app/${section}`);
  const loc = (selector) => page.locator(selector);
  const absent = async (selector) => assert.equal(await loc(selector).count(), 0, selector);
  const button = (name) => page.getByRole("button", { name, exact: true });
  const wait = (text) => page.getByText(text, { exact: true }).first().waitFor();
  const last = (endpoint) => calls.findLast((call) => call.endpoint === endpoint);
  const noLeak = async (value = sample) =>
    assert.ok(
      !(await page.evaluate(
        (s) =>
          [
            document.body.textContent,
            JSON.stringify(localStorage),
            JSON.stringify(sessionStorage),
            location.href,
          ].some((value) => value.includes(s)),
        value,
      )),
    );
  try {
    await go(rank < 5 ? "llm" : "chats");
    await wait("Assigned");
    if (rank < 5) {
      await absent("#chat-mood,#analyst-question");
      assert.equal(last("/chats/42/analyst"), undefined);
    } else {
      const panel = page.getByRole("region", { name: "Настроение чата" });
      const input = panel.getByLabel("Вопрос о чате");
      await wait("Смешанное");
      await wait("Темы: Оплата");
      assert.equal(await input.getAttribute("maxlength"), "500");
      await input.fill("   ");
      assert.ok(await button("Задать вопрос").isDisabled());
      await input.fill("  О чём спорят?  ");
      await button("Задать вопрос").click();
      await wait(owner ? "Модель организации (BYOK)" : "Локальный ответ");
      assert.deepEqual(last("/chats/42/analyst").fields, { question: "О чём спорят?" });
      await panel.getByText(/<b>Оплата<\/b>/).waitFor();
      await page.setViewportSize({ width: 360, height: 740 });
      assert.ok(
        await panel.evaluate((el) => el.scrollWidth <= el.clientWidth && el.clientWidth <= 360),
      );
      await page.setViewportSize({ width: 1280, height: 720 });
      await input.fill("Черновик");
      await wait("Second");
      await page.getByText("Second", { exact: true }).click();
      await wait("Пока нет сообщений для анализа.");
      assert.equal(await input.inputValue(), "");
      await absent(".analyst-answer");
      await page.getByText("Assigned", { exact: true }).click();
      await wait("Смешанное");
      fail = true;
      await button("Обновить сводку").click();
      await wait("Нет доступа к аналитике этого чата.");
      await absent("#analyst-question");
      await noLeak();
      fail = false;
      await button("Обновить сводку").click();
      await wait("Смешанное");
    }
    if (!owner) assert.equal(await page.getByRole("button", { name: "Отвязать чат" }).count(), 0);
    if (rank < 5) {
      assert.equal(new URL(page.url()).pathname, "/app/chats");
      assert.deepEqual(
        await loc(".console-nav a").evaluateAll((links) => links.map((a) => a.pathname)),
        ["/app/chats", "/app/incidents", ...(rank >= 3 ? ["/app/rules"] : [])],
      );
      await absent('[role="tablist"],#chat-title,[data-action="panel-access"]');
      assert.equal(await page.getByText("Unassigned").count(), 0);
      if (rank <= 2) {
        await absent('#chat-shadow,#staff-add,a[href*="rules"]');
        await go("rules?chat=42");
        await wait("Assigned");
        await absent("#advanced-vision_enabled,#copy-to-org,#vt-key");
        assert.equal(new URL(page.url()).pathname, "/app/chats");
      }
      await go("settings");
      await wait("Аккаунт");
      await absent("#members-title");
      await go("incidents");
      await loc(".incident-actions").waitFor();
      assert.equal(await loc(".incident-actions button").count(), 1);
      await page.getByText("Trace JSON", { exact: true }).click();
      await loc("article:not([data-appeal-id]) pre").filter({ hasText: "fixture-trace" }).waitFor();
      await button("Журнал исполнения").click();
      await wait("Журнал исполнения действий");
      await loc('[data-testid="appeal-trace"] summary').click();
      await loc('[data-testid="appeal-trace"] pre').filter({ hasText: "fixture-trace" }).waitFor();
      await Promise.all([
        page.waitForResponse((response) => response.url().includes("/appeals?")),
        page.getByTestId(rank % 2 ? "appeal-accept" : "appeal-reject").click(),
      ]);
      assert.equal(last("/appeals/3").fields.status, rank % 2 ? "resolved" : "rejected");
      await go("chats");
      await wait("Assigned");
    }
    if (rank >= 3) {
      await loc("#staff-add").waitFor();
      assert.equal(await loc("#staff-rank option").count(), owner ? 5 : rank - 1);
      await loc("#staff-user-id").fill("101");
      assert.ok(await loc("#staff-add").isDisabled());
      await loc("#staff-user-id").fill("333");
      await loc("#staff-add").click();
      const row = '[data-staff-id="333"]';
      await loc(row).waitFor();
      assert.equal(last("/chats/42/staff/333").fields.rank, "helper");
      if (owner) {
        const toggle = loc(`${row} [data-action="panel-access"]`);
        for (const enabled of [true, false, true]) {
          page.once("dialog", (d) => d.accept());
          await toggle.click();
          await button(enabled ? "Отозвать доступ к панели" : "Выдать доступ к панели")
            .first()
            .waitFor();
          await loc(`${row} button[data-action="panel-access"]`)
            .filter({ hasText: enabled ? "Отозвать" : "Выдать" })
            .waitFor();
          assert.deepEqual(
            last("/chats/42/staff/333/panel-access").fields,
            enabled ? { enabled, expected_rank: "helper" } : { enabled },
          );
        }
      } else {
        await absent(`[data-staff-id="${200 + rank}"] button,[data-action="panel-access"]`);
      }
      await loc(`${row} select`).selectOption("moderator");
      await loc(`${row} [data-action="save"]`).click();
      await loc(`${row} [data-rank="moderator"]`).waitFor();
      if (owner)
        await loc(`${row} [data-action="panel-access"]`).filter({ hasText: "Выдать" }).waitFor();
      await loc(`${row} [data-action="remove"]`).click();
      await loc(`${row} [data-action="confirm"]`).click();
      await loc(row).waitFor({ state: "detached" });
      assert.equal(last("/chats/42/staff/333").method, "DELETE");
      if (rank < 5) {
        await page.getByText("Junior", { exact: true }).click();
        await absent('#chat-shadow,#staff-add,a[href*="?chat="]');
        await go("rules?chat=43");
        await loc("#rules-chat-select").waitFor();
        await absent('#rules-chat-select option[value="43"],#rules-lols-key');
        await go("rules?chat=42");
        await loc("#rules-text").fill("New rules");
        assert.equal(await loc("#rules-incident-cards").isChecked(), false);
        await loc("#rules-incident-cards").check();
        await loc("#rules-preset").selectOption({ label: "Мягкий" });
        await loc("#advanced-vision_enabled").check();
        await absent("#copy-to-org,#vt-key");
        await button("Сохранить настройки").click();
        await loc(".success-text").waitFor();
        const patch = last("/chats/42").fields;
        assert.equal(patch.settings.rules_text, "New rules");
        assert.equal(patch.mode, "auto");
        assert.equal(patch.settings.block_threshold, 85);
        assert.equal(patch.settings.advanced.moderation_preset, "soft");
        assert.equal(patch.settings.advanced.incident_cards_in_group, true);
        assert.equal(patch.settings.advanced.vision_enabled, true);
        assert.ok(!("lols_api_key" in patch.settings || "admins" in patch.settings));
      }
    }
    if (rank === 5) {
      await go("rules?chat=42");
      const field = (name) => loc(`#advanced-${name}`);
      await field("trust_threshold").waitFor();
      assert.equal(await field("trust_threshold").inputValue(), "50");
      assert.equal(await field("sticker_ttl_days").inputValue(), "7");
      assert.equal(await field("warn_threshold").inputValue(), "0");
      if (!owner) await absent("#copy-to-org");
      else {
        const copy = loc("#copy-to-org");
        await field("trust_threshold").fill("101");
        assert.ok(await copy.isDisabled());
        await button("Сохранить настройки").click();
        await page.getByText(/Порог доверия: укажите/).waitFor();
        assert.ok(!last("/chats/42"));
        const advanced = {
          vision_enabled: true,
          stt_enabled: true,
          stickers_enabled: true,
          trust_threshold: 85,
          sticker_ttl_days: 10,
          warn_threshold: 3,
          warn_action: "ban",
          warn_minutes: 90,
          night_enabled: true,
          night_start: 22,
          night_end: 6,
          utc_offset: -3,
          captcha_enabled: true,
          sandbox_minutes: 30,
          join_check_enabled: true,
          delete_types: ["photo", "voice", "custom_emoji", "join"],
        };
        for (const [name, value] of Object.entries(advanced)) {
          if (Array.isArray(value)) for (const type of value) await loc(`#delete-${type}`).check();
          else if (value === true) await field(name).check();
          else if (typeof value === "number") await field(name).fill(String(value));
          else await field(name).selectOption(value);
        }
        await button("Сохранить настройки").click();
        await loc(".success-text").waitFor();
        assert.deepEqual(last("/chats/42").fields.settings.advanced, {
          ...advanced,
          moderation_preset: "custom",
          incident_cards_in_group: false,
        });
        await loc("#rules-chat-select").selectOption("45");
        await loc("#delete-photo:not(:checked)").waitFor();
        assert.equal(await field("trust_threshold").inputValue(), "0");
        assert.ok(!(await loc("#delete-photo").isChecked()));
        await loc("#rules-chat-select").selectOption("42");
        await loc("#delete-photo:checked").waitFor();
        assert.ok(await loc("#delete-photo").isChecked());
        page.once("dialog", (d) => d.dismiss());
        await copy.click();
        assert.ok(!last("/chats/42/copy-to-org"));
        fail = true;
        page.once("dialog", (d) => d.accept());
        await copy.click();
        await page.getByText(/Не удалось скопировать правила/).waitFor();
        fail = false;
        page.once("dialog", (d) => d.accept());
        await copy.click();
        await wait("Правила скопированы. Обновлено чатов: 1.");
      }
      await go("llm");
      const vt = loc("#vt-key");
      assert.equal(await vt.getAttribute("type"), "password");
      await vt.fill("invalid");
      await button("Подключить VirusTotal").click();
      assert.equal(last("/integrations").method, "GET");
      fail = true;
      await vt.fill(vtSample);
      await button("Подключить VirusTotal").click();
      await wait("Проверьте формат ключа VirusTotal.");
      assert.ok(!(await vt.inputValue()));
      await noLeak(vtSample);
      fail = false;
      for (const label of ["Подключить VirusTotal", "Заменить ключ VirusTotal"]) {
        await vt.fill(vtSample);
        await Promise.all([
          page.waitForResponse((r) => r.url().endsWith("/integrations")),
          button(label).click(),
        ]);
        await wait("Ключ VirusTotal сохранён.");
        assert.ok(!(await vt.inputValue()));
        await noLeak(vtSample);
      }
      page.once("dialog", (d) => d.dismiss());
      await button("Удалить ключ VirusTotal").click();
      assert.ok(vtConfigured);
      page.once("dialog", (d) => d.accept());
      await button("Удалить ключ VirusTotal").click();
      await wait("Ключ VirusTotal удалён.");
      assert.ok(!vtConfigured);
      await wait("Ключ не подключён");
      const key = loc("#byok-key");
      assert.equal(await key.getAttribute("type"), "password");
      const base = loc("#byok-base-url");
      const base_url = "https://models.example.com/api/v1";
      const text = loc("#byok-text_model");
      const save = button("Сохранить и включить ИИ");
      const pending = page.waitForRequest("**/api/panel/byok/models");
      let release;
      const gate = new Promise((resolve) => {
        release = resolve;
      });
      await page.route(
        "**/api/panel/byok/models",
        async (route) => {
          await gate;
          await route.fulfill({ json: { models: ["stale"] } });
        },
        { times: 1 },
      );
      await base.fill(base_url);
      await key.fill(sample);
      await pending;
      await base.fill("https://127.0.0.1/v1");
      release();
      assert.ok(await text.isDisabled());
      await key.fill(sample);
      assert.ok(await button("Обновить модели").isDisabled());
      await base.fill(base_url);
      assert.equal(await key.inputValue(), "");
      assert.ok(await save.isDisabled());
      fail = true;
      await key.fill(sample);
      await wait("Проверьте формат ключа и идентификаторы моделей.");
      await noLeak();
      fail = false;
      await button("Повторить загрузку моделей").click();
      await loc("#byok-text_model:enabled").waitFor();
      assert.ok(last("/byok/models").hasKey);
      assert.deepEqual(last("/byok/models").fields, { protocol: "openai", base_url });
      await save.click();
      assert.equal(last("/byok").method, "GET");
      await text.selectOption("org/model-v1");
      await loc("#byok-vision_model").selectOption("vision");
      await loc("#byok-stt_model").selectOption("whisper");
      await save.click();
      await wait("Настройки BYOK сохранены.");
      assert.deepEqual(calls.find((c) => c.endpoint === "/byok" && c.method === "PUT").fields, {
        protocol: "openai",
        base_url,
        enabled: true,
        text_model: "org/model-v1",
        vision_model: "vision",
        stt_model: "whisper",
      });
      await wait("ИИ включён · ••••1234");
      assert.ok(!(await key.inputValue()));
      await noLeak();
      await loc("#byok-text_model:enabled").waitFor();
      assert.ok(!last("/byok/models").hasKey);
      assert.equal(await text.inputValue(), "org/model-v1");
      await text.selectOption("changed");
      await loc("#byok-stt_model").selectOption("");
      await save.click();
      await wait("Настройки BYOK сохранены.");
      assert.equal(byok.text_model, "changed");
      assert.equal(byok.stt_model, null);
      assert.ok(!calls.findLast((c) => c.method === "PUT").hasKey);
      await base.fill("https://other.example.com/v1");
      assert.ok(await button("Обновить модели").isDisabled());
      await button("Приостановить ИИ").click();
      await wait("ИИ приостановлен.");
      assert.equal(byok.enabled, false);
      assert.equal(byok.base_url, base_url);
      await loc("#byok-protocol").selectOption("anthropic");
      await base.fill(base_url);
      assert.ok(await key.evaluate((el) => el.required));
      assert.equal(await loc("#byok-stt_model").count(), 0);
      await key.fill(sample);
      await text.selectOption("claude");
      await save.click();
      await wait("ИИ включён · ••••1234");
      assert.equal(byok.protocol, "anthropic");
      assert.equal(byok.stt_model, null);
      page.once("dialog", (d) => d.dismiss());
      await button("Удалить ключ BYOK").click();
      assert.ok(byok.configured);
      page.once("dialog", (d) => d.accept());
      await button("Удалить ключ BYOK").click();
      await wait("Ключ BYOK удалён.");
      assert.ok(!byok.configured);
      byok = { ...empty, configured: true, key_masked: "********1234" };
      await page.reload();
      await page.getByText(/Старая конфигурация/).waitFor();
      page.once("dialog", (d) => d.accept());
      await button("Удалить ключ BYOK").click();
      await wait("Ключ BYOK удалён.");
      assert.ok(!byok.configured);
      await noLeak();
    }
    assert.deepEqual(errors, []);
    console.log(`PASS mocked console: ${owner ? "owner" : `rank ${rank}`}`);
  } finally {
    await page.close();
  }
}

(async () => {
  const browser = await chromium.launch({ headless: true });
  try {
    for (const rank of [1, 2, 3, 4, 5]) await scenario(browser, rank);
    await scenario(browser, 5, true);
  } finally {
    await browser.close();
  }
})().catch((err) => {
  console.error(err);
  process.exitCode = 1;
});
