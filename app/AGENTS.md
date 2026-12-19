---
description: Backend architecture, concurrency, risk, security, and verification rules for app/.
---

# Backend Rules (`app/`)

## 1. Concurrency & Thread Ownership
- **WebSocket / Twisted thread (`KiteTicker`)**: Strictly non-blocking; enqueue immutable raw events onto a bounded `queue.Queue`. Never perform DB writes or heavy compute inside `_on_ticks`.
- **Single-worker harness (`--workers 1`)**: `HarnessRunner` processes events deterministically in order through `FeatureEngine`, `Policy`, `RiskGovernor`, `PortfolioLedger`, and `ExecutionBroker`. Persist telemetry off the hot tick path via pooled `PostgresHarnessStore` (`psycopg_pool.ConnectionPool`).
- **FastAPI routes**: Use `async def` for non-blocking I/O or offload blocking DB/compute calls via `run_in_threadpool`.

## 2. API v1 Contracts & Security Boundaries
- Wrap all `/api/v1/*` responses in `APIResponse` / `APIMeta` / `APIAppError` (`app/api/schemas.py`). Preserve deprecation headers on legacy routes.
- Protect mutating and diagnostic endpoints (`POST /api/v1/ticks`, `/api/v1/kill-switch`, `/api/v1/harness/*`, `/api/v1/risk/*`, `/api/v1/live/*`) with timing-safe `hmac.compare_digest` bearer auth (`HARNESS_ADMIN_TOKEN` via `app/api/security.py`).
- **Zero secret leakage**: Never return, log, or serialize `KITE_API_SECRET`, `access_token`, or raw `Fernet` ciphertext from `kite:session:active` in HTTP responses, SSE events, or logs. Use `public_session_summary()`.

## 3. Domain Invariants (Sim, Risk, Harness, Execution)
- `HardRiskLimits` (`app/risk/limits.py`) is immutable and server-owned; `StrategyGenome` overrides passed to `effective_for_genome()` may ONLY tighten caps, never widen them.
- `SessionFSM` (`app/sim/session_fsm.py`) owns all 12 late-2026 NSE session phases including Aug 3–Dec 4 2026 CAS pilot replay, MWCB halts, and `15:15 IST` MIS flatten.
- `ZerodhaNSECostModel` (`app/sim/costs.py`) uses exact `Decimal` math supporting both `"exact"` and `"contract_note"` rounding plus `reconcile_same_day_cnc`.
- Editing `app/execution/broker_kite.py`, `app/risk/limits.py`, `app/risk/governor.py`, or `app/risk/kill_switch.py` requires explicit user review and full safety/fuzz test verification.

## 4. Required Backend Verification Gate
Before committing changes under `app/`:
```powershell
.\.venv\Scripts\ruff.exe check app tests scripts
.\.venv\Scripts\python.exe -m pytest -q --strict-markers
```
- Target: **0 lint errors, 100% tests passing, 0 skipped** with Docker Postgres 16 and Redis 7 healthy.
- Changes touching `app/sim/`, `app/risk/`, or `app/harness/ledger.py` must also keep the `Hypothesis` zero-debt fuzz tests green.
