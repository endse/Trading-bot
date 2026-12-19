---
name: tradingbot-dev-workflow
description: >-
  Guides local development, Docker Compose Postgres/Redis setup, database migrations,
  FastAPI single-worker execution, simulated live tick streaming, Vite Cockpit dev server,
  and full backend/frontend verification checks in Trading-bot. Use when bootstrapping the
  environment, starting services, running tests, linting, typechecking, or debugging local setup.
---

# Trading-Bot Local Development Workflow

Use this runbook for reliable Windows PowerShell 5.1 and Linux/CI development loops.

## 1. Prerequisites & Environment Doctor

On Windows PowerShell 5.1:
```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\dev.ps1 doctor
```
Checks `.venv\Scripts\python.exe`, `ruff`, `mypy`, Docker Postgres (`127.0.0.1:5432`), Redis (`127.0.0.1:6379`), Node/npm, and current Git branch.

## 2. Bootstrap Dependencies

```powershell
# Python runtime + dev tooling (ruff, mypy, pytest-cov)
.\.venv\Scripts\pip.exe install -r requirements-dev.txt

# Frontend Cockpit dependencies
cd frontend; npm ci; cd ..
```
Or run: `.\scripts\dev.ps1 setup`.

## 3. Start Infrastructure (Postgres 16 + Redis 7)

```powershell
docker compose up -d --wait
```
- Verify health: `docker ps --format "table {{.Names}}\t{{.Status}}\t{{.Ports}}"`
- Apply idempotent Phase 1 MVP schema (`storage/postgres/001_phase1_mvp.sql`):
  `powershell -ExecutionPolicy Bypass -File .\scripts\dev.ps1 migrate`
  (or start API with `AUTO_MIGRATE=true`).

## 4. Run Services Locally

- **FastAPI + Compiled Cockpit (`127.0.0.1:8000`, strictly `--workers 1`)**:
  ```powershell
  powershell -ExecutionPolicy Bypass -File .\scripts\dev.ps1 api
  ```
- **Simulated 10-Symbol Multi-Stock Live Feed (off-hours/dev)**:
  ```powershell
  .\.venv\Scripts\python.exe scripts/sim_feed.py --seed-minutes 90 --interval 0.25
  ```
- **Operator Cockpit Vite Dev Server (`127.0.0.1:5173`, proxies `/api` to `:8000`)**:
  ```powershell
  powershell -ExecutionPolicy Bypass -File .\scripts\dev.ps1 ui
  ```
- Linux/sandbox startup remains in `.agents/environment.json` and `start.sh`.

## 5. Verification Gates

Run the complete local CI-equivalent suite before committing:
```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\dev.ps1 check
```
Individual commands:
```powershell
# Backend lint, typecheck & tests (expect 0 skipped with Docker Postgres/Redis up)
.\.venv\Scripts\ruff.exe check app tests scripts .agents/hooks .agents/plugins/tradingbot-mcp
.\.venv\Scripts\mypy.exe app
.\.venv\Scripts\python.exe -m pytest -q --strict-markers

# Frontend lint, unit tests, typecheck, production build & audit
cd frontend
npm run lint
npm test
npx tsc --noEmit
npm run build
npm audit --audit-level=high
```

## 6. Key Endpoints & Diagnostics
- `GET http://127.0.0.1:8000/` — KLineCharts v9 Operator Cockpit
- `GET http://127.0.0.1:8000/api/v1/health` — Postgres/Redis pool & secret-free `kite_session`
- `GET http://127.0.0.1:8000/api/v1/stream` — SSE stream (`snapshot`, `tick`, `killswitch`, `heartbeat`)
- Read-only MCP plugin `.agents/plugins/tradingbot-mcp/` exposes `pg_schema_overview`, `pg_readonly_query`, `redis_inspect` (Kite-redacted), `nse_session_status`, and `tradingbot_health`.
