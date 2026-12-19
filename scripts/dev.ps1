param(
  [Parameter(Position = 0)]
  [ValidateSet("doctor", "setup", "up", "down", "migrate", "api", "ui", "sim-feed", "test", "test-cov", "lint", "typecheck", "check")]
  [string]$Command = "doctor"
)

$ErrorActionPreference = "Stop"
$RepoRoot = Resolve-Path (Join-Path $PSScriptRoot "..")
Set-Location $RepoRoot

$VenvPy = Join-Path $RepoRoot ".venv\Scripts\python.exe"
$VenvPip = Join-Path $RepoRoot ".venv\Scripts\pip.exe"
$VenvRuff = Join-Path $RepoRoot ".venv\Scripts\ruff.exe"
$VenvMypy = Join-Path $RepoRoot ".venv\Scripts\mypy.exe"
$FrontendDir = Join-Path $RepoRoot "frontend"

function Test-TcpPort([string]$HostName, [int]$Port) {
  try {
    $client = New-Object System.Net.Sockets.TcpClient
    $iar = $client.BeginConnect($HostName, $Port, $null, $null)
    $ok = $iar.AsyncWaitHandle.WaitOne(250, $false)
    if ($ok -and $client.Connected) {
      $client.EndConnect($iar)
      $client.Close()
      return $true
    }
    $client.Close()
    return $false
  } catch {
    return $false
  }
}

function Run-Checked([scriptblock]$Action, [string]$Label) {
  Write-Host ">>> $Label" -ForegroundColor Cyan
  & $Action
  if ($LASTEXITCODE -ne 0) {
    throw "$Label failed with exit code $LASTEXITCODE"
  }
}

switch ($Command) {
  "doctor" {
    $branch = (git rev-parse --abbrev-ref HEAD 2>$null)
    Write-Host "Trading-Bot Dev Doctor" -ForegroundColor Green
    Write-Host ("  Repo Root  : {0}" -f $RepoRoot)
    Write-Host ("  Git Branch : {0}" -f $branch)
    Write-Host ("  .venv Py   : {0}" -f ($(if (Test-Path $VenvPy) { & $VenvPy --version } else { "MISSING" })))
    Write-Host ("  ruff       : {0}" -f ($(if (Test-Path $VenvRuff) { & $VenvRuff --version } else { "MISSING" })))
    Write-Host ("  mypy       : {0}" -f ($(if (Test-Path $VenvMypy) { & $VenvMypy --version } else { "MISSING" })))
    Write-Host ("  Node       : {0}" -f ($(if (Get-Command node -ErrorAction SilentlyContinue) { & node --version } else { "MISSING" })))
    Write-Host ("  Docker     : {0}" -f ($(if (Get-Command docker -ErrorAction SilentlyContinue) { "available" } else { "MISSING" })))
    Write-Host ("  Postgres   : {0}" -f ($(if (Test-TcpPort "127.0.0.1" 5432) { "UP (127.0.0.1:5432)" } else { "DOWN" })))
    Write-Host ("  Redis      : {0}" -f ($(if (Test-TcpPort "127.0.0.1" 6379) { "UP (127.0.0.1:6379)" } else { "DOWN" })))
    $customSkills = (Get-ChildItem -Directory (Join-Path $RepoRoot ".agents\skills") -ErrorAction SilentlyContinue).Count
    Write-Host ("  WS Skills  : {0}" -f $customSkills)
    Write-Host ("  Hooks JSON : {0}" -f (Test-Path (Join-Path $RepoRoot ".agents\hooks.json")))
    Write-Host ("  MCP Plugin : {0}" -f (Test-Path (Join-Path $RepoRoot ".agents\plugins\tradingbot-mcp\server.py")))
    if (-not (Test-Path $VenvPy)) { exit 1 }
    exit 0
  }
  "setup" {
    if (-not (Test-Path $VenvPy)) {
      Run-Checked { python -m venv .venv } "Create .venv"
    }
    Run-Checked { & $VenvPip install -r requirements-dev.txt } "Install Python dev dependencies"
    Push-Location $FrontendDir
    try {
      Run-Checked { npm ci } "Install frontend dependencies"
    } finally {
      Pop-Location
    }
  }
  "up" {
    Run-Checked { docker compose up -d --wait } "Start Postgres 16 + Redis 7"
  }
  "down" {
    Run-Checked { docker compose down } "Stop Docker services (preserving volumes)"
  }
  "migrate" {
    $env:AUTO_MIGRATE = "true"
    Run-Checked {
      & $VenvPy -c "from app.config import Settings; from app.storage import PostgresHarnessStore; s = Settings.from_env(); store = PostgresHarnessStore(s.postgres_url); ok = store.apply_migrations(); store.close(); assert ok, 'Migration failed'; print('MIGRATE_OK')"
    } "Apply idempotent Phase 1 MVP schema"
  }
  "api" {
    $env:AUTO_MIGRATE = "true"
    Write-Host ">>> Starting FastAPI (--workers 1) on http://127.0.0.1:8000" -ForegroundColor Cyan
    & $VenvPy -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --workers 1
  }
  "ui" {
    Push-Location $FrontendDir
    try {
      Write-Host ">>> Starting Vite dev server on http://127.0.0.1:5173" -ForegroundColor Cyan
      npm run dev
    } finally {
      Pop-Location
    }
  }
  "sim-feed" {
    Run-Checked { & $VenvPy scripts/sim_feed.py --seed-minutes 90 --interval 0.25 } "Stream simulated live ticks"
  }
  "test" {
    Run-Checked { & $VenvPy -m pytest -q --strict-markers } "Run backend pytest suite"
  }
  "test-cov" {
    Run-Checked { & $VenvPy -m pytest -q --strict-markers --cov=app --cov-report=term-missing } "Run backend pytest with coverage"
  }
  "lint" {
    Run-Checked { & $VenvRuff check app tests scripts .agents/hooks .agents/plugins/tradingbot-mcp } "Ruff lint"
    Push-Location $FrontendDir
    try {
      Run-Checked { npm run lint } "ESLint frontend"
    } finally {
      Pop-Location
    }
  }
  "typecheck" {
    Write-Host ">>> mypy app (advisory)" -ForegroundColor Cyan
    & $VenvMypy app
    Push-Location $FrontendDir
    try {
      Run-Checked { npx tsc --noEmit } "TypeScript check"
    } finally {
      Pop-Location
    }
  }
  "check" {
    Run-Checked { & $VenvRuff check app tests scripts .agents/hooks .agents/plugins/tradingbot-mcp } "Ruff lint"
    Write-Host ">>> mypy app (advisory)" -ForegroundColor Cyan
    & $VenvMypy app
    Run-Checked { & $VenvPy -m pytest -q --strict-markers } "Pytest suite"
    Push-Location $FrontendDir
    try {
      Run-Checked { npm run lint } "ESLint frontend"
      Run-Checked { npm test } "Vitest frontend tests"
      Run-Checked { npx tsc --noEmit } "TypeScript check"
      Run-Checked { npm run build } "Vite production build"
    } finally {
      Pop-Location
    }
    Write-Host "ALL CHECKS PASSED" -ForegroundColor Green
  }
}
