/* Browser smoke test for onboarding, superadmin access, org switching and Telegram binding.
 *
 * Uses mocked /api responses and the built dist/ bundle (run `npm run build` first).
 * Playwright is not a project dependency; the script resolves a local/global install:
 *   NODE_PATH=/path/to/node_modules node tests/onboarding-smoke.cjs
 */

const assert = require("node:assert/strict");
const fs = require("node:fs");
const http = require("node:http");
const path = require("node:path");

const DIST_DIR = path.resolve(__dirname, "..", "dist");

function loadPlaywright() {
  const candidates = [process.env.PLAYWRIGHT_MODULE, "playwright"];
  if (process.platform === "win32") {
    const npxRoot = "W:\\cache\\npm\\_npx";
    if (fs.existsSync(npxRoot)) {
      for (const entry of fs.readdirSync(npxRoot)) {
        candidates.push(path.join(npxRoot, entry, "node_modules", "playwright"));
      }
    }
  }
  for (const candidate of candidates) {
    if (!candidate) continue;
    try {
      return require(candidate);
    } catch {
      /* try next candidate */
    }
  }
  throw new Error(
    "Playwright not found. Set PLAYWRIGHT_MODULE or NODE_PATH to a Playwright installation.",
  );
}

function startStaticServer(root) {
  const mime = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
    ".json": "application/json",
  };
  return new Promise((resolve, reject) => {
    const server = http.createServer((req, res) => {
      try {
        const parsed = new URL(req.url || "/", "http://127.0.0.1");
        let pathname = decodeURIComponent(parsed.pathname);
        if (pathname === "/") pathname = "/index.html";
        let filePath = path.join(root, pathname);
        if (!filePath.startsWith(root)) {
          res.writeHead(403);
          res.end("forbidden");
          return;
        }
        if (!fs.existsSync(filePath) || !fs.statSync(filePath).isFile()) {
          if (path.extname(pathname)) {
            res.writeHead(404);
            res.end("not found");
            return;
          }
          filePath = path.join(root, "index.html");
        }
        res.writeHead(200, {
          "Content-Type": mime[path.extname(filePath)] || "application/octet-stream",
        });
        fs.createReadStream(filePath).pipe(res);
      } catch (err) {
        res.writeHead(500);
        res.end(String(err));
      }
    });
    server.on("error", reject);
    server.listen(0, "127.0.0.1", () => {
      const address = server.address();
      resolve({ server, url: `http://127.0.0.1:${address.port}` });
    });
  });
}

function orgItem(id, name, status, isActive = false) {
  return {
    id,
    name,
    slug: name.toLowerCase().replace(/[^a-z0-9]+/g, "-") || `org-${id}`,
    status,
    role: "owner",
    is_demo: status === "demo",
    is_active: isActive,
  };
}

function statsFixture() {
  return {
    days: 7,
    messages_total: 0,
    incidents_total: 0,
    all_time_incidents: 0,
    llm_calls: 0,
    llm_cached_calls: 0,
    llm_skipped_calls: 0,
    llm_limit_skips: 0,
    llm_failed_calls: 0,
    llm_prompt_tokens: 0,
    llm_completion_tokens: 0,
    llm_cost_micros: 0,
    tokens_saved: 0,
    categories: {},
    by_day: {},
    top_violators: [],
    top_active: [],
  };
}

function superadminOverviewFixture() {
  return {
    organizations: { total: 1, by_status: { pending: 1, approved: 0 }, demo: 0 },
    users_total: 2,
    chats: { total: 0, by_platform: {} },
    tickets: {
      total: 0,
      by_status: { open: 0, in_progress: 0, resolved: 0, closed: 0 },
      unanswered: 0,
    },
    incidents: { total: 0, last_7d: 0 },
    last_7d: {
      messages: 0,
      incidents: 0,
      llm_calls: 0,
      llm_cost_micros: 0,
      tokens_saved: 0,
      audience_events: {},
    },
    demo: { count: 0, restrictions: { note: "" }, items: [] },
    platform_llm: { configured: false, model: null, enabled: false },
  };
}

function superadminSettingsFixture() {
  return {
    brand_name: "EasyContur",
    approval_required: true,
    llm: {
      provider: "disabled",
      base_url: "",
      model: "",
      api_key_configured: false,
      api_key_masked: "",
      max_tokens: 400,
      timeout_seconds: 15,
      enabled: false,
      daily_limit: 2000,
    },
  };
}

function isOperationalPath(pathname) {
  return !(
    pathname.startsWith("/api/public/") ||
    pathname === "/api/panel/me" ||
    pathname === "/api/panel/organizations" ||
    pathname === "/api/panel/organizations/select" ||
    pathname.startsWith("/api/panel/auth/") ||
    pathname.startsWith("/api/panel/superadmin/")
  );
}

function fulfillJson(route, status, body) {
  return route.fulfill({
    status,
    contentType: "application/json",
    body: JSON.stringify(body),
  });
}

