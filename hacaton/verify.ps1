param(
    [switch]$SkipWeb,
    [switch]$SkipSmoke,
    [switch]$SkipScan
)

$ErrorActionPreference = "Stop"
$PSNativeCommandUseErrorActionPreference = $false

$hacaton = $PSScriptRoot
$projectRoot = Split-Path -Parent $hacaton
$venv = Join-Path $hacaton ".venv"
$python = Join-Path $venv "Scripts\python.exe"
$alembic = Join-Path $venv "Scripts\alembic.exe"
$basedpyright = Join-Path $venv "Scripts\basedpyright.exe"
$engine = Join-Path $hacaton "engine"
$bots = Join-Path $hacaton "bots"
$web = Join-Path $hacaton "web"

$pgHost = "localhost"
$pgPort = 5432
$pgUser = "postgres"
$verifyDb = "chat_shield_verify"
$cycleDb = "chat_shield_verify_cycle"
$verifyDbUrl = "postgresql+asyncpg://${pgUser}@${pgHost}:${pgPort}/${verifyDb}"
$pgBaseArgs = @("-h", $pgHost, "-p", "$pgPort", "-U", $pgUser, "-d", "postgres")

# Verification isolation: never inherit application env/credentials or read real .env files.
$verificationEnvNames = @(
    "BRAND_NAME", "ENGINE_HOST", "ENGINE_PORT", "ENGINE_BASE_URL",
    "INTERNAL_SERVICE_TOKEN", "DATABASE_URL", "TEST_DATABASE_URL", "REDIS_URL",
    "CORS_ORIGINS", "SPACE_ALLOWED_ORIGINS", "ALLOWED_WEBHOOK_HOSTS",
    "PUBLIC_BASE_URL", "PUBLIC_URL", "SECRET_KEY", "JWT_SECRET",
    "LLM_PROVIDER", "LLM_BASE_URL", "LLM_MODEL", "LLM_API_KEY",
    "LLM_MAX_TOKENS", "LLM_TIMEOUT_SECONDS", "SUPERADMIN_TELEGRAM_IDS",
    "TELEGRAM_MODERATOR_BOT_TOKEN", "TELEGRAM_CONFIG_BOT_TOKEN",
    "TELEGRAM_SUPPORT_BOT_TOKEN", "TELEGRAM_MODERATOR_BOT_USERNAME",
    "TELEGRAM_CONFIG_BOT_USERNAME", "TELEGRAM_SUPPORT_BOT_USERNAME",
    "BOTS_DRY_RUN", "VK_GROUP_TOKEN", "VK_GROUP_ID", "MAX_BOT_TOKEN",
    "MAX_API_BASE", "ENABLE_RDAP", "RATE_LIMIT_ANONYMOUS_PER_MINUTE",
    "RATE_LIMIT_API_KEY_PER_MINUTE", "DAILY_LLM_LIMIT_PER_ORG",
    "SUSPENSION_TTL_SECONDS", "DOMAIN", "ACME_EMAIL", "POSTGRES_DB",
    "POSTGRES_USER", "POSTGRES_PASSWORD", "PGPASSWORD",
    "VITE_API_BASE_URL", "VITE_API_URL", "HACATON_VERIFICATION",
    "SECRET_KEY_RING", "CONTEXT_REDIS_URL", "CONTEXT_CACHE_TTL_SECONDS",
    "SESSION_COOKIE_SECURE", "ENCRYPT_SENSITIVE_DATA",
    "LLM_ALLOWED_LOCAL_ENDPOINTS", "REQUIRE_SUPERADMIN_TOTP",
    "DEMO_PER_IP_DAILY_LIMIT", "DEMO_PER_IP_MINUTE_LIMIT",
    "ANONYMOUS_CHECK_PER_IP_DAILY_LIMIT", "ANONYMOUS_CHECK_GLOBAL_DAILY_LIMIT"
)
foreach ($name in $verificationEnvNames) {
    Remove-Item -Path ("Env:" + $name) -ErrorAction SilentlyContinue
}

