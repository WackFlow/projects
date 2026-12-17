/* Phase 7 E2E: Playwright onboarding + console against REAL local API/PostgreSQL/Redis.
 *
 * Запускает:
 *   - временный Redis (redis-server из REDIS_SERVER_BIN / PATH / W:\cache\redis)
 *   - uvicorn app.main:app на локальной одноразовой БД chat_shield_verify
 *   - статический сервер web/dist с real HTTP reverse proxy /api -> engine
 * Только локальный трафик, без моков API. Проверяет /live, /ready (redis+migrations),
 * /metrics с токеном, регистрацию, вход, Playground, Demo, настройки, очередь,
 * версии правил, апелляцию, метрики суперадмина и статическую сборку Space.
 *
 * Запуск (из web/):
 *   node tests/console-e2e.cjs
 * Переменные: DATABASE_URL, REDIS_SERVER_BIN, PYTHON_BIN, E2E_KEEP_LOGS=1.
 */

const assert = require("node:assert/strict");
const { spawn, spawnSync } = require("node:child_process");
const fs = require("node:fs");
const http = require("node:http");
const net = require("node:net");
const os = require("node:os");
const path = require("node:path");

const ROOT = path.resolve(__dirname, "..", "..");
const ENGINE_DIR = path.join(ROOT, "engine");
const DIST_DIR = path.join(ROOT, "web", "dist");
const SPACE_DIR = path.join(ROOT, "web", "dist-space");
const ADMIN_TG_ID = 990000041;
const IS_WIN = process.platform === "win32";
const PYTHON =
  process.env.PYTHON_BIN || path.join(ROOT, ".venv", IS_WIN ? "Scripts/python.exe" : "bin/python");
const DATABASE_URL =
  process.env.DATABASE_URL || "postgresql+asyncpg://postgres@localhost:5432/chat_shield_verify";
const INTERNAL_TOKEN = "dev-internal-token-change-me";
const SECRET_KEY = "dev-secret-key-change-me-please-32b==";
const E2E_PASSWORD = "E2e-strong-pass-12345";
const E2E_EMAIL = "demo-seed@easycontur.local";
const E2E_METRICS_TOKEN = "e2e-metrics-token";

function loadPlaywright() {
  const candidates = [process.env.PLAYWRIGHT_MODULE, "playwright"];
  if (IS_WIN) {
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
      /* try next */
    }
  }
  throw new Error("Playwright not found; set PLAYWRIGHT_MODULE or NODE_PATH");
}

function findBin(name, extraCandidates = []) {
  const candidates = [...extraCandidates];
  if (IS_WIN) {
    const where = spawnSync("where.exe", [name], { encoding: "utf8" });
    if (where.status === 0) {
      candidates.push(
        ...where.stdout
          .split(/\r?\n/)
          .map((line) => line.trim())
          .filter(Boolean),
      );
    }
  } else {
    const which = spawnSync("which", [name], { encoding: "utf8" });
    if (which.status === 0) candidates.push(which.stdout.trim());
  }
  for (const candidate of candidates) {
    if (candidate && fs.existsSync(candidate)) return candidate;
  }
  throw new Error(`Не найден исполняемый файл ${name}`);
}

function runChecked(command, args, { cwd = ROOT, env = process.env, label = "" } = {}) {
  const result = spawnSync(command, args, {
    cwd,
    env,
    encoding: "utf8",
    timeout: 180000,
  });
  if (result.status !== 0) {
    throw new Error(
      `${label || command} failed (${result.status}):\n${(result.stderr || "").slice(-2000)}\n${(result.stdout || "").slice(-1000)}`,
    );
  }
  return result.stdout || "";
}