async function createMocks(page, initial) {
  const state = {
    isSuperadmin: false,
    user: {
      id: 1,
      email: "user@example.com",
      name: "Тестовый пользователь",
      email_verified: true,
      telegram_id: 555001,
      telegram_username: null,
      telegram_verified: true,
      is_superadmin: false,
    },
    orgs: [],
    activeOrgId: null,
    role: "owner",
    boundTelegram: false,
    requests: [],
    staleDecision: false,
    createdOrgs: [],
    calls: [],
    operationalCalls: [],
    mockedErrors: [],
    ...initial,
  };
  if (state.isSuperadmin) {
    state.user.is_superadmin = true;
    state.user.telegram_id = state.user.telegram_id ?? 900001;
    state.user.telegram_verified = true;
  }

  await page.route("**/api/**", async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const pathname = url.pathname;
    const method = request.method();
    let body = null;
    try {
      body = request.postDataJSON();
    } catch {
      /* no JSON body */
    }
    state.calls.push({ method, path: pathname, search: url.search, body });
    if (isOperationalPath(pathname)) {
      state.operationalCalls.push(`${method} ${pathname}`);
    }

    const currentOrg = () => state.orgs.find((org) => org.id === state.activeOrgId) ?? null;
    const mePayload = () => {
      const org = currentOrg();
      const telegramId = state.user.telegram_id ?? (state.boundTelegram ? 555001 : null);
      const verified = state.boundTelegram || state.user.telegram_verified;
      return {
        onboarding_complete:
          state.complete ??
          Boolean(verified && telegramId > 0 && (!state.user.email || state.user.email_verified)),
        full_access: state.role === "owner",
        panel_rank: 5,
        user: {
          ...state.user,
          telegram_id: telegramId,
          telegram_username: state.boundTelegram ? "bound_user" : state.user.telegram_username,
          telegram_verified: verified,
          is_superadmin: state.isSuperadmin,
        },
        org: org
          ? {
              id: org.id,
              name: org.name,
              slug: org.slug,
              status: org.status,
              is_demo: org.is_demo,
            }
          : null,
        role: org ? state.role : "viewer",
        brand: "EasyContur",
        chats_count: state.chats?.length ?? 0,
        recent_chats: state.chats?.slice(-5).reverse() ?? [],
        public_url: "http://127.0.0.1",
      };
    };
    const organizationsPayload = () => ({
      active_org_id: state.activeOrgId,
      organizations: state.orgs.map((org) => ({
        ...org,
        is_active: org.id === state.activeOrgId,
      })),
    });
    const fail = (status, detail) => {
      state.mockedErrors.push({ status, path: pathname });
      return fulfillJson(route, status, { detail });
    };

    if (pathname === "/api/public/config" && method === "GET") {
      return fulfillJson(route, 200, {
        brand_name: "EasyContur",
        moderator_bot_username: "EasyConturMod_bot",
        config_bot_username: "EasyContur_app",
        support_bot_username: "EasyConturHelp_bot",
        approval_required: true,
      });
    }
    if (pathname === "/api/panel/me" && method === "GET") {
      return fulfillJson(route, 200, mePayload());
    }
    if (pathname === "/api/panel/organizations" && method === "GET") {
      return fulfillJson(route, 200, organizationsPayload());
    }
    if (pathname === "/api/panel/organizations" && method === "POST") {
      const name = String(body?.name ?? "").trim();
      if (!name || name.length > 100) {
        return fail(400, "Название организации: 1..100 символов");
      }
      const id = Math.max(0, ...state.orgs.map((org) => org.id)) + 1;
      const status = state.isSuperadmin ? "approved" : "pending";
      const created = orgItem(id, name, status);
      state.orgs.push(created);
      state.activeOrgId = id;
      state.createdOrgs.push({ id, name, status });
      return fulfillJson(route, 200, {
        ...organizationsPayload(),
        org: { id, name, slug: created.slug, status, is_demo: false },
      });
    }
    if (pathname === "/api/panel/organizations/select" && method === "POST") {
      const orgId = Number(body?.org_id);
      if (!state.orgs.some((org) => org.id === orgId)) {
        return fail(404, "Организация не найдена");
      }
      state.activeOrgId = orgId;
      if (state.failSelectionResponse) return fail(503, "Не удалось подтвердить организацию");
      return fulfillJson(route, 200, organizationsPayload());
    }
    if (pathname === "/api/panel/auth/sessions" && method === "GET") {
      return fulfillJson(route, 200, { items: [] });
    }
    const auth = pathname.replace(/^\/api\/panel\/auth\//, "");
    if (method === "POST" && auth === "magic" && state.magicUsed) {
      return fail(401, "Ссылка недействительна или истекла");
    }
    if (method === "POST" && ["register", "login", "magic"].includes(auth)) {
      return fulfillJson(route, 200, { token: "mock-session" });
    }
    if (method === "POST" && ["email/verify/request", "password/reset/request"].includes(auth)) {
      if (state.mailFailure) return fail(state.mailFailure, "mail unavailable");
      return fulfillJson(route, 200, auth.startsWith("email") ? { sent: true } : { ok: true });
    }
    if (method === "POST" && ["email/verify", "password/reset"].includes(auth)) {
      if (body.code !== "012345") return fail(401, "expired");
      if (auth === "password/reset") return fulfillJson(route, 200, { ok: true });
      state.user.email_verified = true;
      return fulfillJson(route, 200, { ok: true, verified: true, email: state.user.email });
    }
    if (method === "POST" && auth === "telegram/deeplink/start") {
      state.purpose = body.purpose;
      return fulfillJson(route, 200, {
        token: "mock-poll",
        deep_link: "https://t.me/Example_bot?start=mock",
        expires_in: 300,
      });
    }
    if (method === "POST" && auth === "telegram/deeplink/status") {
      if (body.token !== "mock-poll") return fail(404, "invalid");
      if (state.pollStatus) return fulfillJson(route, 200, { status: state.pollStatus });
      if (state.purpose === "login")
        return fulfillJson(route, 200, { status: "confirmed", token: "mock-session" });
      state.boundTelegram = true;
      return fulfillJson(route, 200, { status: "confirmed", linked: true });
    }
    if (pathname === "/api/panel/auth/telegram/code" && method === "POST") {
      if (body.code !== "123456") return fail(state.codeFailure ?? 401, "invalid");
      if (state.guest && !request.headers().authorization)
        return fulfillJson(route, 200, { token: "mock-session" });
      state.boundTelegram = true;
      return fulfillJson(route, 200, { linked: true, user: mePayload().user });
    }
    if (pathname === "/api/panel/chats" && method === "GET") {
      return fulfillJson(route, 200, { items: state.chats ?? [] });
    }
    if (pathname === "/api/panel/telegram/link-code" && method === "POST") {
      return fulfillJson(route, 200, {
        code: "TEST42",
        expires_in: 600,
        moderator_bot_username: "@Example_bot",
        command_hint: "/link CODE",
        deep_link: null,
      });
    }
    if (pathname === "/api/panel/telegram/link-status" && method === "POST") {
      return fulfillJson(route, 200, {
        used: body.code === "TEST42",
        expired: false,
        chats_count: 2,
        ...state.linkStatus,
      });
    }
    if (pathname === "/api/panel/integrations" && ["GET", "PUT"].includes(method)) {
      if (body?.vk_group_id) state.vkId = body.vk_group_id;
      if (body?.max_bot_token) state.maxConfigured = true;
      if (body?.clear_max_token) state.maxConfigured = false;
      if (body?.clear_vk_callback_secret) state.secretCleared = true;
      if (body?.clear_vk_confirmation_code) state.codeCleared = true;
      return fulfillJson(route, 200, {
        ok: true,
        vk: {
          group_id: state.vkId,
          connected_chat_id: state.vkId ? 41 : null,
          linked_peer_ids: state.vkId ? ["2000000041", "2000000042"] : [],
          token_configured: true,
          callback_secret_configured: !state.secretCleared,
          confirmation_code_configured: !state.codeCleared,
        },
        max: {
          token_configured: !!state.maxConfigured,
          webhook_url: "https://panel.example/api/v1/max/webhook?org_id=17",
          webhook_secret_configured: true,
          api_base_url: "https://api.example",
          profile: "readonly",
        },
      });
    }
    if (/^\/api\/panel\/chats\/\d+\/analyst$/.test(pathname) && method === "GET") {
      return fulfillJson(route, 200, {
        mood: "unknown",
        topics: [],
        risk: "unknown",
        sample_size: 0,
        flagged: 0,
        byok_available: false,
      });
    }
    if (pathname === "/api/panel/chats/42/unlink" && method === "POST") {
      if (state.denyUnlink) return fail(403, "Только владелец может отвязать чат");
      state.chats = state.chats.filter((chat) => chat.id !== 42);
      return fulfillJson(route, 200, { ok: true });
    }
    if (pathname === "/api/panel/chats/42" && method === "PATCH") {
      Object.assign(state.chats[1], body, { policy_version: 2 });
      return fulfillJson(route, 200, state.chats[1]);
    }
    if (/^\/api\/panel\/chats\/\d+\/staff$/.test(pathname) && method === "GET") {
      return fulfillJson(route, 200, { items: [] });
    }
    if (pathname === "/api/panel/analytics/dashboard" && method === "GET") {
      return fulfillJson(route, 200, {
        series: [],
        categories: {},
        actions: {},
        chats: [],
        cascade: { l0: 0, l1: 0, cache: 0, l2: 0, tokens_saved: 0, usd_saved: 0 },
        appeals: { open: 0, overdue: 0, resolved: 0, rejected: 0, within_sla: 0 },
      });
    }
    if (pathname === "/api/panel/stats" && method === "GET") {
      return fulfillJson(route, 200, statsFixture());
    }
    if (pathname === "/api/panel/incidents" && method === "GET") {
      return fulfillJson(route, 200, { items: [], total: 0 });
    }
    if (pathname === "/api/panel/superadmin/outbox" && method === "GET") {
      return fulfillJson(route, 200, {
        summary: {
          now: new Date().toISOString(),
          org_id: null,
          pending: 0,
          in_progress: 0,
          completed: 0,
          dead: 0,
          queue_depth: 0,
          oldest_age_seconds: null,
          oldest_created_at: null,
          platforms: {},
        },
        dead: [],
        dead_total: 0,
      });
    }
    if (pathname === "/api/panel/superadmin/overview" && method === "GET") {
      return fulfillJson(route, 200, superadminOverviewFixture());
    }
    if (pathname === "/api/panel/superadmin/tickets" && method === "GET") {
      return fulfillJson(route, 200, { items: [] });
    }
    if (pathname === "/api/panel/superadmin/requests" && method === "GET") {
      return fulfillJson(route, 200, { items: state.requests });
    }
    if (pathname === "/api/panel/superadmin/organizations" && method === "GET") {
      return fulfillJson(route, 200, { items: [] });
    }
    if (pathname === "/api/panel/superadmin/settings" && method === "GET") {
      return fulfillJson(route, 200, superadminSettingsFixture());
    }
    if (pathname === "/api/panel/superadmin/settings" && method === "PUT") {
      return fulfillJson(route, 200, { ok: true });
    }
    if (pathname === "/api/panel/superadmin/blacklist" && method === "GET") {
      return fulfillJson(route, 200, { items: [] });
    }
    const decisionMatch = pathname.match(
      /^\/api\/panel\/superadmin\/organizations\/(\d+)\/decision$/,
    );
    if (decisionMatch && method === "POST") {
      const orgId = Number(decisionMatch[1]);
      if (state.staleDecision) {
        state.requests = state.requests.filter((item) => item.id !== orgId);
        return fail(409, "Заявка уже рассмотрена");
      }
      state.requests = state.requests.filter((item) => item.id !== orgId);
      const status = body?.decision === "approve" ? "approved" : "rejected";
      return fulfillJson(route, 200, {
        ok: true,
        id: orgId,
        org_id: orgId,
        status,
        decision: body?.decision,
        message: status === "approved" ? "Организация одобрена" : "Организация отклонена",
      });
    }

    if (method === "GET" && pathname === "/api/panel/outbox/summary") {
      return fulfillJson(route, 200, { queue_depth: 0, dead: 0, platforms: {} });
    }
    if (method === "GET" && pathname === "/api/panel/outbox/dead") {
      return fulfillJson(route, 200, { items: [] });
    }
    return fail(404, `Unmocked API ${method} ${pathname}`);
  });

  return state;
}