$env:HACATON_VERIFICATION = "1"
$env:PYTHONPATH = $hacaton
$env:DATABASE_URL = $verifyDbUrl
$env:TEST_DATABASE_URL = $verifyDbUrl
$env:INTERNAL_SERVICE_TOKEN = "dev-internal-token-change-me"
$env:SECRET_KEY = "dev-secret-key-change-me-please-32b=="
$env:JWT_SECRET = ""
$env:REDIS_URL = ""
$env:LLM_API_KEY = ""
$env:LLM_BASE_URL = "http://127.0.0.1:9"
$env:LLM_PROVIDER = "disabled"
$env:ENABLE_RDAP = "false"
$env:BOTS_DRY_RUN = "true"
$env:TELEGRAM_MODERATOR_BOT_TOKEN = ""
$env:TELEGRAM_CONFIG_BOT_TOKEN = ""
$env:TELEGRAM_SUPPORT_BOT_TOKEN = ""
$env:SUPERADMIN_TELEGRAM_IDS = ""
$env:VK_GROUP_TOKEN = ""
$env:VK_GROUP_ID = ""
$env:MAX_BOT_TOKEN = ""

$failures = [System.Collections.Generic.List[string]]::new()
$skipped = [System.Collections.Generic.List[string]]::new()

function Add-Failure {
    param([string]$Message)
    $script:failures.Add($Message) | Out-Null
    Write-Host "  [FAIL] $Message" -ForegroundColor Red
}

function Invoke-Native {
    param(
        [string]$Name,
        [string]$FilePath,
        [string[]]$Arguments = @(),
        [string]$WorkDir = $hacaton
    )
    Write-Host "-> $Name" -ForegroundColor Cyan
    Push-Location -LiteralPath $WorkDir
    try {
        & $FilePath @Arguments
        $code = $LASTEXITCODE
    } finally {
        Pop-Location
    }
    if ($code -ne 0) {
        throw "$Name завершился с кодом $code"
    }
}

function Invoke-Section {
    param([string]$Title, [scriptblock]$Body)
    Write-Host "`n=== $Title ===" -ForegroundColor Yellow
    try {
        & $Body
    } catch {
        Add-Failure "$Title - $($_.Exception.Message)"
    }
}

function Assert-TestDbName {
    param([string]$DbName)
    if ($DbName -ne $verifyDb -and $DbName -ne $cycleDb) {
        throw "Запрещено изменять не тестовую БД: $DbName"
    }
}

function Reset-TestDb {
    param([string]$DbName)
    Assert-TestDbName $DbName
    $dropSql = 'DROP DATABASE IF EXISTS "' + $DbName + '" WITH (FORCE);'
    $createSql = 'CREATE DATABASE "' + $DbName + '";'
    $dropOut = & psql @pgBaseArgs -v ON_ERROR_STOP=1 -q -c $dropSql 2>&1
    if ($LASTEXITCODE -ne 0) {
        throw "Не удалось удалить тестовую БД $DbName`: $($dropOut -join ' ')"
    }
    $createOut = & psql @pgBaseArgs -v ON_ERROR_STOP=1 -q -c $createSql 2>&1
    if ($LASTEXITCODE -ne 0) {
        throw "Не удалось создать тестовую БД $DbName`: $($createOut -join ' ')"
    }
}

function Drop-TestDb {
    param([string]$DbName)
    Assert-TestDbName $DbName
    $dropSql = 'DROP DATABASE IF EXISTS "' + $DbName + '" WITH (FORCE);'
    & psql @pgBaseArgs -v ON_ERROR_STOP=1 -q -c $dropSql 2>&1 | Out-Null
}

Invoke-Section "1/8 Репозиторий, окружение и обязательные артефакты среза" {
    if (-not (Test-Path -LiteralPath $python)) {
        throw "Не найден venv: $python. Создайте окружение и установите зависимости."
    }
    if (-not (Get-Command psql -ErrorAction SilentlyContinue)) {
        throw "psql не найден в PATH - проверьте PostgreSQL"
    }
    $requiredArtifacts = @(
        @{ Path = "engine/tests/test_vertical_slice.py"; Desc = "тесты API, изоляции, edit/dedup, LLM, лимитов, демо и приватности" },
        @{ Path = "engine/tests/test_stage8_engine.py"; Desc = "тесты этапа 8: сетки чатов, gban, HMAC-вебхуки, SSRF и витрина Space" },
        @{ Path = "bots/tests/test_moderator_mvp.py"; Desc = "тесты Telegram Модератора MVP: события, действия, 10 команд, журнал" }
    )
    $missing = @()
    foreach ($item in $requiredArtifacts) {
        $full = Join-Path $hacaton $item.Path
        if (-not (Test-Path -LiteralPath $full)) {
            $missing += "$($item.Path) ($($item.Desc))"
        }
    }
    if ($missing.Count -gt 0) {
        throw "Отсутствуют обязательные артефакты вертикального среза: " + ($missing -join "; ")
    }
    Write-Host "  обязательные файлы на месте" -ForegroundColor Green
}

