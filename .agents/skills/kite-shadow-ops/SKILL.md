---
name: kite-shadow-ops
description: >-
  Guides Kite Connect v3 OAuth/Fernet Redis session operations, sandbox.kite.trade
  dry-runs, Mode 3 ephemeral live-tick shadow sessions with 15:45 IST EOD purge,
  Dual-View 15s reconciliation, session soak tests, Docker non-root deployment,
  and ap-south-1 VPS runbook tasks. Use when working on app/kite_auth.py,
  app/adapters.py, app/harness/shadow.py, Dockerfile, docker-compose.yml,
  or operational troubleshooting.
---

# Mode 3 Shadow, Kite Auth & Production Ops Runbook

References: `docs/01-market-microstructure-kite-sebi.md`, `docs/07-operations-runbook.md`.

## 1. Daily Kite v3 OAuth & Fernet Redis Session (`app/kite_auth.py`)
- Kite Connect v3 tokens flush daily around `06:00 IST`; store encrypted session only at Redis key `kite:session:active` using `Fernet(KITE_SESSION_ENC_KEY)` with TTL expiring before next `05:55 IST`.
- Check `kite_session_enc_key_is_ephemeral` — always set a persistent `KITE_SESSION_ENC_KEY` in `.env` so restarts preserve login sessions.
- Never return `api_secret` or `access_token` in HTTP/SSE responses; expose only `public_session_summary()` (`connected`, `user_id`, `mode`, `ttl_seconds`).
- Gate mock auth explicitly via `ALLOW_MOCK_AUTH` (always `false` in production/CI).

## 2. Kite WebSocket & Sandbox Dry-Run (`app/adapters.py`, `app/execution/broker_kite.py`)
- Subscribe strictly with integer `instrument_token` lists (never symbol strings) and set `MODE_FULL`.
- Keep `_on_ticks` / `on_order_update` strictly non-blocking (bounded `queue.Queue` handoff off the Twisted reactor thread).
- Sandbox endpoints differ from production:
  - REST: `https://sandbox.kite.trade` (`/oms` prefix)
  - WebSocket: `wss://ws-sandbox.kite.trade` (`&user_id=<id>`)
- Enforce collared `LIMIT` orders with explicit `market_protection` (`kiteconnect >= 5.2.2`, Apr 2026 compliance).

## 3. Mode 3 Ephemeral Shadow & Dual-View Reconciliation (`app/harness/shadow.py`)
- Daily IST schedule:
  - `06:00–08:30 IST`: OAuth refresh & `/instruments` sync
  - `09:00–09:15 IST`: Pre-Open split phases
  - `09:15–15:05 IST`: Continuous `MIS` active trading (`<= 5 OPS` throttle)
  - `15:15 IST`: OCO Cancel-Before-Flatten all intraday `MIS` exposure
  - `15:45 IST`: **EOD raw-tick ring buffer purge (`ADR-003`)** & WAL checkpoint flush
- Dual-View `15s` reconciliation (`BrokerMarginMirror`): trigger `HARD_HALT` on post-grace (`3–5s`) mismatch (`1`-share or `> ₹50`).

## 4. Docker & Lean `< ₹2,000/mo` `ap-south-1` VPS Hygiene
- Keep container non-root (`os.geteuid() != 0`), `tzdata` installed (`ZoneInfo("Asia/Kolkata")`), `.dockerignore` excluding `.env`/`.git`/`.venv`, and `docker-compose.yml` DB/Redis bound to `127.0.0.1`.
- Never run `docker compose down -v` without explicit user approval (destroys persistent Redis/Postgres volumes).

## 5. Verification Commands
```powershell
# Adapter watchdog, session soak, and live-gate dry-run tests
.\.venv\Scripts\python.exe -m pytest tests/test_adapters_watchdog.py tests/test_session_soak.py tests/test_live_gate.py -v

# Docker non-root & tzdata smoke check
docker build -t tradingbot:local .
docker run --rm tradingbot:local python -c "import os; from zoneinfo import ZoneInfo; import app.main, app.sim; assert os.geteuid() != 0; assert ZoneInfo('Asia/Kolkata') is not None; print('DOCKER_SMOKE_OK')"
```
Use MCP tool `tradingbot_health` and `redis_inspect` (note `kite:session:active` is always redacted to existence + TTL).