async function openPage(browser, baseUrl, stateSetup) {
  const context = await browser.newContext();
  const page = await context.newPage();
  const pageErrors = [];
  page.on("pageerror", (err) => pageErrors.push(err.message));
  await context.route("**/*", (route) =>
    new URL(route.request().url()).origin === baseUrl ? route.continue() : route.abort(),
  );
  if (!stateSetup.guest)
    await context.addCookies([{ name: "ec_csrf", value: "smoke-csrf", url: baseUrl }]);
  const state = await createMocks(page, stateSetup);
  return { context, page, state, pageErrors };
}

async function flowPendingUserTelegramBinding(browser, baseUrl) {
  const { context, page, state, pageErrors } = await openPage(browser, baseUrl, {
    orgs: [orgItem(10, "Ожидающая организация", "pending", true)],
    activeOrgId: 10,
    user: {
      id: 1,
      email: "pending@example.com",
      email_verified: true,
      name: "Pending User",
      telegram_id: null,
      telegram_username: null,
      telegram_verified: false,
      is_superadmin: false,
    },
  });
  try {
    await page.goto(`${baseUrl}/app/overview`);
    await page.locator("#bind-code").fill("123456");
    assertGated(state);
    await page.locator("#bind-submit").click();
    await page.getByRole("heading", { name: "Заявка на одобрении" }).waitFor();
    await page.getByText("Ожидающая организация").first().waitFor();
    assert.equal(state.operationalCalls.length, 0, "pending onboarding must not call work APIs");

    await page.getByRole("link", { name: "Настройки и Telegram" }).first().click();
    await page.waitForURL("**/app/settings");
    await page.getByRole("heading", { name: "Настройки", exact: true }).waitFor();
    await page.getByRole("heading", { name: "Telegram-верификация" }).waitFor();
    assert.equal(
      state.calls.some((call) => call.path === "/api/panel/api-keys"),
      false,
      "settings for pending org must not call api-keys",
    );

    await page
      .locator(".banner-success")
      .filter({ hasText: /Telegram подтверждён/ })
      .waitFor();
    assert.equal(await page.locator("#settings-code").count(), 0);
    assert.equal(state.boundTelegram, true, "Telegram code binding should complete");
    assert.equal(state.operationalCalls.length, 0, "Telegram binding must not call work APIs");
    assert.deepEqual(state.mockedErrors, [], "no failed API calls expected in pending flow");
    assert.deepEqual(pageErrors, [], "no page errors expected");
    console.log("PASS flow 1: pending onboarding + Telegram binding without work calls");
  } finally {
    await context.close();
  }
}