Invoke-Section "2/8 PostgreSQL и Alembic на отдельной тестовой БД" {
    $pgCheck = & psql @pgBaseArgs -tAc "SELECT 1" 2>&1
    if ($LASTEXITCODE -ne 0 -or (($pgCheck -join "`n").Trim() -ne "1")) {
        throw "PostgreSQL недоступен на ${pgHost}:${pgPort}: $($pgCheck -join ' ')"
    }
    Write-Host "  PostgreSQL доступен на ${pgHost}:${pgPort}" -ForegroundColor Green

    Reset-TestDb $verifyDb
    $env:DATABASE_URL = $verifyDbUrl
    Invoke-Native "alembic upgrade head ($verifyDb)" $alembic @("-c", "alembic.ini", "upgrade", "head") $engine

    $oldDbUrl = $env:DATABASE_URL
    try {
        Reset-TestDb $cycleDb
        $env:DATABASE_URL = "postgresql+asyncpg://${pgUser}@${pgHost}:${pgPort}/${cycleDb}"
        Invoke-Native "alembic upgrade head (одноразовая БД)" $alembic @("-c", "alembic.ini", "upgrade", "head") $engine
        Invoke-Native "alembic downgrade base (одноразовая БД)" $alembic @("-c", "alembic.ini", "downgrade", "base") $engine
        Invoke-Native "alembic upgrade head повторно (одноразовая БД)" $alembic @("-c", "alembic.ini", "upgrade", "head") $engine
    } finally {
        $env:DATABASE_URL = $oldDbUrl
        try { Drop-TestDb $cycleDb } catch { Write-Host "  предупреждение очистки $cycleDb`: $($_.Exception.Message)" -ForegroundColor DarkYellow }
    }
}

Invoke-Section "3/8 Движок: Ruff, basedpyright (отчёт), pytest" {
    if (-not (Test-Path -LiteralPath $engine)) {
        throw "Нет каталога движка: $engine"
    }
    Invoke-Native "ruff check (engine)" $python @("-m", "ruff", "check", "app", "scripts", "migrations", "tests") $engine
    Invoke-Native "ruff format --check (engine)" $python @("-m", "ruff", "format", "--check", "app", "scripts", "migrations", "tests") $engine

    Write-Host "-> basedpyright basic (неблокирующий отчёт)" -ForegroundColor Cyan
    if (Test-Path -LiteralPath $basedpyright) {
        Push-Location -LiteralPath $engine
        try {
            & $basedpyright "app"
            $bpCode = $LASTEXITCODE
        } finally {
            Pop-Location
        }
        Write-Host "  basedpyright код выхода $bpCode (на итог не влияет)" -ForegroundColor DarkYellow
    } else {
        Write-Host "  basedpyright не установлен (неблокирующий шаг пропущен)" -ForegroundColor DarkYellow
    }

    Invoke-Native "pytest (engine)" $python @("-m", "pytest", "-q") $engine
    Invoke-Native "pytest acceptance: test_vertical_slice.py" $python @("-m", "pytest", "-q", "tests/test_vertical_slice.py") $engine
}

Invoke-Section "4/8 Качество L1 на holdout (без платной LLM)" {
    $holdout = Join-Path $engine "corpus\holdout.jsonl"
    if (-not (Test-Path -LiteralPath $holdout)) {
        throw "Нет holdout-корпуса: $holdout"
    }
    Invoke-Native "eval.py --enforce" $python @("scripts\eval.py", "--enforce") $engine
}

