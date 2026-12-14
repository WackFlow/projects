param(
    [switch]$SkipBots,
    [int]$EnginePort = 8000,
    [int]$WebPort = 5173,
    [string]$Cloudflared = "cloudflared"
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root "..\.venv\Scripts\python.exe"
if (-not (Test-Path $python)) {
    throw "Не найден venv: $python. Создайте его: uv venv --python 3.12 hacaton/.venv"
}

$processes = @()

function Start-Proc([string]$Name, [string]$FilePath, [string[]]$ArgumentList, [string]$WorkDir) {
    Write-Host "▶ Запуск $Name" -ForegroundColor Cyan
    $p = Start-Process -FilePath $FilePath -ArgumentList $ArgumentList -WorkingDirectory $WorkDir -PassThru -WindowStyle Hidden
    $script:processes += $p
    return $p
}

try {
    $env:DATABASE_URL = if ($env:DATABASE_URL) { $env:DATABASE_URL } else { "postgresql+asyncpg://postgres@localhost:5432/chat_shield" }
    $env:ENGINE_BASE_URL = "http://127.0.0.1:$EnginePort"
    $env:PYTHONPATH = $root

    Write-Host "Миграции БД..." -ForegroundColor Yellow
    Push-Location (Join-Path $root "engine")
    & (Join-Path $root "..\.venv\Scripts\alembic.exe") -c alembic.ini upgrade head
    Pop-Location

    Start-Proc "engine" $python @("-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "$EnginePort") (Join-Path $root "engine") | Out-Null

    if (-not $SkipBots) {
        $bots = @("telegram_moderator", "telegram_config", "telegram_support")
        foreach ($bot in $bots) {
            if ($env:BOTS_DRY_RUN -eq "true") {
                Write-Host "• Бот $bot: BOTS_DRY_RUN=true (без токена не запускается)" -ForegroundColor DarkGray
                continue
            }
            Start-Proc "bot:$bot" $python @("-m", "bots.$bot.main") $root | Out-Null
        }
    }

    $npm = Get-Command npm -ErrorAction SilentlyContinue
    if ($npm) {
        Start-Proc "web" "cmd.exe" @("/c", "npm run dev -- --host 127.0.0.1 --port $WebPort") (Join-Path $root "web") | Out-Null
    }

    Start-Sleep -Seconds 3

    if (Get-Command $Cloudflared -ErrorAction SilentlyContinue) {
        Write-Host "▶ Туннели cloudflared (engine :$EnginePort и web :$WebPort)" -ForegroundColor Cyan
        Start-Proc "tunnel-engine" $Cloudflared @("tunnel", "--url", "http://127.0.0.1:$EnginePort", "--no-autoupdate") $root | Out-Null
        Start-Proc "tunnel-web" $Cloudflared @("tunnel", "--url", "http://127.0.0.1:$WebPort", "--no-autoupdate") $root | Out-Null
        Write-Host "Скопируйте https://*.trycloudflare.com из логов cloudflared: web — для лендинга/панели, engine — для API." -ForegroundColor Green
    } else {
        Write-Host "cloudflared не найден в PATH: сайт доступен локально http://127.0.0.1:$WebPort, API http://127.0.0.1:$EnginePort" -ForegroundColor Yellow
    }

    Write-Host "Всё запущено. Ctrl+C — остановить." -ForegroundColor Green
    while ($true) { Start-Sleep -Seconds 5 }
} finally {
    foreach ($p in $processes) {
        if ($p -and -not $p.HasExited) {
            try { Stop-Process -Id $p.Id -Force -ErrorAction SilentlyContinue } catch {}
        }
    }
}