async function flowSwitchBackToApprovedOrg(browser, baseUrl) {
  const { context, page, state, pageErrors } = await openPage(browser, baseUrl, {
    orgs: [
      orgItem(20, "Новая заявка", "pending", true),
      orgItem(21, "Одобренная организация", "approved", false),
    ],
    activeOrgId: 20,
  });
  try {
    await page.goto(`${baseUrl}/app/overview`);
    await page.getByRole("heading", { name: "Заявка на одобрении" }).waitFor();
    assert.equal(state.operationalCalls.length, 0, "pending onboarding must not call work APIs");

    const switchButton = page.getByRole("button", {
      name: "Перейти в «Одобренная организация #21»",
    });
    await switchButton.waitFor();
    await switchButton.click();
    await page.waitForURL("**/app/overview");
    await page.getByRole("heading", { name: "Обзор", exact: true }).waitFor();
    assert.equal(await page.locator("#console-org-select").inputValue(), "21");
    assert.equal(state.activeOrgId, 21);
    assert.deepEqual(pageErrors, [], "no page errors expected");
    console.log("PASS flow 2: switch from pending onboarding back to approved org");
  } finally {
    await context.close();
  }
}

async function flowSuperadminWithoutApprovedOrgs(browser, baseUrl) {
  const { context, page, state, pageErrors } = await openPage(browser, baseUrl, {
    isSuperadmin: true,
    orgs: [],
    activeOrgId: null,
    staleDecision: true,
    requests: [
      {
        id: 101,
        name: "Заявка на проверке",
        slug: "zayavka-na-proverke",
        owner_user_id: 2,
        created_at: new Date().toISOString(),
      },
    ],
  });
  try {
    await page.goto(`${baseUrl}/app/overview`);
    await page.getByRole("heading", { name: "Создайте организацию" }).waitFor();
    const superadminLink = page.getByRole("link", { name: "Перейти в раздел суперадмина" });
    await superadminLink.waitFor();
    assert.equal(state.operationalCalls.length, 0, "onboarding must not call work APIs");

    await superadminLink.click();
    await page.waitForURL("**/app/superadmin");
    await page.getByRole("heading", { name: "Суперадмин", exact: true }).waitFor();
    assert.equal(state.operationalCalls.length, 0, "superadmin section must not call work APIs");

    await page.getByRole("button", { name: "Новая организация" }).click();
    await page.locator("#console-new-org-name").waitFor();

    await page.getByRole("tab", { name: /Заявки/ }).click();
    await page.getByText("Заявка на проверке").waitFor();
    await page.getByRole("button", { name: "Одобрить", exact: true }).click();
    await page.getByText(/Заявка уже рассмотрена/).waitFor();
    await page.getByText("Новых заявок нет").waitFor();
    assert.equal(state.mockedErrors.length, 1, "only the intentional stale 409 expected");
    assert.equal(state.mockedErrors[0].status, 409);

    await page.locator("#console-new-org-name").fill("Супер организация");
    await page.locator("#console-new-org-form button[type=submit]").click();
    await page.waitForFunction(() => document.querySelector("#console-org-select")?.value === "1");
    assert.equal(state.createdOrgs.at(-1)?.status, "approved");
    await page.getByRole("link", { name: "Обзор", exact: true }).waitFor();
    assert.equal(state.operationalCalls.length, 0, "still no work API calls after creating org");
    assert.deepEqual(pageErrors, [], "no page errors expected");
    console.log("PASS flow 3: superadmin access with zero approved orgs, stale decision, new org");
  } finally {
    await context.close();
  }
}