Invoke-Section "5/8 Боты: Ruff, pytest" {
    if (-not (Test-Path -LiteralPath $bots)) {
        throw "Нет каталога ботов: $bots"
    }
    Invoke-Native "ruff check (bots)" $python @("-m", "ruff", "check", "bots", "--config", "bots\pyproject.toml") $hacaton
    Invoke-Native "ruff format --check (bots)" $python @("-m", "ruff", "format", "--check", "bots") $hacaton
    Invoke-Native "pytest (bots)" $python @("-m", "pytest", "bots\tests", "-q") $hacaton
    Invoke-Native "pytest acceptance: test_moderator_mvp.py" $python @("-m", "pytest", "bots\tests\test_moderator_mvp.py", "-q") $hacaton
}

Invoke-Section "6/8 Веб: Biome, tsc --noEmit, vite build и сборка витрины Space" {
    if ($SkipWeb) {
        $skipped.Add("Web: Biome/tsc/vite build/space (-SkipWeb)") | Out-Null
        Write-Host "  пропущено (-SkipWeb: Biome, tsc --noEmit, vite build, dist-space)" -ForegroundColor DarkYellow
        return
    }
    if (-not (Test-Path -LiteralPath $web)) {
        throw "Нет каталога веб: $web"
    }
    $biome = Get-Command biome -ErrorAction SilentlyContinue
    if (-not $biome) {
        throw "biome не найден в PATH"
    }
    Invoke-Native "biome check (web)" $biome.Source @("check", "src") $web
    Invoke-Native "tsc --noEmit (web)" "npx.cmd" @("--no-install", "tsc", "--noEmit") $web
    Invoke-Native "vite build (web)" "npx.cmd" @("--no-install", "vite", "build") $web
    Invoke-Native "vite build --mode space (web/dist-space)" "npm.cmd" @("run", "build:space") $web

    $spaceDir = Join-Path $web "dist-space"
    $spaceIndex = Join-Path $spaceDir "index.html"
    if (-not (Test-Path -LiteralPath $spaceIndex)) {
        throw "Не собран статический бандл Space: $spaceIndex"
    }
    $indexContent = Get-Content -LiteralPath $spaceIndex -Raw
    if ($indexContent -notmatch 'id="root"') {
        throw "dist-space/index.html не содержит корневой элемент #root"
    }
    if ($indexContent -notmatch 'easycontur\.cloud-ip\.cc') {
        throw "dist-space/index.html не содержит API-базу https://easycontur.cloud-ip.cc"
    }
    $spaceAssets = Get-ChildItem -LiteralPath (Join-Path $spaceDir "assets") -Filter "*.js" -ErrorAction SilentlyContinue
    $bundleText = ($spaceAssets | ForEach-Object { Get-Content -LiteralPath $_.FullName -Raw }) -join "`n"
    if ($bundleText -notmatch 'https://easycontur\.cloud-ip\.cc') {
        throw "Бандл dist-space не содержит VITE_API_BASE_URL=https://easycontur.cloud-ip.cc"
    }
    Write-Host "  витрина Space: dist-space/index.html + assets с API https://easycontur.cloud-ip.cc" -ForegroundColor Green
}

