param(
    [switch]$SkipWeb,
    [switch]$SkipSmoke,
    [switch]$SkipScan
)

$ErrorActionPreference = "Stop"
$hacaton = $PSScriptRoot
$projectRoot = Split-Path -Parent $hacaton
$venv = Join-Path $hacaton ".venv"
$python = Join-Path $venv "Scripts\python.exe"
$engine = Join-Path $hacaton "engine"
$bots = Join-Path $hacaton "bots"
$web = Join-Path $hacaton "web"
$testDb = "postgresql+asyncpg://postgres@localhost:5432/chat_shield_test"

if (-not (Test-Path $python)) {
    throw "Не найден venv: $python. Создайте: uv venv --python 3.12 hacaton/.venv && установите зависимости из engine/pyproject.toml и aiogram/httpx/python-dotenv."
}

$env:PYTHONPATH = $hacaton
$env:DATABASE_URL = $testDb
$env:TEST_DATABASE_URL = $testDb
$env:INTERNAL_SERVICE_TOKEN = "dev-internal-token-change-me"

function Invoke-Checked {
    param([string]$Name, [string]$File, [string[]]$Arguments, [string]$WorkDir = $hacaton)
    Write-Host "==> $Name" -ForegroundColor Cyan
    Push-Location $WorkDir
    try {
        & $File @Arguments
        if ($LASTEXITCODE -ne 0) {
            throw "Шаг '$Name' завершился с кодом $LASTEXITCODE"
        }
    } finally {
        Pop-Location
    }
}

Write-Host "=== 1/7 Движок: lint, типы, тесты ===" -ForegroundColor Yellow
Invoke-Checked "ruff check (engine)" $python @("-m", "ruff", "check", "app", "scripts", "migrations", "tests") $engine
Invoke-Checked "ruff format --check (engine)" $python @("-m", "ruff", "format", "--check", "app", "scripts", "migrations", "tests") $engine
Invoke-Checked "basedpyright (engine)" (Join-Path $venv "Scripts\basedpyright.exe") @("app") $engine
Invoke-Checked "pytest (engine)" $python @("-m", "pytest", "-q") $engine

Write-Host "=== 2/7 Alembic: upgrade -> downgrade -> upgrade ===" -ForegroundColor Yellow
$alembic = Join-Path $venv "Scripts\alembic.exe"
Invoke-Checked "alembic upgrade head" $alembic @("-c", "alembic.ini", "upgrade", "head") $engine
Invoke-Checked "alembic downgrade base" $alembic @("-c", "alembic.ini", "downgrade", "base") $engine
Invoke-Checked "alembic upgrade head (повторно)" $alembic @("-c", "alembic.ini", "upgrade", "head") $engine

Write-Host "=== 3/7 Качество L1 на holdout ===" -ForegroundColor Yellow
Invoke-Checked "eval holdout --enforce" $python @("scripts\eval.py", "--enforce") $engine

Write-Host "=== 4/7 Боты: lint, тесты ===" -ForegroundColor Yellow
Invoke-Checked "ruff check (bots)" $python @("-m", "ruff", "check", "bots", "--config", "bots\pyproject.toml") $hacaton
Invoke-Checked "ruff format --check (bots)" $python @("-m", "ruff", "format", "--check", "bots") $hacaton
Invoke-Checked "pytest (bots)" $python @("-m", "pytest", "bots\tests", "-q") $hacaton

if (-not $SkipWeb) {
    Write-Host "=== 5/7 Веб: biome, tsc, vite build ===" -ForegroundColor Yellow
    $biome = (Get-Command biome -ErrorAction SilentlyContinue)
    if (-not $biome) { throw "biome не найден в PATH" }
    Invoke-Checked "biome check (web)" $biome.Source @("check", "src") $web
    Invoke-Checked "tsc --noEmit (web)" "npx.cmd" @("--no-install", "tsc", "--noEmit") $web
    Invoke-Checked "vite build (web)" "npx.cmd" @("--no-install", "vite", "build") $web
}

if (-not $SkipSmoke) {
    Write-Host "=== 6/7 Smoke движка (uvicorn + xh) ===" -ForegroundColor Yellow
    $port = 8099
    $env:DATABASE_URL = $testDb
    $engineProcess = Start-Process -FilePath $python `
        -ArgumentList @("-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "$port") `
        -WorkingDirectory $engine -PassThru -WindowStyle Hidden
    try {
        $ready = $false
        for ($i = 0; $i -lt 30; $i++) {
            Start-Sleep -Milliseconds 500
            try {
                $health = Invoke-RestMethod -Uri "http://127.0.0.1:$port/health" -TimeoutSec 2
                if ($health.status -eq "ok") { $ready = $true; break }
            } catch {}
        }
        if (-not $ready) { throw "Движок не поднялся на порту $port" }
        Write-Host "  /health -> ok (бренд: $($health.brand), БД: $($health.database))"

        $phishRaw = & xh --ignore-stdin --print b --timeout 15 POST "http://127.0.0.1:$port/api/v1/check" text="Срочно! Ваш аккаунт Госуслуг заблокирован, подтвердите на gosuslugi-pay.ru"
        if ($LASTEXITCODE -ne 0) { throw "xh не смог выполнить запрос check (phishing)" }
        $phish = $phishRaw | ConvertFrom-Json
        if ($phish.verdict -ne "block" -or $phish.category -ne "PHISHING") {
            throw "Smoke: ожидался block/PHISHING, получено $($phish.verdict)/$($phish.category)"
        }
        Write-Host "  фишинг -> $($phish.verdict) ($($phish.score), $($phish.category))"

        $safeRaw = & xh --ignore-stdin --print b --timeout 15 POST "http://127.0.0.1:$port/api/v1/check" text="Привет! Как прошёл экзамен по математике?"
        $safe = $safeRaw | ConvertFrom-Json
        if ($safe.verdict -ne "allow") {
            throw "Smoke: чистое сообщение получило вердикт $($safe.verdict)"
        }
        Write-Host "  чистое сообщение -> $($safe.verdict) (токенов сэкономлено: $($safe.tokens_saved))"
    } finally {
        if ($engineProcess -and -not $engineProcess.HasExited) {
            Stop-Process -Id $engineProcess.Id -Force -ErrorAction SilentlyContinue
        }
    }
}

Write-Host "=== 7/7 Секреты и git ===" -ForegroundColor Yellow
if (-not $SkipScan) {
    Push-Location $projectRoot
    try {
        & ws scan
        if ($LASTEXITCODE -ne 0) { throw "ws scan нашёл секреты" }
    } finally {
        Pop-Location
    }
}
if (Test-Path (Join-Path $projectRoot ".git")) {
    $trackedEnv = & git -C $projectRoot ls-files ".env" ".env.*" "hacaton/.env"
    if ($trackedEnv) { throw ".env попал в индекс git: $trackedEnv" }
    Write-Host "  .env не отслеживается git"
}

Write-Host "ВСЕ ПРОВЕРКИ ПРОЙДЕНЫ" -ForegroundColor Green