async function flowApprovedUserCreatesNewOrg(browser, baseUrl) {
  const { context, page, state, pageErrors } = await openPage(browser, baseUrl, {
    orgs: [orgItem(30, "Одобренная организация", "approved", true)],
    activeOrgId: 30,
  });
  try {
    await page.goto(`${baseUrl}/app/overview`);
    await page.getByRole("heading", { name: "Обзор", exact: true }).waitFor();
    assert.equal(await page.locator("#console-org-select").inputValue(), "30");

    await page.getByRole("button", { name: "Новая организация" }).click();
    await page.locator("#console-new-org-name").fill("Новое сообщество");
    await page.locator("#console-new-org-form button[type=submit]").click();

    await page.getByRole("heading", { name: "Заявка на одобрении" }).waitFor();
    await page.getByText("Новое сообщество").first().waitFor();
    await page.getByRole("button", { name: "Перейти в «Одобренная организация #30»" }).waitFor();
    assert.equal(state.createdOrgs.length, 1);
    assert.deepEqual(state.createdOrgs[0], {
      id: 31,
      name: "Новое сообщество",
      status: "pending",
    });
    assert.deepEqual(pageErrors, [], "no page errors expected");
    console.log("PASS flow 4: approved user creates new org from console");
  } finally {
    await context.close();
  }
}