Invoke-Section "7/8 Smoke API без платной LLM и без санкций в живых чатах" {
    if ($SkipSmoke) {
        $skipped.Add("Smoke API (-SkipSmoke)") | Out-Null
        Write-Host "  пропущено (-SkipSmoke)" -ForegroundColor DarkYellow
        return
    }
    Reset-TestDb $verifyDb
    $env:DATABASE_URL = $verifyDbUrl
    Invoke-Native "alembic upgrade head перед smoke" $alembic @("-c", "alembic.ini", "upgrade", "head") $engine

    $port = 8099
    $engineProcess = Start-Process -FilePath $python `
        -ArgumentList @("-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "$port") `
        -WorkingDirectory $engine -PassThru -WindowStyle Hidden
    try {
        $health = $null
        for ($i = 0; $i -lt 40; $i++) {
            Start-Sleep -Milliseconds 500
            try {
                $candidate = Invoke-RestMethod -Uri "http://127.0.0.1:$port/health" -TimeoutSec 2
                if ($candidate.status -eq "ok") {
                    $health = $candidate
                    break
                }
            } catch {}
        }
        if (-not $health) {
            throw "Движок не поднялся на порту $port"
        }
        Write-Host "  /health -> ok" -ForegroundColor Green

        $phishRaw = & xh --ignore-stdin --print b --timeout 15 POST "http://127.0.0.1:$port/api/v1/check" "text=Срочно! Ваш аккаунт Госуслуг заблокирован, подтвердите на gosuslugi-pay.ru"
        if ($LASTEXITCODE -ne 0) {
            throw "xh не смог выполнить запрос /api/v1/check (phishing)"
        }
        $phish = $phishRaw | ConvertFrom-Json
        if ($phish.verdict -ne "block" -or $phish.category -ne "PHISHING") {
            throw "Smoke: ожидался block/PHISHING, получено $($phish.verdict)/$($phish.category)"
        }
        Write-Host "  фишинг -> block (PHISHING)" -ForegroundColor Green

        $safeRaw = & xh --ignore-stdin --print b --timeout 15 POST "http://127.0.0.1:$port/api/v1/check" "text=Привет! Как прошёл экзамен по математике?"
        if ($LASTEXITCODE -ne 0) {
            throw "xh не смог выполнить запрос /api/v1/check (safe)"
        }
        $safe = $safeRaw | ConvertFrom-Json
        if ($safe.verdict -ne "allow") {
            throw "Smoke: чистое сообщение получило вердикт $($safe.verdict)"
        }
        Write-Host "  чистое сообщение -> allow" -ForegroundColor Green
    } finally {
        if ($engineProcess -and -not $engineProcess.HasExited) {
            Stop-Process -Id $engineProcess.Id -Force -ErrorAction SilentlyContinue
        }
    }
}

Invoke-Section "8/8 Секреты и git" {
    if ($SkipScan) {
        $skipped.Add("Секреты: ws scan (-SkipScan)") | Out-Null
        Write-Host "  скан секретов пропущен (-SkipScan)" -ForegroundColor DarkYellow
    } else {
        $wsCommand = Get-Command ws -ErrorAction SilentlyContinue
        if (-not $wsCommand) {
            throw "ws не найден в PATH — скан секретов не выполнен (для осознанного пропуска используйте -SkipScan)"
        }
        Push-Location -LiteralPath $projectRoot
        try {
            & $wsCommand.Source scan
            if ($LASTEXITCODE -ne 0) {
                throw "ws scan нашёл секреты"
            }
        } finally {
            Pop-Location
        }
    }
    if (Test-Path -LiteralPath (Join-Path $projectRoot ".git")) {
        $tracked = & git -C $projectRoot ls-files
        $gitTrackedCode = $LASTEXITCODE
        if ($gitTrackedCode -ne 0) {
            throw "git ls-files завершился с кодом $gitTrackedCode"
        }
        $badEnv = $tracked | Where-Object { $_ -match '(^|/)\.env($|\.)' -and $_ -notmatch '\.env\.example$' }
        if ($badEnv) {
            throw ".env попал в индекс git: $($badEnv -join ', ')"
        }
        & git -C $projectRoot check-ignore -q .env
        if ($LASTEXITCODE -ne 0) {
            throw ".env не исключён правилами .gitignore"
        }
        Write-Host "  .env не в индексе и игнорируется git" -ForegroundColor Green
    } else {
        $skipped.Add("git-проверка (.git отсутствует)") | Out-Null
        Write-Host "  проверка индекса git пропущена: .git отсутствует" -ForegroundColor DarkYellow
    }
}

if ($failures.Count -gt 0) {
    Write-Host "`nПРОВЕРКА НЕ ПРОЙДЕНА (ошибок: $($failures.Count)):" -ForegroundColor Red
    for ($i = 0; $i -lt $failures.Count; $i++) {
        Write-Host "  $($i + 1). $($failures[$i])" -ForegroundColor Red
    }
    exit 1
}

if ($skipped.Count -gt 0) {
    Write-Host "`nПРОЙДЕНО С ПРОПУСКАМИ ($($skipped -join '; '))" -ForegroundColor Yellow
    exit 0
}

Write-Host "`nВСЕ ПРОВЕРКИ ПРОЙДЕНЫ" -ForegroundColor Green
exit 0