function parsePgUrl(rawUrl) {
  let raw = rawUrl.trim();
  raw = raw.replace(/^postgresql\+(asyncpg|psycopg):/, "postgresql:");
  raw = raw.replace(/^postgres:\/\//, "postgresql://");
  const parsed = new URL(raw);
  const dbname = decodeURIComponent(parsed.pathname.replace(/^\//, ""));
  if (!/^[A-Za-z0-9_]+$/.test(dbname)) {
    throw new Error(`Небезопасное имя БД: ${dbname}`);
  }
  if (
    dbname !== "chat_shield_verify" ||
    !["localhost", "127.0.0.1"].includes(parsed.hostname) ||
    parsed.search
  ) {
    throw new Error("E2E requires local chat_shield_verify");
  }
  return {
    host: parsed.hostname || "localhost",
    port: parsed.port || "5432",
    user: decodeURIComponent(parsed.username || "postgres"),
    password: decodeURIComponent(parsed.password || ""),
    dbname,
  };
}

function pgEnv(target) {
  const env = { ...process.env };
  if (target.password) env.PGPASSWORD = target.password;
  else delete env.PGPASSWORD;
  return env;
}

function resetAndMigrateDb() {
  const target = parsePgUrl(DATABASE_URL);
  const psql = findBin("psql");
  const env = pgEnv(target);
  runChecked(
    psql,
    [
      "-h",
      target.host,
      "-p",
      target.port,
      "-U",
      target.user,
      "-d",
      "postgres",
      "-v",
      "ON_ERROR_STOP=1",
      "-q",
      "-c",
      `DROP DATABASE IF EXISTS "${target.dbname}" WITH (FORCE);`,
      "-c",
      `CREATE DATABASE "${target.dbname}";`,
    ],
    { env, label: "psql reset e2e DB" },
  );
  const engineEnv = {
    ...process.env,
    HACATON_VERIFICATION: "1",
    LLM_PROVIDER: "disabled",
    ENABLE_RDAP: "false",
    BOTS_DRY_RUN: "true",
    DATABASE_URL,
    PYTHONPATH: `${ROOT}${path.delimiter}${ENGINE_DIR}`,
  };
  runChecked(PYTHON, ["-m", "alembic", "-c", "alembic.ini", "upgrade", "head"], {
    cwd: ENGINE_DIR,
    env: engineEnv,
    label: "alembic upgrade head",
  });
  runChecked(
    PYTHON,
    [
      "scripts/seed_demo.py",
      "--database-url",
      DATABASE_URL,
      "--password",
      E2E_PASSWORD,
    ],
    { cwd: ENGINE_DIR, env: engineEnv, label: "seed_demo.py" },
  );
  // A terminal action with no real platform destination. No dispatcher runs in E2E.
  runChecked(psql, ["-X", "-h", target.host, "-p", target.port, "-U", target.user,
    "-d", target.dbname, "-v", "ON_ERROR_STOP=1", "-c", `
    UPDATE users SET telegram_id = 910000001, email_verified_at = now() WHERE email = '${E2E_EMAIL}';
    INSERT INTO action_executions (org_id, chat_id, platform, external_chat_id, action_type,
      verdict, attempt, result, ok, idempotency_key, status, attempts, next_attempt_at,
      dead_at, diagnostics, created_at)
    SELECT org_id, id, platform, external_id, 'warn', '{}', '{}', '{}', false,
      'e2e-terminal', 'dead', 5, now(), now(), '{"dead_reason":"e2e_terminal"}', now()
    FROM chats ORDER BY id LIMIT 1`], { env, label: "seed terminal action" });
}

function freePort() {
  return new Promise((resolve, reject) => {
    const server = net.createServer();
    server.unref();
    server.on("error", reject);
    server.listen(0, "127.0.0.1", () => {
      const { port } = server.address();
      server.close(() => resolve(port));
    });
  });
}

function waitForPort(port, timeoutMs, label) {
  const deadline = Date.now() + timeoutMs;
  return new Promise((resolve, reject) => {
    const attempt = () => {
      const socket = net.connect({ host: "127.0.0.1", port });
      socket.once("connect", () => {
        socket.destroy();
        resolve();
      });
      socket.once("error", () => {
        socket.destroy();
        if (Date.now() > deadline) reject(new Error(`${label} не открыл порт ${port}`));
        else setTimeout(attempt, 150);
      });
    };
    attempt();
  });
}

async function waitForHttp(url, timeoutMs, predicate = (response) => response.ok) {
  const deadline = Date.now() + timeoutMs;
  let lastError = null;
  while (Date.now() < deadline) {
    try {
      const response = await fetch(url);
      if (predicate(response)) return response;
      lastError = new Error(`HTTP ${response.status}`);
    } catch (err) {
      lastError = err;
    }
    await new Promise((resolve) => setTimeout(resolve, 250));
  }
  throw new Error(`Не дождались ${url}: ${lastError ? lastError.message : "timeout"}`);
}

function spawnLogged(command, args, { cwd, env, logPath }) {
  const fd = fs.openSync(logPath, "a");
  const child = spawn(command, args, {
    cwd,
    env,
    stdio: ["ignore", fd, fd],
    windowsHide: true,
  });
  fs.closeSync(fd);
  return child;
}

function stopChild(child) {
  if (!child || child.exitCode !== null) return;
  if (IS_WIN) {
    spawnSync("taskkill", ["/pid", String(child.pid), "/T", "/F"], { stdio: "ignore" });
  } else {
    child.kill("SIGTERM");
    setTimeout(() => {
      if (child.exitCode === null) child.kill("SIGKILL");
    }, 2000).unref();
  }
}

function mimeType(filePath) {
  const map = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
    ".json": "application/json",
    ".woff2": "font/woff2",
  };
  return map[path.extname(filePath)] || "application/octet-stream";
}

function startAppServer(getEngineBase, dist = DIST_DIR) {
  return new Promise((resolve, reject) => {
    const server = http.createServer((req, res) => {
      const parsed = new URL(req.url || "/", "http://127.0.0.1");
      const pathname = parsed.pathname;
      const proxyPath =
        pathname.startsWith("/api/") ||
        ["/health", "/live", "/ready", "/metrics"].includes(pathname);
      if (proxyPath) {
        const engineBase = getEngineBase();
        if (!engineBase) {
          res.writeHead(503, { "Content-Type": "text/plain" });
          res.end("engine not ready");
          return;
        }
        const target = new URL(engineBase);
        const proxyReq = http.request(
          {
            hostname: target.hostname,
            port: target.port,
            path: req.url,
            method: req.method,
            headers: { ...req.headers, host: target.host },
          },
          (proxyRes) => {
            res.writeHead(proxyRes.statusCode || 502, proxyRes.headers);
            proxyRes.pipe(res);
          },
        );
        proxyReq.on("error", (err) => {
          if (res.headersSent) {
            res.destroy();
            return;
          }
          res.writeHead(502, { "Content-Type": "text/plain" });
          res.end(`proxy error: ${err.message}`);
        });
        res.on("close", () => {
          if (!res.writableEnded) proxyReq.destroy();
        });
        req.pipe(proxyReq);
        return;
      }
      try {
        let relative = decodeURIComponent(pathname);
        if (relative === "/") relative = "/index.html";
        let filePath = path.join(dist, relative);
        if (!filePath.startsWith(dist + path.sep)) {
          res.writeHead(403);
          res.end("forbidden");
          return;
        }
        if (!fs.existsSync(filePath) || !fs.statSync(filePath).isFile()) {
          if (path.extname(relative)) {
            res.writeHead(404);
            res.end("not found");
            return;
          }
          filePath = path.join(dist, "index.html");
        }
        res.writeHead(200, {
          "Content-Type": mimeType(filePath),
          "Cache-Control": "no-store",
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
      resolve({
        server,
        port: address.port,
        url: `http://127.0.0.1:${address.port}`,
      });
    });
  });
}

async function localContext(browser, origin, mobile = false, space = false) {
  const context = await browser.newContext({
    viewport: mobile ? { width: 390, height: 844 } : { width: 1280, height: 900 },
    isMobile: mobile, hasTouch: mobile, serviceWorkers: "block",
  });
  const unexpected = [];
  const blockedBranding = new Set();
  const consoleErrors = [];
  context.on("console", (message) => {
    if (message.type() !== "error") return;
    const { url, lineNumber } = message.location();
    if (blockedBranding.has(url) && message.text().includes("net::ERR_BLOCKED_BY_CLIENT")) return;
    // Keep diagnostics free of console payloads and URL parameters.
    consoleErrors.push(`console.error at ${url?.split(/[?#]/)[0].split("/").pop() || "page"}:${lineNumber}`);
  });
  await context.route("**/*", (route) => {
    const url = new URL(route.request().url());
    if (url.origin === origin) return route.continue();
    // Space embeds the public API origin. Abort even its optional branding fetch.
    const branding = space && url.origin === "https://easycontur.cloud-ip.cc" &&
      url.pathname === "/api/public/config";
    if (branding) blockedBranding.add(route.request().url());
    else unexpected.push(url.pathname);
    return route.abort("blockedbyclient");
  });
  context.checkErrors = () => {
    assert.deepEqual(unexpected, [], "unexpected external requests");
    assert.deepEqual(consoleErrors, [], "unexpected browser console errors");
  };
  return context;
}

function trackPage(page, pageErrors, serverErrors) {
  page.on("pageerror", (err) => pageErrors.push(err.message));
  page.on("response", (response) => {
    if (response.status() >= 500) {
      serverErrors.push(`${response.status()} ${new URL(response.url()).pathname}`);
    }
  });
}

// A loopback-only SMTP sink. Retain only the last code, never log mail or codes.
async function startMailbox() {
  let lastCode;
  const server = net.createServer((socket) => {
    socket.setTimeout(10000, () => socket.destroy());
    socket.on("error", () => socket.destroy());
    socket.write("220 localhost ESMTP\r\n");
    let buffer = "";
    let data = false;
    socket.setEncoding("utf8");
    socket.on("data", (chunk) => {
      buffer += chunk;
      if (buffer.length > 65536) return socket.destroy();
      if (data) {
        if (!buffer.endsWith("\r\n.\r\n")) return;
        const [headers, body] = buffer.split("\r\n\r\n", 2);
        const text = /Content-Transfer-Encoding: base64/i.test(headers)
          ? Buffer.from(body, "base64").toString("utf8") : body.replace(/=\r\n/g, "");
        lastCode = text.match(/\b\d{6}\b/)?.[0];
        data = false;
        buffer = "";
        socket.write("250 received\r\n");
        server.emit("delivered");
        return;
      }
      if (!buffer.endsWith("\r\n")) return;
      const command = buffer.trim().split(" ")[0].toUpperCase();
      buffer = "";
      if (command === "QUIT") return socket.end("221 bye\r\n");
      data = command === "DATA";
      socket.write(data ? "354 send message\r\n" : "250 localhost\r\n");
    });
  });
  await new Promise((resolve, reject) => {
    server.once("error", reject);
    server.listen(0, "127.0.0.1", resolve);
  });
  return { server, port: server.address().port, async takeCode() {
    if (!lastCode) {
      await require("node:events").once(server, "delivered", { signal: AbortSignal.timeout(10000) });
    }
    assert.ok(lastCode, "Expected a verification code over SMTP");
    const code = lastCode;
    lastCode = undefined;
    return code;
  } };
}

async function flowOnboarding(browser, webUrl, engineBase, mailbox) {
  const context = await localContext(browser, webUrl);
  const page = await context.newPage();
  const pageErrors = [];
  const serverErrors = [];
  trackPage(page, pageErrors, serverErrors);
  try {
    const email = `e2e-pending-${Date.now()}@example.com`;
    const orgName = `E2E Pending Org ${Date.now() % 100000}`;
    let sessionProbes = 0;
    page.on("request", (request) => {
      if (request.url() === `${webUrl}/api/panel/me`) sessionProbes++;
    });
    await page.goto(`${webUrl}/login`, { waitUntil: "domcontentloaded" });
    await page.getByRole("heading", { name: "Вход в консоль" }).waitFor();
    await page.getByRole("button", { name: "Регистрация", exact: true }).click();
    await page.locator("#login-email").fill(email);
    await page.locator("#login-password").fill("Pending-pass-12345");
    await page.locator("#login-name").fill("E2E Pending User");
    await page.locator("#login-org").fill(orgName);
    assert.equal(sessionProbes, 0, "fresh login must not request the current user");
    await page.getByRole("button", { name: "Создать организацию", exact: true }).click();
    const delivery = page.waitForResponse((r) => r.url().endsWith("/auth/email/verify/request"));
    await page.locator("#verify-request").click();
    assert.ok((await delivery).ok());
    await page.locator("#verify-code").fill(await mailbox.takeCode()).catch(() => {
      throw new Error("Could not enter email verification code");
    });
    await page.locator("#verify-submit").click();
    await page.locator("#bind-code").waitFor();
    await page.reload();
    await page.locator("#bind-code").waitFor();
    assert.equal(await page.getByRole("heading", { name: "Заявка на одобрении" }).count(), 0);
    const issued = await fetch(`${engineBase}/internal/auth/code/issue`, {
      method: "POST", headers: { "Content-Type": "application/json", "X-Internal-Token": INTERNAL_TOKEN },
      body: JSON.stringify({ telegram_id: 910000002, name: "QA Pending" }),
    });
    assert.ok(issued.ok);
    await page.locator("#bind-code").fill((await issued.json()).code).catch(() => {
      throw new Error("Could not enter Telegram binding code");
    });
    await page.locator("#bind-submit").click();
    await page.waitForURL("**/app/overview");
    await page.getByRole("heading", { name: "Заявка на одобрении" }).waitFor();
    await page.getByText(orgName).first().waitFor();
    await page.getByText("На одобрении", { exact: true }).waitFor();

    // Cookie-сессия должна пережить reload без localStorage-токена.
    await page.reload({ waitUntil: "domcontentloaded" });
    await page.getByRole("heading", { name: "Заявка на одобрении" }).waitFor();
    await page.getByText(orgName).first().waitFor();

    await page.goto(`${webUrl}/login`);
    await page.waitForURL("**/app/overview");
    await page.getByRole("heading", { name: "Заявка на одобрении" }).waitFor();

    await page.getByRole("link", { name: "Настройки и Telegram" }).first().click();
    await page.waitForURL("**/app/settings");
    await page.getByRole("heading", { name: "Настройки", exact: true }).waitFor();
    await page.getByText(/ещё не одобрена/).first().waitFor();
    const orgId = await page.locator("#console-org-select").inputValue();
    assert.match(orgId, /^\d+$/);
    await page.locator("main").getByText(`${orgName} #${orgId}`).first().waitFor();
    assert.match(await page.locator("main").innerText(), /Telegram подтверждён · ID •••002/);
    assert.doesNotMatch(await page.locator("main").innerText(), /910000002/);

    // Рабочие разделы для pending-организации остаются закрыты онбордингом.
    await page.goto(`${webUrl}/app/chats`, { waitUntil: "domcontentloaded" });
    await page.getByRole("heading", { name: "Заявка на одобрении" }).waitFor();
    const recovery = await localContext(browser, webUrl);
    try {
      const fresh = await recovery.newPage();
      trackPage(fresh, pageErrors, serverErrors);
      await fresh.goto(`${webUrl}/login`);
      await fresh.getByRole("button", { name: "Забыли пароль?" }).click();
      await fresh.locator("#reset-email").fill(email);
      const sent = fresh.waitForResponse((r) => r.url().endsWith("/auth/password/reset/request"));
      await fresh.locator("#reset-request").click();
      assert.ok((await sent).ok());
      await fresh.locator("#reset-code").fill(await mailbox.takeCode()).catch(() => {
        throw new Error("Could not enter recovery code");
      });
      const newPassword = require("node:crypto").randomBytes(24).toString("base64url") + "Aa1!";
      await fresh.locator("#reset-password").fill(newPassword).catch(() => {
        throw new Error("Could not enter replacement password");
      });
      await fresh.locator("#reset-submit").click();
      await fresh.locator("#login-email").fill(email);
      await fresh.locator("#login-password").fill(newPassword).catch(() => {
        throw new Error("Could not enter login password");
      });
      await fresh.getByRole("button", { name: "Войти", exact: true }).click();
      await fresh.getByRole("heading", { name: "Заявка на одобрении" }).waitFor();
      await fresh.getByText(orgName).first().waitFor();
    } finally {
      await recovery.close();
      recovery.checkErrors();
    }
    console.log("PASS recovery: SMTP reset and login with preserved organization");
    assert.deepEqual(pageErrors, [], `page errors: ${pageErrors.join("; ")}`);
    assert.deepEqual(serverErrors, [], `5xx responses: ${serverErrors.join("; ")}`);
    console.log("PASS E2E flow 1: registration, SMTP, Telegram binding, reload, pending approval");
  } finally {
    await context.close();
    context.checkErrors();
  }
}

async function fits(page) {
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - innerWidth);
  assert.ok(overflow <= 1, `${new URL(page.url()).pathname}: horizontal overflow ${overflow}px`);
}

function demoEntries(page) {
  return page.locator("a, button").filter({ hasText: /демо|demo/i });
}

async function landingActions(page, space = false) {
  const main = page.getByRole("main");
  const login = main.getByRole("link", { name: "Войти", exact: true });
  await login.waitFor();
  assert.equal(await main.locator(".btn-primary, .btn-accent").count(), 1);
  assert.match(await login.getAttribute("class"), /\bbtn-primary\b/);
  assert.equal(await demoEntries(page).count(), 1);
  const demo = page.getByRole("button", { name: "Попробовать демо", exact: true });
  assert.ok(await demo.isVisible());
  assert.match(await demo.getAttribute("class"), /\bbtn-ghost\b/);
  const prefix = space ? "#/" : "/";
  assert.equal(await login.getAttribute("href"), `${prefix}login`);
  const playground = main.getByRole("link", { name: "Открыть Playground", exact: true });
  assert.equal(await playground.getAttribute("href"), `${prefix}playground`);
  return login;
}

async function mobileFlow(browser, origin, run, space = false) {
  const context = await localContext(browser, origin, true, space);
  const page = await context.newPage();
  const errors = [];
  trackPage(page, errors, errors);
  try {
    await page.goto(origin);
    await page.getByRole("link", { name: "Открыть Playground", exact: true }).waitFor();
    await landingActions(page, space);
    const menu = page.getByRole("button", { name: "Меню навигации" });
    await menu.click();
    const nav = page.getByRole("navigation", { name: "Основная навигация" });
    await nav.getByRole("link", { name: "Playground" }).waitFor();
    await fits(page);
    await menu.click();
    await nav.waitFor({ state: "hidden" });
    await fits(page);
    await run(page);
  } finally {
    await context.close();
    context.checkErrors();
    assert.deepEqual(errors, []);
  }
}

async function publicDemo(page) {
  await page.getByRole("button", { name: "Общение", exact: true }).click();
  await page.getByText("Пропустить", { exact: true }).waitFor();
  await page.getByRole("link", { name: "Открыть Playground", exact: true }).click();
  await page.waitForURL("**/playground");
  await page.locator("#pg-text").fill("Привет! Как прошёл экзамен по математике?");
  await page.getByRole("button", { name: "Проверить", exact: true }).click();
  await page.locator(".verdict-badge").filter({ hasText: "allow" }).first().waitFor();
  assert.equal(await page.locator("#trainer-title").count(), 0);
  await fits(page);
  await page.goBack();
  const series = page.waitForResponse(/\/api\/panel\/analytics\/dashboard\?.*14d/);
  await page.getByRole("button", { name: "Попробовать демо", exact: true }).click();
  await page.waitForURL("**/app/overview");
  await page.getByRole("progressbar", { name: "Прогресс онбординга" }).waitFor();
  const report = await (await series).json();
  assert.equal(report.series.length, 14);
  assert.ok(report.series.some((b) => b.messages > 0 && b.violations > 0));
  for (const section of ["categories", "cascade", "health", "actions", "appeals"]) {
    await page.getByTestId(`dashboard-${section}`).waitFor();
  }
  const chart = page.getByTestId("dashboard-chart");
  await chart.press("ArrowLeft");
  await page.getByTestId("dashboard-tooltip").waitFor();
  await page.getByTestId("dashboard-window-24h").click();
  await page.locator('[data-testid="dashboard-chart"][max="23"]').waitFor();
  const filtered = page.waitForResponse(/\/analytics\/dashboard\?.*chat_id=/);
  await page.getByTestId("dashboard-chat").selectOption({ index: 1 });
  assert.equal((await (await filtered).json()).chats.length, 1);
  await fits(page);
  await page.goto(new URL("/app/chats", page.url()).href);
  await page.getByText(/остаются в песочнице/).waitFor();
  const shadow = page.locator("#chat-shadow");
  const before = await shadow.isChecked();
  const changed = page.waitForResponse((r) => r.request().method() === "PATCH" && /\/chats\/\d+$/.test(r.url()));
  await shadow.click();
  assert.equal((await (await changed).json()).shadow_mode, !before);
  await page.reload();
  assert.equal(await shadow.isChecked(), !before);
  const row = page.locator('[data-staff-id="724680"]');
  await page.locator("#staff-user-id").fill("724680");
  await page.locator("#staff-add").click();
  await row.locator('[data-rank="helper"]').waitFor();
  for (const rank of ["senior", "moderator"]) {
    await row.locator("select").selectOption(rank);
    await row.locator('[data-action="save"]').click();
    await row.locator(`[data-rank="${rank}"]`).waitFor();
  }
  await row.locator('[data-action="remove"]').click();
  await row.locator('[data-action="confirm"]').click();
  await row.waitFor({ state: "detached" });
  await fits(page);
  await page.goto(new URL("/app/incidents", page.url()).href);
  await page.getByTestId("incident-dry-run").first().waitFor();
  for (const action of ["accept", "reject"]) {
    const card = page.getByTestId("appeal-card").first();
    await card.getByTestId("appeal-sla").waitFor();
    await card.getByTestId("appeal-trace").locator("summary").click();
    assert.match(await card.innerText(), /L2/);
    const id = await card.getAttribute("data-appeal-id");
    const result = page.waitForResponse((r) => r.url().endsWith(`/appeals/${id}`) && r.request().method() === "PATCH");
    await card.getByTestId(`appeal-${action}`).click();
    assert.equal((await (await result).json()).label, action === "accept" ? "false_positive" : "true_positive");
    await page.getByTestId("appeal-toast").waitFor();
    await page.locator(`[data-appeal-id="${id}"]`).waitFor({ state: "detached" });
  }
  await fits(page);
  console.log("PASS Demo: 14d series, 24h filter, ranks, shadow reload, appeal FP/reject");
}

async function codeLogin(page, engineBase) {
  const issued = await fetch(`${engineBase}/internal/auth/code/issue`, {
    method: "POST", headers: { "Content-Type": "application/json", "X-Internal-Token": INTERNAL_TOKEN },
    body: JSON.stringify({ telegram_id: ADMIN_TG_ID, name: "QA Admin" }),
  });
  assert.equal(issued.status, 200);
  await page.getByRole("main").getByRole("link", { name: "Войти", exact: true }).click();
  await page.waitForURL("**/login");
  await page.locator("#login-email").waitFor();
  assert.equal(await demoEntries(page).count(), 0);
  await fits(page);
  await page.getByRole("tab", { name: /Через Telegram/ }).click();
  const { code } = await issued.json();
  await page.locator("#login-code").fill(code).catch(() => {
    throw new Error("Could not enter the local verification code");
  });
  await page.getByRole("button", { name: "Войти по коду" }).click();
  await page.waitForURL("**/app/overview");
  await page.goto(new URL("/app/superadmin", page.url()).href);
  await page.getByRole("heading", { name: "Операционные метрики за 7 дней" }).waitFor();
  await page.getByRole("row").filter({ hasText: "Инцидентов (в периоде / всего)" }).getByText(/\d+ \/ \d+/).waitFor();
  await page.getByRole("row").filter({ hasText: "Вызовов LLM" }).getByText("0", { exact: true }).waitFor();
  await fits(page);
}

// Complement the Demo UI tests with direct cookie + CSRF persistence checks.
async function panelMutation(page, endpoint, method, body) {
  return page.evaluate(async ({ endpoint, method, body }) => {
    const csrf = document.cookie.split("; ").find((entry) => entry.startsWith("ec_csrf="));
    const response = await fetch(`/api/panel/${endpoint}`, {
      method, headers: { "Content-Type": "application/json", "X-CSRF-Token": decodeURIComponent(csrf.slice(8)) },
      body: JSON.stringify(body),
    });
    if (!response.ok) throw new Error(`${endpoint}: ${response.status}`);
    return response.json();
  }, { endpoint, method, body });
}

async function exerciseRules(page, webUrl) {
  await page.goto(`${webUrl}/app/rules`);
  const selector = page.locator("#rules-chat-select");
  const chat = Number(await selector.inputValue());
  const text = page.locator("#rules-text");
  const button = (name) => page.getByRole("button", { name, exact: true });
  await text.fill("QA saved rules");
  await button("Сохранить настройки").click();
  await page.getByText(/Настройки сохранены · policy_version/).waitFor();
  await page.reload();
  await page.waitForFunction(() => document.querySelector("#rules-text")?.value === "QA saved rules");
  assert.equal(Number(await selector.inputValue()), chat);
  await button("Экспорт JSON").click();
  await page.getByText(/Политика экспортирована/).waitFor();
  const json = page.locator("#policy-json");
  const doc = JSON.parse(await json.inputValue());
  assert.equal(doc.schema_version, "1.0");
  assert.equal(doc.chat.id, chat);
  assert.equal(doc.config.rules_text, "QA saved rules");
  doc.config.rules_text = "QA imported rules";
  await json.fill(JSON.stringify(doc));
  await button("Импорт JSON").click();
  await page.getByText(`Политика импортирована, версия ${doc.policy_version + 1}`).waitFor();
  await page.getByText(`policy_version: ${doc.policy_version + 1}`, { exact: true }).first().waitFor();
  assert.equal(await text.inputValue(), doc.config.rules_text);
  await page.getByLabel("Номер версии политики для отката").fill(String(doc.policy_version));
  await button("Откатить").click();
  await page.getByText(`Выполнен откат к версии ${doc.policy_version}, новая версия ${doc.policy_version + 2}`).waitFor();
  await page.getByText(`policy_version: ${doc.policy_version + 2}`, { exact: true }).first().waitFor();
  assert.equal(await text.inputValue(), "QA saved rules");
  const previousDraft = await json.elementHandle();
  await selector.selectOption({ index: 1 });
  await page.waitForFunction((field) => !field.isConnected, previousDraft);
  assert.equal(await json.inputValue(), "", "policy draft carried over to another chat");
  const secondChat = await selector.inputValue();
  assert.notEqual(Number(secondChat), chat);
  await page.reload();
  assert.equal(await selector.inputValue(), secondChat);
  await selector.selectOption(String(chat));
  await page.waitForFunction(() => document.querySelector("#rules-text")?.value === "QA saved rules");
  assert.equal(await text.inputValue(), "QA saved rules");
  for (const shadow_mode of [false, true]) {
    const updated = await panelMutation(page, `chats/${chat}`, "PATCH", { shadow_mode });
    assert.equal(updated.shadow_mode, shadow_mode);
    const [response] = await Promise.all([page.waitForResponse(`${webUrl}/api/panel/chats`), page.reload()]);
    assert.equal((await response.json()).items.find((item) => item.id === chat).shadow_mode, shadow_mode);
    await page.waitForFunction(() => document.querySelector("#rules-text")?.value === "QA saved rules");
    assert.equal(await text.inputValue(), "QA saved rules");
  }
  await page.goto(`${webUrl}/app/incidents`);
  const incidents = page.locator('.incident-card:not([data-appeal-id])');
  const card = incidents.first();
  const id = (await card.innerText()).match(/#(\d+) ·/)[1];
  const appeal = await panelMutation(page, `incidents/${id}/appeal`, "POST", { reason: "QA review" });
  assert.ok(appeal.id && appeal.sla_due_at);
  await page.reload();
  await incidents.filter({ hasText: `#${id} ·` }).getByText("status: appealed").waitFor();
}

async function exerciseByok(page, webUrl) {
  // Only discovery is synthetic. The local panel handles persistence, masking and CSRF.
  const sample = require("node:crypto").randomUUID();
  const base = "https://example.invalid/v1";
  const catalogCalls = [];
  await page.route("**/api/panel/byok/models", (route) => {
    const request = route.request();
    const { api_key, ...fields } = request.postDataJSON();
    catalogCalls.push({ method: request.method(), fields, hasKey: api_key !== undefined });
    return route.fulfill({ json: { models: ["qa-text", "qa-vision", "qa-speech"] } });
  });
  await page.goto(`${webUrl}/app/llm`);
  await page.getByText("Ключ не подключён", { exact: true }).waitFor();
  await page.locator("#byok-base-url").fill(base);
  const key = page.locator("#byok-key");
  await key.fill(sample);
  const text = page.locator("#byok-text_model:enabled");
  await text.selectOption("qa-text");
  assert.deepEqual(catalogCalls, [{ method: "POST", fields: { protocol: "openai", base_url: base }, hasKey: true }]);
  await page.locator("#byok-vision_model").selectOption("qa-vision");
  await page.locator("#byok-stt_model").selectOption("qa-speech");
  const saved = page.waitForResponse((r) => r.url().endsWith("/api/panel/byok") && r.request().method() === "PUT");
  await page.getByRole("button", { name: "Сохранить и включить ИИ" }).click();
  const result = await saved;
  assert.ok(result.ok());
  assert.ok(!(await result.text()).includes(sample));
  await page.getByText("Настройки BYOK сохранены.").waitFor();
  await page.reload();
  assert.equal(await text.inputValue(), "qa-text");
  assert.equal(await page.locator("#byok-vision_model").inputValue(), "qa-vision");
  assert.equal(await page.locator("#byok-stt_model").inputValue(), "qa-speech");
  assert.ok(!(await key.inputValue()));
  assert.equal(catalogCalls.at(-1).hasKey, false);
  await fits(page);
  page.once("dialog", (dialog) => dialog.accept());
  await page.getByRole("button", { name: "Удалить ключ BYOK" }).click();
  await page.getByText("Ключ BYOK удалён.").waitFor();
  await page.reload();
  await page.getByText("Ключ не подключён", { exact: true }).waitFor();
}

async function exerciseSessions(browser, page, webUrl) {
  const other = await localContext(browser, webUrl);
  try {
    const login = await other.request.post(`${webUrl}/api/panel/auth/login`, {
      data: { email: E2E_EMAIL, password: E2E_PASSWORD },
      headers: { "User-Agent": "E2E-Second-Device" },
    });
    assert.equal(login.status(), 200);
    const { token } = await login.json();
    const probe = () => other.request.get(`${webUrl}/api/panel/me`, {
      headers: { Authorization: `Bearer ${token}` },
    });
    assert.equal((await probe()).status(), 200);

    await page.getByRole("link", { name: "Настройки", exact: true }).first().click();
    await page.waitForURL("**/app/settings");
    const list = page.getByRole("list", { name: "Активные сессии" });
    const rows = list.getByRole("listitem");
    const target = rows.filter({ hasText: "E2E-Second-Device" });
    const current = rows.filter({ hasText: "· текущая" });
    const count = (n) => page.getByRole("heading", { name: `Активные сессии (${n})`, exact: true });
    await target.waitFor();
    await current.waitFor();
    assert.equal(await current.getByRole("button").count(), 0);
    const before = await rows.count();
    await count(before).waitFor();
    const refreshed = page.waitForResponse((response) =>
      response.url() === `${webUrl}/api/panel/auth/sessions` && response.request().method() === "GET");
    await target.getByRole("button", { name: "Отозвать", exact: true }).click();
    const response = await refreshed;
    assert.equal(response.status(), 200);
    assert.equal((await response.json()).items.length, before - 1);
    await count(before - 1).waitFor();
    await target.waitFor({ state: "detached" });
    assert.equal(await rows.count(), before - 1);
    assert.equal((await probe()).status(), 401);
    await page.reload();
    await count(before - 1).waitFor();
    await current.waitFor();
    assert.equal(await target.count(), 0);
    console.log("PASS sessions: revoke, active count, 401 and current cookie after reload");
  } finally {
    await other.close();
    other.checkErrors();
  }
}

async function flowConsole(browser, webUrl) {
  const context = await localContext(browser, webUrl);
  const page = await context.newPage();
  const pageErrors = [];
  const serverErrors = [];
  trackPage(page, pageErrors, serverErrors);
  try {
    await page.goto(webUrl, { waitUntil: "domcontentloaded" });
    const login = await landingActions(page);
    await fits(page);
    await login.click();
    await page.waitForURL("**/login");
    await page.getByRole("heading", { name: "Вход в консоль" }).waitFor();
    await page.locator("#login-email").fill(E2E_EMAIL);
    await page.locator("#login-password").fill(E2E_PASSWORD);
    await page.getByRole("button", { name: "Войти", exact: true }).click();
    await page.waitForURL("**/app/overview");
    await page.getByRole("heading", { name: "Обзор", exact: true }).waitFor();
    await page.locator(".panel-header").getByText(/Организация: Демо EasyContur/).waitFor();
    await page.getByRole("heading", { name: "Последние инциденты" }).waitFor();
    await page.locator(".metric-card").first().waitFor();
    await page.locator(".incident-text").first().waitFor();
    assert.ok(await page.locator("#console-org-select").inputValue(), "org selector must be set");
    const progress = page.getByRole("progressbar", { name: "Прогресс онбординга" });
    const percent = Number(await progress.getAttribute("aria-valuenow"));
    assert.ok(percent > 0 && percent <= 100);
    await page.getByText(`${percent}%`, { exact: true }).first().waitFor();
    const usage = page.getByRole("region", { name: "Использование и квоты" });
    await usage.getByText(/Чатов: 3, здоровых: \d+, с нехваткой прав: \d+/).waitFor();
    assert.match(await usage.locator("dd").first().innerText(), /^3 \/ (\d+|∞)$/);
    assert.equal(await usage.locator("dd").count(), 5);
    await page.getByRole("row").filter({ hasText: "e2e_terminal" }).getByRole("button", { name: "Вернуть в очередь" }).click();
    await page.getByText("Dead-действий нет.").waitFor();
    await page.getByText("dead-записей для разбора: 0").waitFor();

    // Реальные данные из PostgreSQL сохраняются после reload (cookie auth).
    await page.reload({ waitUntil: "domcontentloaded" });
    await page.getByRole("heading", { name: "Обзор", exact: true }).waitFor();
    await page.locator(".panel-header").getByText(/Организация: Демо EasyContur/).waitFor();
    await page.locator(".incident-text").first().waitFor();

    await page.getByRole("link", { name: "Playground", exact: true }).first().click();
    await page.waitForURL("**/app/playground");
    await page.getByRole("heading", { name: "Playground", exact: true }).waitFor();
    await page.getByRole("region", { name: "Тренажёр анти-фишинга" })
      .getByRole("button", { name: "Безопасно", exact: true }).first().waitFor();
    await page.getByRole("button", { name: "Проверить", exact: true }).click();
    const verdict = page.locator(".verdict-badge").first();
    await verdict.waitFor();
    const verdictText = (await verdict.textContent()) || "";
    assert.match(verdictText, /block|review|quarantine/, `unexpected verdict: ${verdictText}`);
    await page.getByText(/слой L1/).first().waitFor();

    await exerciseSessions(browser, page, webUrl);
    await page.getByRole("heading", { name: "Настройки", exact: true }).waitFor();
    await page.getByRole("heading", { name: "Доступ и API-ключи" }).waitFor();
    await page.getByText("Аккаунт", { exact: true }).first().waitFor();
    await page.getByText(E2E_EMAIL).first().waitFor();

    // Мутация через cookie-сессию + double-submit CSRF (после reload без bearer-токена).
    const keyInput = page.locator("input[placeholder^='Название ключа']");
    await keyInput.fill("E2E Playwright key");
    await page.getByRole("button", { name: "Создать ключ", exact: true }).click();
    await page.getByText(/Ключ «E2E Playwright key» создан/).waitFor({ timeout: 15000 });
    await exerciseRules(page, webUrl);
    await exerciseByok(page, webUrl);

    assert.deepEqual(pageErrors, [], `page errors: ${pageErrors.join("; ")}`);
    assert.deepEqual(serverErrors, [], `5xx responses: ${serverErrors.join("; ")}`);
    console.log("PASS console: login, overview, progress, diagnostics, quotas, dead requeue, Playground, key creation, rules, JSON, rollback, shadow, appeal");
  } finally {
    await context.close();
    context.checkErrors();
  }
}

async function main() {
  if (!fs.existsSync(path.join(DIST_DIR, "index.html"))) {
    throw new Error("web/dist не найден: выполните npm run build перед E2E");
  }
  if (!process.env.PLAYWRIGHT_BROWSERS_PATH && fs.existsSync("W:\\cache\\playwright")) {
    process.env.PLAYWRIGHT_BROWSERS_PATH = "W:\\cache\\playwright";
  }
  const externalRedisUrl = (process.env.E2E_EXTERNAL_REDIS_URL || "").trim();
  if (externalRedisUrl && !["localhost", "127.0.0.1"].includes(new URL(externalRedisUrl).hostname)) {
    throw new Error("E2E Redis must be local");
  }
  let redisBin = null;
  if (!externalRedisUrl) {
    const redisCandidates = [];
    if (IS_WIN) {
      redisCandidates.push(
        "W:\\cache\\redis\\runtime\\Redis-8.12.2-Windows-x64-msys2\\redis-server.exe",
      );
    }
    if (process.env.REDIS_SERVER_BIN) redisCandidates.unshift(process.env.REDIS_SERVER_BIN);
    redisBin = findBin("redis-server", redisCandidates);
  }
  const chromium = loadPlaywright().chromium;
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "ec-e2e-"));
  const redisLog = path.join(tmpDir, "redis.log");
  const engineLog = path.join(tmpDir, "engine.log");
  let engineProcess = null;
  let redisProcess = null;
  let appServer = null;
  let mailbox;
  let browser = null;
  let engineBase = "";
  const extraEnv = {
    HACATON_VERIFICATION: "1",
    PYTHONPATH: `${ROOT}${path.delimiter}${ENGINE_DIR}`,
  };
  try {
    resetAndMigrateDb();

    let redisUrl;
    let contextRedisUrl;
    if (externalRedisUrl) {
      const parsedRedis = new URL(externalRedisUrl);
      const contextParsed = new URL(externalRedisUrl);
      contextParsed.pathname = "/1";
      redisUrl = parsedRedis.toString();
      contextRedisUrl = contextParsed.toString();
    } else {
      const redisPort = await freePort();
      redisProcess = spawnLogged(
        redisBin,
        [
          "--port",
          String(redisPort),
          "--bind",
          "127.0.0.1",
          "--save",
          "",
          "--appendonly",
          "no",
          "--dir",
          tmpDir,
        ],
        { cwd: tmpDir, env: process.env, logPath: redisLog },
      );
      await waitForPort(redisPort, 15000, "redis-server");
      redisUrl = `redis://127.0.0.1:${redisPort}/0`;
      contextRedisUrl = `redis://127.0.0.1:${redisPort}/1`;
    }

    appServer = await startAppServer(() => engineBase);
    mailbox = await startMailbox();
    const webUrl = appServer.url;
    const enginePort = await freePort();
    engineBase = `http://127.0.0.1:${enginePort}`;
    engineProcess = spawnLogged(
      PYTHON,
      [
        "-m",
        "uvicorn",
        "app.main:app",
        "--host",
        "127.0.0.1",
        "--port",
        String(enginePort),
        "--log-level",
        "warning",
      ],
      {
        cwd: ENGINE_DIR,
        env: {
          ...process.env,
          ...extraEnv,
          SMTP_HOST: "127.0.0.1",
          SMTP_PORT: String(mailbox.port),
          SMTP_FROM: "qa@example.com",
          SMTP_USER: "",
          SMTP_PASSWORD: "",
          SMTP_USE_TLS: "false",
          DATABASE_URL,
          REDIS_URL: redisUrl,
          CONTEXT_REDIS_URL: contextRedisUrl,
          INTERNAL_SERVICE_TOKEN: INTERNAL_TOKEN,
          SECRET_KEY,
          METRICS_TOKEN: E2E_METRICS_TOKEN,
          LLM_PROVIDER: "disabled",
          SUPERADMIN_TELEGRAM_IDS: String(ADMIN_TG_ID),
          BOTS_DRY_RUN: "true",
          LLM_API_KEY: "",
          LLM_BASE_URL: "http://127.0.0.1:9",
          ENABLE_RDAP: "false",
          SESSION_COOKIE_SECURE: "false",
          ENCRYPT_SENSITIVE_DATA: "false",
          CORS_ORIGINS: `${webUrl},http://localhost:${appServer.port}`,
          WATCHDOG_INTERVAL_SECONDS: "60",
        },
        logPath: engineLog,
      },
    );

    const live = await waitForHttp(`${engineBase}/live`, 45000);
    assert.equal(live.status, 200);
    const readyResponse = await waitForHttp(
      `${engineBase}/ready`,
      45000,
      (response) => response.status === 200,
    );
    const ready = await readyResponse.json();
    assert.equal(ready.ready, true, `ready payload: ${JSON.stringify(ready)}`);
    assert.equal(ready.checks.database.ok, true);
    assert.equal(ready.checks.migrations.ok, true);
    assert.equal(ready.checks.migrations.current, "0023_trust");
    assert.equal(ready.checks.redis.configured, true);
    assert.equal(ready.checks.redis.mode, "redis");
    assert.equal(ready.checks.redis.ok, true);

    const metricsDenied = await fetch(`${engineBase}/metrics`);
    assert.equal(metricsDenied.status, 401);
    const metricsOk = await fetch(`${engineBase}/metrics`, {
      headers: { "X-Metrics-Token": E2E_METRICS_TOKEN },
    });
    assert.equal(metricsOk.status, 200);
    const metricsText = await metricsOk.text();
    assert.ok(metricsText.includes("easycontur_check_latency_seconds_bucket"));
    assert.ok(metricsText.includes("easycontur_actions_depth"));
    console.log("PASS E2E infra: real PostgreSQL ready + real Redis ready + protected /metrics");

    browser = await chromium.launch({
      headless: true,
      args: ["--no-proxy-server", "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"],
    });
    await flowOnboarding(browser, webUrl, engineBase, mailbox);
    const space = await startAppServer(() => null, SPACE_DIR);
    try {
      await mobileFlow(browser, space.url, async (page) => {
        assert.ok(await page.evaluate(() => document.styleSheets.length > 0));
      }, true);
    } finally {
      space.server.close();
      space.server.closeAllConnections();
    }
    console.log("PASS Space static landing");
    await mobileFlow(browser, webUrl, publicDemo);
    console.log("PASS mobile landing, Playground and Demo");
    await mobileFlow(browser, webUrl, (page) => codeLogin(page, engineBase));
    console.log("PASS mobile code login and superadmin metrics");
    await flowConsole(browser, webUrl);
    console.log("PASS console-e2e (real API/PG/Redis, desktop + mobile)");
  } finally {
    mailbox?.server.close();
    if (browser) await browser.close().catch(() => {});
    if (appServer) {
      await new Promise((resolve) => {
        appServer.server.close(resolve);
        if (typeof appServer.server.closeAllConnections === "function") {
          appServer.server.closeAllConnections();
        }
      });
    }
    await new Promise((resolve) => setTimeout(resolve, 150));
    stopChild(engineProcess);
    stopChild(redisProcess);
    if (!process.env.E2E_KEEP_LOGS) {
      fs.rmSync(tmpDir, { recursive: true, force: true });
    } else {
      console.error(`E2E logs kept in ${tmpDir}`);
    }
  }
}

main().catch((err) => {
  console.error("FAIL console-e2e:", err);
  process.exit(1);
});