async function flowChatSettings(browser, baseUrl) {
  const { context, page, state, pageErrors } = await openPage(browser, baseUrl, {
    orgs: [orgItem(40, "Основная", "approved", true)],
    activeOrgId: 40,
    boundTelegram: true,
    chats: [41, 42].map((id) => ({
      id,
      title: `Группа ${id}`,
      external_id: `-${id}`,
      platform: id === 41 ? "vk" : "telegram",
      status: "active",
      mode: "review",
      shadow_mode: false,
      policy_version: 1,
      settings: {
        review_threshold: 40,
        block_threshold: 70,
        punishment_matrix: [
          { strike: 1, action: "warn" },
          { strike: 2, action: "mute", minutes: 30 },
          { strike: 3, action: "ban" },
        ],
      },
    })),
  });
  page.setDefaultTimeout(5000);
  const button = (name) => page.getByRole("button", { name, exact: true });
  const tab = (name) => page.getByRole("tab", { name });
  try {
    await page.goto(`${baseUrl}/app/chats`);
    await tab(/Telegram/).click();
    state.orgs.push(orgItem(45, "Из Telegram", "approved"));
    await page.evaluate(() => window.dispatchEvent(new Event("focus")));
    await page.locator('#console-org-select option[value="45"]').waitFor({ state: "attached" });
    assert.equal(
      await page.locator("#console-org-select option:checked").textContent(),
      "Основная #40",
    );
    const identity = await page.locator(".console-tg").textContent();
    assert.match(identity, /ID •••001/);
    assert.doesNotMatch(identity, /555001|bound_user/);
    await page.setViewportSize({ width: 375, height: 812 });
    await tab(/VK/).click();
    assert.equal(await page.locator("#tg-link-title").count(), 0);
    await page.locator("#vk-group-id").fill("41");
    await button("Сохранить VK").click();
    await page.getByText(/VK-сообщество подключено/).waitFor();
    await page.getByText("/id", { exact: true }).waitFor();
    assert.deepEqual(await page.locator("#vk-linked-peers li").allTextContents(), [
      "2000000041",
      "2000000042",
    ]);
    await page.locator("#vk-clear-callback-secret").check();
    await page.locator("#vk-clear-confirmation-code").check();
    await button("Сохранить VK").click();
    await page.getByText("callback secret: не задан", { exact: true }).waitFor();
    await page.getByText("код подтверждения: не задан", { exact: true }).waitFor();
    const vkUpdate = state.calls.filter((c) => c.method === "PUT").at(-1).body;
    assert.equal(vkUpdate.clear_vk_callback_secret, true);
    assert.equal(vkUpdate.clear_vk_confirmation_code, true);
    assert.equal(vkUpdate.clear_vk_token, false);
    assert.equal(vkUpdate.vk_callback_secret, undefined);
    assert.equal(vkUpdate.vk_confirmation_code, undefined);
    await tab(/Max/).click();
    assert.equal(await page.locator("#vk-group-id").count(), 0);
    assert.equal(
      await page.locator("#max-webhook-url").textContent(),
      "https://panel.example/api/v1/max/webhook?org_id=17",
    );
    await page.getByText("Секрет вебхука: задан").waitFor();
    await page.getByText(/Bot API: https:\/\/api.example · Профиль: readonly/).waitFor();
    await page.locator("#max-token").fill("mock-value");
    await button("Сохранить Max").click();
    await page.getByText("Настройки Max сохранены").waitFor();
    assert.deepEqual(state.calls.filter((c) => c.method === "PUT").at(-1).body, {
      max_bot_token: "mock-value",
    });
    assert.equal(await page.locator("#max-token").inputValue(), "");
    await page.locator("#max-clear-token").check();
    assert(await page.locator("#max-token").isDisabled());
    await button("Сохранить Max").click();
    await page.getByText("Токен: не задан", { exact: true }).waitFor();
    assert.deepEqual(state.calls.filter((c) => c.method === "PUT").at(-1).body, {
      clear_max_token: true,
    });
    await tab(/Telegram/).click();
    await button("Далее: получить код").click();
    await button("Сгенерировать код").click();
    await page.getByText("/link@Example_bot TEST42", { exact: true }).waitFor();
    assert(await page.locator("#connect-panel").evaluate((el) => el.scrollWidth <= el.clientWidth));
    state.linkStatus = { used: false };
    await button("Далее: проверить статус").click();
    const status = page.locator('#connect-panel [role="status"]');
    await button("Проверить статус").click();
    await status.filter({ hasText: /Код ещё не использован/ }).waitFor();
    assert.doesNotMatch(await status.textContent(), /409|другой организации/);
    state.linkStatus.conflict = true;
    await button("Проверить статус").click();
    await status.filter({ hasText: /другой организации.*409.*личные сообщения/ }).waitFor();
    state.linkStatus = { used: false, expired: true, conflict: false };
    await button("Проверить статус").click();
    await status.filter({ hasText: /истёк/ }).waitFor();
    assert.equal(await button("Назад к коду").count(), 0);
    await button("Сгенерировать новый код").click();
    state.linkStatus = { used: true, conflict: false };
    await button("Далее: проверить статус").click();
    await button("Проверить статус").click();
    await status.filter({ hasText: /Чат подключён/ }).waitFor();
    await button("Готово").click();
    await page.setViewportSize({ width: 1280, height: 900 });
    const selectChat = () => page.getByRole("button", { name: /Группа 42/ }).click();
    await selectChat();
    await page.locator(".chat-grid").getByRole("link", { name: "Правила и санкции" }).click();
    assert.equal(await page.locator("#rules-chat-select").inputValue(), "42");
    await page.getByLabel(/Порог проверки/).fill("80");
    await button("Сохранить настройки").click();
    await page.getByText(/Пороги: 0/).waitFor();
    assert.equal(
      state.calls.some((c) => c.method === "PATCH"),
      false,
    );
    await page.getByLabel(/Порог проверки/).fill("35");
    await page.locator("#rules-mode").selectOption("auto");
    await page.locator("#rules-stop-words").fill("спам, реклама\nставки");
    const synced = page.waitForResponse((response) =>
      response.url().endsWith("/api/panel/organizations"),
    );
    await page.evaluate(() => window.dispatchEvent(new Event("focus")));
    await synced;
    await page.getByLabel(/Теневой режим чата/).check();
    await page.getByRole("combobox", { name: "Санкция" }).first().selectOption("delete");
    await page.getByLabel("Минуты мута").fill("45");
    await button("Сохранить настройки").click();
    await page.getByText(/Настройки сохранены/).waitFor();
    const chat = state.chats[1];
    assert.equal(chat.shadow_mode, true);
    assert.equal(chat.mode, "auto");
    assert.equal(chat.settings.review_threshold, 35);
    assert.deepEqual(chat.settings.stop_words, ["спам", "реклама", "ставки"]);
    assert.deepEqual(chat.settings.punishment_matrix, [
      { strike: 1, action: "delete" },
      { strike: 2, action: "mute", minutes: 45 },
      { strike: 3, action: "ban" },
    ]);
    await page.reload();
    await page.waitForFunction(() => document.querySelector("#rules-mode")?.value === "auto");
    assert.equal(await page.locator("#rules-chat-select").inputValue(), "42");
    assert.equal(await page.locator("#rules-stop-words").inputValue(), "спам, реклама, ставки");
    assert.equal(await page.getByLabel("Минуты мута").inputValue(), "45");
    assert(await page.getByLabel(/Теневой режим чата/).isChecked());
    await page.goto(`${baseUrl}/app/chats`);
    await page.locator(".chat-grid").waitFor();
    assert.equal(await button("Отвязать чат").count(), 0);
    await selectChat();
    state.denyUnlink = true;
    await button("Отвязать чат").click();
    await page
      .getByRole("dialog")
      .getByText(/Настройки чата.*история/)
      .waitFor();
    await button("Отмена").click();
    assert.equal(
      state.calls.some((c) => c.path.endsWith("/unlink")),
      false,
    );
    await button("Отвязать чат").click();
    await button("Подтвердить отвязку").click();
    await page.getByText("Только владелец может отвязать чат").waitFor();
    state.denyUnlink = false;
    await button("Подтвердить отвязку").click();
    await page.getByText(/Чат отвязан/).waitFor();
    assert.equal(state.chats.length, 1);
    state.failSelectionResponse = true;
    state.chats = [];
    await page.locator("#console-org-select").selectOption("45");
    await button("Повторить").click();
    await page.getByText("Организация: Из Telegram #45", { exact: true }).waitFor();
    assert.equal(await page.locator("#console-org-select").inputValue(), "45");
    assert.equal(await page.locator(".chat-grid").count(), 0);
    assert.deepEqual(pageErrors, []);
    console.log(
      "PASS flow 5: organization sync, Telegram/VK/Max, selected chat rules, sanctions and unlink",
    );
  } finally {
    await context.close();
  }
}

