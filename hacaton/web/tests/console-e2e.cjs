/* Phase 7 E2E: Playwright onboarding + console against REAL local API/PostgreSQL/Redis.
 *
 * Запускает:
 *   - временный Redis (redis-server из REDIS_SERVER_BIN / PATH / W:\cache\redis)
 *   - uvicorn app.main:app на реальной PostgreSQL (одноразовая *_verify/*_e2e/*_test БД)
 *   - статический сервер web/dist с real HTTP reverse proxy /api -> engine
 * Без page.route и без моков API. Проверяет /live, /ready (redis+migrations),
 * /metrics с токеном, регистрацию/онбординг, вход, обзор, Playground и создание
 * API-ключа через cookie-сессию + CSRF после reload.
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
  const safe = dbname.endsWith("_test") || dbname.includes("_verify") || dbname.includes("_e2e");
  if (!safe && !process.env.E2E_ALLOW_NONVERIFY) {
    throw new Error(`E2E пишет только в *_verify/*_e2e/*_test БД, получено ${dbname}`);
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

function readTail(filePath) {
  try {
    const data = fs.readFileSync(filePath, "utf8");
    return data.slice(-3000);
  } catch {
    return "";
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

function startAppServer(getEngineBase) {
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
        let filePath = path.join(DIST_DIR, relative);
        if (!filePath.startsWith(DIST_DIR)) {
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
          filePath = path.join(DIST_DIR, "index.html");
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

function trackPage(page, pageErrors, serverErrors) {
  page.on("pageerror", (err) => pageErrors.push(err.message));
  page.on("response", (response) => {
    if (response.status() >= 500) {
      serverErrors.push(`${response.status()} ${response.url()}`);
    }
  });
}

async function flowOnboarding(browser, webUrl) {
  const context = await browser.newContext({ viewport: { width: 1280, height: 900 } });
  const page = await context.newPage();
  const pageErrors = [];
  const serverErrors = [];
  trackPage(page, pageErrors, serverErrors);
  try {
    const email = `e2e-pending-${Date.now()}@example.com`;
    const orgName = `E2E Pending Org ${Date.now() % 100000}`;
    await page.goto(`${webUrl}/login`, { waitUntil: "domcontentloaded" });
    await page.getByRole("heading", { name: "Вход в консоль" }).waitFor();
    await page.getByRole("button", { name: "Регистрация", exact: true }).click();
    await page.locator("#login-email").fill(email);
    await page.locator("#login-password").fill("Pending-pass-12345");
    await page.locator("#login-name").fill("E2E Pending User");
    await page.locator("#login-org").fill(orgName);
    await page.getByRole("button", { name: "Создать организацию", exact: true }).click();
    await page.waitForURL("**/app/overview");
    await page.getByRole("heading", { name: "Заявка на одобрении" }).waitFor();
    await page.getByText(orgName).first().waitFor();
    await page.getByText("На одобрении", { exact: true }).waitFor();

    // Cookie-сессия должна пережить reload без localStorage-токена.
    await page.reload({ waitUntil: "domcontentloaded" });
    await page.getByRole("heading", { name: "Заявка на одобрении" }).waitFor();
    await page.getByText(orgName).first().waitFor();

    await page.getByRole("link", { name: "Настройки и Telegram" }).first().click();
    await page.waitForURL("**/app/settings");
    await page.getByRole("heading", { name: "Настройки", exact: true }).waitFor();
    await page.getByText(/ещё не одобрена/).first().waitFor();

    // Рабочие разделы для pending-организации остаются закрыты онбордингом.
    await page.goto(`${webUrl}/app/chats`, { waitUntil: "domcontentloaded" });
    await page.getByRole("heading", { name: "Заявка на одобрении" }).waitFor();
    assert.deepEqual(pageErrors, [], `page errors: ${pageErrors.join("; ")}`);
    assert.deepEqual(serverErrors, [], `5xx responses: ${serverErrors.join("; ")}`);
    console.log("PASS E2E flow 1: real registration, cookie session reload, pending onboarding gating");
  } finally {
    await context.close();
  }
}

async function flowConsole(browser, webUrl) {
  const context = await browser.newContext({ viewport: { width: 1280, height: 900 } });
  const page = await context.newPage();
  const pageErrors = [];
  const serverErrors = [];
  trackPage(page, pageErrors, serverErrors);
  try {
    await page.goto(`${webUrl}/login`, { waitUntil: "domcontentloaded" });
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

    // Реальные данные из PostgreSQL сохраняются после reload (cookie auth).
    await page.reload({ waitUntil: "domcontentloaded" });
    await page.getByRole("heading", { name: "Обзор", exact: true }).waitFor();
    await page.locator(".panel-header").getByText(/Организация: Демо EasyContur/).waitFor();
    await page.locator(".incident-text").first().waitFor();

    await page.getByRole("link", { name: "Playground", exact: true }).first().click();
    await page.waitForURL("**/app/playground");
    await page.getByRole("heading", { name: "Playground", exact: true }).waitFor();
    await page.getByRole("button", { name: "Проверить", exact: true }).click();
    const verdict = page.locator(".verdict-badge").first();
    await verdict.waitFor();
    const verdictText = (await verdict.textContent()) || "";
    assert.match(verdictText, /block|review|quarantine/, `unexpected verdict: ${verdictText}`);
    await page.getByText(/слой L1/).first().waitFor();

    await page.getByRole("link", { name: "Настройки", exact: true }).first().click();
    await page.waitForURL("**/app/settings");
    await page.getByRole("heading", { name: "Настройки", exact: true }).waitFor();
    await page.getByRole("heading", { name: "Доступ и API-ключи" }).waitFor();
    await page.getByText("Аккаунт", { exact: true }).first().waitFor();
    await page.getByText(E2E_EMAIL).first().waitFor();

    // Мутация через cookie-сессию + double-submit CSRF (после reload без bearer-токена).
    const keyInput = page.locator("input[placeholder^='Название ключа']");
    await keyInput.fill("E2E Playwright key");
    await page.getByRole("button", { name: "Создать ключ", exact: true }).click();
    await page.getByText(/Ключ «E2E Playwright key» создан/).waitFor({ timeout: 15000 });

    assert.deepEqual(pageErrors, [], `page errors: ${pageErrors.join("; ")}`);
    assert.deepEqual(serverErrors, [], `5xx responses: ${serverErrors.join("; ")}`);
    console.log("PASS E2E flow 2: real login, overview, Playground, CSRF API-key mutation");
  } finally {
    await context.close();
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
          DATABASE_URL,
          REDIS_URL: redisUrl,
          CONTEXT_REDIS_URL: contextRedisUrl,
          INTERNAL_SERVICE_TOKEN: INTERNAL_TOKEN,
          SECRET_KEY,
          METRICS_TOKEN: E2E_METRICS_TOKEN,
          LLM_PROVIDER: "disabled",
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
    assert.equal(ready.checks.migrations.current, "0015_integrations");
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

    browser = await chromium.launch({ headless: true });
    await flowOnboarding(browser, webUrl);
    await flowConsole(browser, webUrl);
    console.log("PASS console-e2e (real API/PG/Redis, 2 flows)");
  } catch (err) {
    const redisTail = readTail(redisLog);
    const engineTail = readTail(engineLog);
    if (redisTail.trim()) console.error(`--- redis log ---\n${redisTail}`);
    if (engineTail.trim()) console.error(`--- engine log ---\n${engineTail}`);
    throw err;
  } finally {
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
