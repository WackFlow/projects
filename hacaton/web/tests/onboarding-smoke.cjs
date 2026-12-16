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
        res.writeHead(200, { "Content-Type": mime[path.extname(filePath)] || "application/octet-stream" });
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
    tickets: { total: 0, by_status: { open: 0, in_progress: 0, resolved: 0, closed: 0 }, unanswered: 0 },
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
      telegram_id: null,
      telegram_username: null,
      telegram_verified: false,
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
      const verified = Boolean(telegramId);
      return {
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
        chats_count: 0,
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
      return fulfillJson(route, 200, organizationsPayload());
    }
    if (pathname === "/api/panel/auth/sessions" && method === "GET") {
      return fulfillJson(route, 200, { items: [] });
    }
    if (pathname === "/api/panel/auth/telegram/code" && method === "POST") {
      state.boundTelegram = true;
      return fulfillJson(route, 200, { linked: true, user: mePayload().user });
    }
    if (pathname === "/api/panel/chats" && method === "GET") {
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
    const decisionMatch = pathname.match(/^\/api\/panel\/superadmin\/organizations\/(\d+)\/decision$/);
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

    return fail(404, `Unmocked API ${method} ${pathname}`);
  });

  return state;
}

async function openPage(browser, baseUrl, stateSetup) {
  const context = await browser.newContext();
  const page = await context.newPage();
  const pageErrors = [];
  page.on("pageerror", (err) => pageErrors.push(err.message));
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
      name: "Pending User",
      telegram_id: null,
      telegram_username: null,
      telegram_verified: false,
      is_superadmin: false,
    },
  });
  try {
    await page.goto(`${baseUrl}/app/overview`);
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

    await page.locator("#settings-code").fill("123456");
    await page.getByRole("button", { name: "Привязать", exact: true }).click();
    await page.getByText("Telegram подтверждён и привязан к аккаунту.").waitFor();
    await page.locator(".banner-success").waitFor();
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

    const switchButton = page.getByRole("button", { name: "Перейти в «Одобренная организация»" });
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
    await page.waitForFunction(
      () => document.querySelector("#console-org-select")?.value === "1",
    );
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
    await page.getByRole("button", { name: "Перейти в «Одобренная организация»" }).waitFor();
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
    await flowPendingUserTelegramBinding(browser, url);
    await flowSwitchBackToApprovedOrg(browser, url);
    await flowSuperadminWithoutApprovedOrgs(browser, url);
    await flowApprovedUserCreatesNewOrg(browser, url);
    console.log("PASS onboarding browser smoke (4 flows)");
  } finally {
    await browser.close();
    await new Promise((resolve) => server.close(resolve));
  }
}

main().catch((err) => {
  console.error("FAIL onboarding browser smoke:", err);
  process.exit(1);
});