function assertGated(state) {
  assert.deepEqual(state.operationalCalls, []);
  assert.equal(
    state.calls.some(
      ({ path }) =>
        path.startsWith("/api/panel/") &&
        path !== "/api/panel/me" &&
        !path.startsWith("/api/panel/auth/"),
    ),
    false,
  );
  assert.equal(
    state.calls.some(({ path }) => path.endsWith("/auth/sessions")),
    false,
  );
}

async function flowEmailRegistration(browser, baseUrl) {
  const { context, page, state, pageErrors } = await openPage(browser, baseUrl, {
    guest: true,
    user: { id: 5, email: "new@example.com", email_verified: false, telegram_verified: false },
    orgs: [orgItem(50, "Тест", "approved", true)],
    activeOrgId: 50,
    mailFailure: 503,
  });
  page.setDefaultTimeout(5000);
  try {
    await page.goto(`${baseUrl}/login`);
    await page.getByRole("button", { name: "Регистрация" }).click();
    await page.locator("#login-email").fill(state.user.email);
    await page.locator("#login-password").fill("example-passphrase");
    await page.getByRole("button", { name: "Создать организацию" }).click();
    await page.locator("#verify-request").click();
    await page.getByRole("alert").filter({ hasText: /SMTP/ }).waitFor();
    assert.equal(await page.locator("#bind-code").count(), 0);
    state.mailFailure = 429;
    await page.locator("#verify-request").click();
    await page.getByText(/Слишком много попыток/).waitFor();
    state.mailFailure = null;
    await page.locator("#verify-request").click();
    await page.getByText(/Код отправлен на почту/).waitFor();
    assert(await page.locator("#verify-request").isDisabled());
    await page.locator("#verify-code").fill("abc123");
    assert(await page.locator("#verify-submit").isDisabled());
    await page.locator("#verify-code").fill("111111");
    await page.locator("#verify-submit").click();
    await page.getByText(/Код неверный или истёк/).waitFor();
    await page.locator("#verify-code").fill("012345");
    await page.locator("#verify-submit").click();
    await page.getByText("Почта подтверждена.").waitFor();
    for (const [status, text] of [
      [401, /Код недействителен/],
      [409, /уже привязан/],
      [429, /Слишком много попыток/],
    ]) {
      state.codeFailure = status;
      await page.locator("#bind-code").fill("000000");
      await page.locator("#bind-submit").click();
      await page.getByRole("alert").filter({ hasText: text }).waitFor();
    }
    assertGated(state);
    await page.locator("#bind-code").fill("123456");
    await page.locator("#bind-submit").click();
    await page.getByRole("heading", { name: "Обзор", exact: true }).waitFor();
    assert(state.boundTelegram && state.user.email_verified);
    assert.deepEqual(
      state.mockedErrors.map((e) => e.status),
      [503, 429, 401, 401, 409, 429],
    );
    assert.deepEqual(pageErrors, []);
    console.log(
      "PASS email registration, SMTP unavailable, rate limiting, OTP, mandatory Telegram",
    );
  } finally {
    await context.close();
  }
}

async function flowRecovery(browser, baseUrl) {
  const { context, page, state, pageErrors } = await openPage(browser, baseUrl, {
    guest: true,
    mailFailure: 503,
  });
  page.setDefaultTimeout(5000);
  try {
    await page.goto(`${baseUrl}/login`);
    await page.getByText("Забыли пароль?").click();
    await page.locator("#reset-email").fill(state.user.email);
    await page.locator("#reset-request").click();
    await page.getByRole("alert").filter({ hasText: /SMTP/ }).waitFor();
    assert.equal(await page.locator("#reset-password").count(), 0);
    state.mailFailure = null;
    await page.locator("#reset-request").click();
    await page.getByText(/Если адрес зарегистрирован/).waitFor();
    assert(await page.locator("#reset-request").isDisabled());
    assert.equal(await page.locator("#reset-email").isEditable(), false);
    await page.locator("#reset-code").fill("111111");
    await page.locator("#reset-password").fill("short");
    await page.locator("#reset-submit").click();
    assert.equal(state.calls.filter((c) => c.path.endsWith("/password/reset")).length, 0);
    await page.locator("#reset-password").fill("new-passphrase");
    await page.locator("#reset-submit").click();
    await page.getByText(/Код неверный или истёк/).waitFor();
    await page.locator("#reset-code").fill("012345");
    await page.locator("#reset-submit").click();
    await page.getByText(/Пароль изменён/).waitFor();
    assert.equal(await page.locator("#login-password").inputValue(), "");
    assert.equal(await page.locator("#login-email").inputValue(), state.user.email);
    assert.deepEqual(state.calls.at(-1).body, {
      email: state.user.email,
      code: "012345",
      new_password: "new-passphrase",
    });
    assert(!state.calls.some((c) => c.path.endsWith("/me")));
    assert.deepEqual(pageErrors, []);
    console.log("PASS recovery, generic delivery notice, SMTP failure, expiry, no auto-login");
  } finally {
    await context.close();
  }
}

async function flowTelegram(browser, baseUrl, mode) {
  const { context, page, state, pageErrors } = await openPage(browser, baseUrl, {
    guest: true,
    user: { id: 7, email: null, telegram_id: 777, telegram_verified: mode === "login" },
    orgs: [orgItem(51, "Тест", "approved", true)],
    activeOrgId: 51,
  });
  page.setDefaultTimeout(5000);
  try {
    await page.goto(`${baseUrl}/login`);
    await page.getByRole("tab", { name: /Через Telegram/ }).click();
    if (mode === "login") {
      await page.getByRole("button", { name: "Войти через Telegram" }).click();
    } else {
      await page.locator("#login-code").fill("123456");
      await page.getByRole("button", { name: "Войти по коду" }).click();
      const link = page.getByRole("button", { name: "Привязать Telegram" });
      state.pollStatus = "expired";
      await link.click();
      await page.getByText(/Время ожидания истекло/).waitFor();
      state.pollStatus = "pending";
      await link.click();
      await page.getByText(/Ждём подтверждение/).waitFor();
      await page.getByRole("button", { name: "Отменить" }).click();
      assertGated(state);
      state.pollStatus = null;
      await link.click();
    }
    await page.getByRole("heading", { name: "Обзор", exact: true }).waitFor();
    assert.equal(state.purpose, mode);
    assert.equal(state.boundTelegram, mode === "link");
    assert.deepEqual(pageErrors, []);
    console.log(`PASS Telegram ${mode} deep link and server profile check`);
  } finally {
    await context.close();
  }
}

async function flowMagicProfile(browser, baseUrl) {
  const { context, page, state, pageErrors } = await openPage(browser, baseUrl, {
    orgs: [orgItem(52, "Владелец", "approved", true)],
    activeOrgId: 52,
    chats: [],
  });
  page.setDefaultTimeout(5000);
  try {
    const url = `${baseUrl}/login?token=mock-once`;
    await page.goto(url);
    await page.waitForURL("**/app/settings");
    await page.getByRole("heading", { name: "Аккаунт", exact: true }).waitFor();
    await page.locator(".profile-card dd").getByText(state.user.email).waitFor();
    assert.equal(state.calls.filter((c) => c.path === "/api/panel/auth/magic").length, 1);
    const group = page.locator(".profile-card").getByText("Группа владельца · telegram");
    const chat = { id: 64, platform: "telegram", title: "Группа владельца" };
    state.chats = [chat];
    await page.evaluate(() => window.dispatchEvent(new Event("focus")));
    await group.waitFor();
    state.chats = [];
    await page.getByRole("link", { name: "Открыть все чаты" }).click();
    await page.getByRole("heading", { name: "Чаты и правила" }).waitFor();
    const refreshed = page.waitForResponse((response) => response.url().endsWith("/api/panel/me"));
    await page.getByRole("link", { name: "Настройки аккаунта" }).click();
    await refreshed;
    await page.getByRole("heading", { name: "Аккаунт", exact: true }).waitFor();
    await group.waitFor({ state: "detached" });
    state.magicUsed = true;
    state.calls.length = 0;
    await page.goto(url);
    await page.getByText("Ссылка недействительна или истекла").waitFor();
    assert.equal(
      state.calls.some((c) => c.path === "/api/panel/me"),
      false,
    );
    assert.deepEqual(pageErrors, []);
    console.log(
      "PASS Telegram magic link opens profile and rejects reuse without session fallback",
    );
  } finally {
    await context.close();
  }
}

async function flowDirectRoutes(browser, baseUrl) {
  const { context, page, state, pageErrors } = await openPage(browser, baseUrl, {
    isSuperadmin: true,
    complete: false,
  });
  page.setDefaultTimeout(5000);
  try {
    for (const route of ["settings", "superadmin", "chats"]) {
      await page.goto(`${baseUrl}/app/${route}`);
      await page.getByText(/Профиль ещё не подтверждён/).waitFor();
      assertGated(state);
    }
    state.complete = true;
    state.user.telegram_verified = false;
    await page.reload();
    await page.locator("#bind-code").waitFor();
    assertGated(state);
    assert.deepEqual(pageErrors, []);
    console.log("PASS direct routes gated even for superadmin and inconsistent verification");
  } finally {
    await context.close();
  }
}

async function main() {
  if (!fs.existsSync(path.join(DIST_DIR, "index.html"))) {
    throw new Error("web/dist not found; run `npm run build` before smoke test");
  }
  if (!process.env.PLAYWRIGHT_BROWSERS_PATH && fs.existsSync("W:\\cache\\playwright")) {
    process.env.PLAYWRIGHT_BROWSERS_PATH = "W:\\cache\\playwright";
  }
  const { chromium } = loadPlaywright();
  const { server, url } = await startStaticServer(DIST_DIR);
  const browser = await chromium.launch({ headless: true });
  try {
    await flowEmailRegistration(browser, url);
    await flowRecovery(browser, url);
    await flowTelegram(browser, url, "login");
    await flowTelegram(browser, url, "link");
    await flowMagicProfile(browser, url);
    await flowDirectRoutes(browser, url);
    await flowPendingUserTelegramBinding(browser, url);
    await flowSwitchBackToApprovedOrg(browser, url);
    await flowSuperadminWithoutApprovedOrgs(browser, url);
    await flowApprovedUserCreatesNewOrg(browser, url);
    await flowChatSettings(browser, url);
    console.log("PASS onboarding browser smoke (11 flows)");
  } finally {
    await browser.close();
    await new Promise((resolve) => server.close(resolve));
  }
}

main().catch((err) => {
  console.error("FAIL onboarding browser smoke:", err);
  process.exit(1);
});
