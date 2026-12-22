# Trading-Bot — NSE Stage 1 MVP, Trading Harness & Operator Cockpit

> [!WARNING]
> **PAPER & SIMULATION MODE ONLY — LIVE TRADING HARD-DISABLED BY DEFAULT**
> Live broker execution ([`app/execution/broker_kite.py`](./app/execution/broker_kite.py)) is **hard-disabled by default** (`LIVE_TRADING_ENABLED=false`). Under the aligned Gated Two-Stage architecture ([`docs/README.md`](./docs/README.md)), live orders remain blocked until a candidate strategy clears all **4 simultaneous live-unlock locks** plus the automated **Promotion Proof Gate** (`>= 20` live shadow NSE sessions, `>= 50` round-trip trades across `>= 2` volatility regimes, `CPCV` median net Sharpe `>= 1.2` at `1.5×` slippage, `DSR >= 0.95`, `PBO < 0.20`, `0` hard risk breaches).

---

## 1. Current Status vs. Aligned Target Architecture

| Dimension | Current Implementation (`feat/phase1-completion`) | Aligned Gated Blueprint ([`docs/`](./docs/README.md)) |
|---|---|---|
| **Runtime & API** | PR-1..PR-7 complete: hardened FastAPI service ([`app/main.py`](./app/main.py), [`app/api/v1.py`](./app/api/v1.py)) with `/api/v1/{health,stream,markets,candles,auth,kill-switch,ticks}` plus `/api/v1/{harness,risk,live}/*`, 5-baseline Stage 1 benchmark routes (`POST /api/v1/harness/benchmark`, `GET /api/v1/harness/benchmark/latest`), DB-backed promotion proof hydration (`GET /api/v1/harness/promotions`), bearer auth + rate limits, deprecation headers on 8 legacy routes, and Kite v3 OAuth + Fernet-encrypted Redis session ([`app/kite_auth.py`](./app/kite_auth.py)) | **Stage 1 MVP**: Unified Event-Driven Harness (`BACKTEST`, `PAPER_LIVE` shadow, and 4-lock `LIVE` canary) built on deterministic `OHLCV` (`DecimalCandle`), `50–500 ms` simulated latency, and `ZerodhaNSECostModel`. **Stage 2**: L2 5-level `MODE_FULL` & 500-bot Arena |
| **NSE Sim, Harness, Risk & Validation** | Complete Stage 1 modules: [`app/sim/`](./app/sim/) (`Decimal` Apr-2025/2026 price-tiered tick grid, 12-phase late-2026 `SessionFSM` incl. CAS pilot & MWCB, `ZerodhaNSECostModel`), [`app/harness/`](./app/harness/) (`HarnessRunner`, dual-mode `SimulatedBroker`, 5 Stage 1 baselines, `benchmark.py`, `shadow.py`, `promotion.py`), [`app/risk/`](./app/risk/) (10-layer `RiskGovernor` + Hypothesis 10,000-draw zero-debt fuzz), [`app/validation/`](./app/validation/) (7-stage `CPCV`/`DSR`/`PBO`/`SPA`/MC gate), and [`app/execution/broker_kite.py`](./app/execution/broker_kite.py) (4-lock Mode 4 canary) | **Stage 2** adds `app/ml/`, `app/llm/`, `app/evolution/` (`PRISM-QD`), and L2 depth fill replay gated behind [`ADR-008`](./docs/09-database-schema-and-adr.md#adr-008--conditional-future-expansion-prism-qd-weeklyevent-llms-l2-overlay-ml-stage-2) |
| **Operator Cockpit UI** | Stage 1A–1C complete: 4-tab React 19 + Vite 6 + TypeScript + **KLineCharts v9 (Apache-2.0)** cockpit ([`frontend/`](./frontend/)) — **`Market Terminal`**, **`Harness & Benchmark`**, **`Risk & Floor`**, and **`Promotion & Canary`** — under the permanently pinned `TopSafetyRail` (`1.2s` Hold-to-Kill, live `N/4 locks open` readout, `1.2s` Hold-to-Confirm Arm/Disarm) ([`docs/10-operator-interface-spec.md`](./docs/10-operator-interface-spec.md)) | Stage 2 panels add PRISM-QD lineage/archive heatmaps and event-overlay telemetry once `ADR-008` clears |
| **Segment & Cadence** | Passive tick ingestion (`KiteTicker` watchdog), candle rollup (`1m`/`5m`/`15m`, `ADJUSTED`/`RAW`, DB+live merge), chunked Kite historical warmup (`scripts/backfill.py`), Mode 3 shadow runner (`scripts/run_shadow_session.py`), and 5-baseline benchmark (`scripts/run_stage1_benchmark.py`) | **Live `MIS` MVP** (`1×` cash-backed NSE cash equities, `5m–30m` horizons, **`36–54 bps` hurdle** at `3.0×` RT cost; `<= 20` SEBI mods/s cap, `<= 5 OPS` bot throttle). **`CNC`** benchmarked offline and gated in Stage 2 |
| **Model Stack** | Zero LLM on tick path (`₹0/mo` cloud LLM spend) | **Stage 1 MVP**: **`₹0/mo` cloud LLM spend**. **Stage 2 Conditional ([`ADR-008`](./docs/09-database-schema-and-adr.md#adr-008--conditional-future-expansion-prism-qd-weeklyevent-llms-l2-overlay-ml-stage-2))**: Weekly Tier-1 batch synthesis + fail-open event-driven Tier-2 overlay gated at `>= ₹15L–₹25L+` capital |
| **Risk & Zero-Debt** | Non-bypassable **10-Layer `RiskGovernor`** ([`app/risk/governor.py`](./app/risk/governor.py)), global kill-switch (`harness:killswitch:global`), staleness/circuit-lock tracking, `15:15 IST` OCO Cancel-Before-Flatten, `15:45 IST` `ADR-003` ephemeral tick purge, and hard-disabled 4-lock Mode 4 canary | Enforce `Cash >= 0` / `Equity >= 0` (`DEBT_INVARIANT`), Two-Bucket outer wealth floor, `-1.0%` daily / `-5.0%` HWM halts, Stage 1 canary (`1` pos, `₹25k–₹50k`, `₹500/d` loss limit) |
| **Persistence, CI & Tests** | Redis 7 + Postgres 16 ([`docker-compose.yml`](./docker-compose.yml)), idempotent **20-table MVP schema** ([`001_phase1_mvp.sql`](./storage/postgres/001_phase1_mvp.sql)) + Stage 2 DDL ([`002_stage2_prism_qd.sql`](./storage/postgres/002_stage2_prism_qd.sql)), pooled `PostgresHarnessStore`, **4-job GitHub Actions CI** (`backend-tests`, `code-quality`, `frontend-build`, `docker-smoke` in [`.github/workflows/ci.yml`](./.github/workflows/ci.yml)), **`127/127` backend tests passing (`0` skipped)** + **`8/8` frontend Vitest tests passing** | Add real NSE multi-year OHLCV backfill, run 5-baseline Stage 1 alpha benchmark on real data, and complete `>= 20` live shadow sessions |

---

## 2. Architecture & Research Approval Documentation (`docs/`)

| Document | Focus |
|---|---|
| [`docs/README.md`](./docs/README.md) | Master hub: 11-Deliverable Research Approval Sign-Off Gate, locked Decisions **D1–D6**, Gated Two-Stage diagram, Canonical Constants table, glossary, and backlog summary |
| [`docs/01-market-microstructure-kite-sebi.md`](./docs/01-market-microstructure-kite-sebi.md) | Kite Connect v3 tiers (`kiteconnect >= 5.2.2`, `10 OPS / 400 OPM / 5,000 orders/day`), SEBI CAS `<= 20` mods/s, `NSE/INSP/77559`, Pre-Open/CAS/`HOLIDAY_WEEKEND`, and 2026 fee/rounding math |
| [`docs/02-training-algorithm-prism-qd.md`](./docs/02-training-algorithm-prism-qd.md) | Stage 1 Tier-A OHLCV baseline validation (`WFE`, `CPCV`, `DSR`, `MinTRL`, `PBO`, `N_eff`, `SPA`) vs Stage 2 Conditional PRISM-QD (`MAP-Elites`/`CMA-MAE`) and L2/ML gating |
| [`docs/03-multi-model-architecture.md`](./docs/03-multi-model-architecture.md) | Stage 2 Conditional Multi-Model `ModelRouter` (`ADR-008`, `₹0` MVP spend), weekly Tier-1 batch synthesis, fail-open event-driven Tier-2 overlay, and Mumbai RTT/token economics |
| [`docs/04-trading-harness-simulator.md`](./docs/04-trading-harness-simulator.md) | Canonical `StrategyGenome` AST/DSL, `v1_ohlcv`/`v2_ohlcv_l2`, `ExecutionBroker`, `ZerodhaNSECostModel` (`exact`/`contract_note`), WAL crash recovery, OCO flatten, and ephemeral Mode 3 buffer |
| [`docs/05-risk-engine-capital-preservation.md`](./docs/05-risk-engine-capital-preservation.md) | Zero-Debt proof, Two-Bucket outer wealth floor (w/ optional `0.95*HWM` CPPI at `>= ₹10L`), account-wide `₹500` reserve, 10-layer `RiskGovernor`, `BrokerMarginMirror`, and Stage 1–4 Canary gates |
| [`docs/06-codebase-audit-and-roadmap.md`](./docs/06-codebase-audit-and-roadmap.md) | Line-verified audit of **9 P0** & **8 P1** bugs, Unified CI Matrix, target `app/` package layout (`app/execution/broker_kite.py`), and `Phase 0` → `Stage 1 (PR-1..PR-7)` → `Stage 2 (PR-8..PR-15)` backlog |
| [`docs/07-operations-runbook.md`](./docs/07-operations-runbook.md) | Lean `< ₹2,000/mo` `ap-south-1` VPS deployment, daily IST schedule (`06:00` OAuth -> `15:45` EOD purge), Dual-View `15s` reconciliation, 4-lock Canary arm/disarm, and hot Redis SLIs |
| [`docs/08-historical-data-licensing-and-tco.md`](./docs/08-historical-data-licensing-and-tco.md) | Side-by-side historical vendor comparison (Kite Connect vs TrueData vs GFDL vs DhanHQ/Upstox/Breeze vs NSE D&A), Kite ToS compliance boundary, and full TCO / tax-drag analysis |
| [`docs/09-database-schema-and-adr.md`](./docs/09-database-schema-and-adr.md) | `ADR-001` through `ADR-008`, audit of `storage/postgres/schema.sql`, and Phase 1 additive PostgreSQL DDL specification |
| [`docs/10-operator-interface-spec.md`](./docs/10-operator-interface-spec.md) | Single-operator dark cockpit architecture, SSE transport, Hold-to-Kill safety ergonomics, and `ADR-003` Kite ToS non-archival boundaries |

---

## 3. Quickstart: Local Run, Operator Cockpit, Stage 1 CLIs & Tests

### Prerequisites & Environment Setup

```bash
cp .env.example .env
python -m venv .venv
# Windows: .venv\Scripts\activate | Linux/macOS: source .venv/bin/activate
pip install -r requirements-dev.txt
```

### Start Redis 7 & PostgreSQL 16 (Docker Compose)

```bash
docker compose up -d --wait
```

### Build the Operator Cockpit SPA (`frontend/`)

```bash
cd frontend
npm ci
npm run build
cd ..
```

### Run FastAPI + Compiled Cockpit (`127.0.0.1:8000`)

```bash
# Optional: set AUTO_MIGRATE=true to apply idempotent MVP schema on startup
AUTO_MIGRATE=true uvicorn app.main:app --host 127.0.0.1 --port 8000 --workers 1
```

Key endpoints (all 8 legacy routes remain available with deprecation headers):
- `GET http://127.0.0.1:8000/` — 4-tab Operator Cockpit (`KLineCharts` v9 SPA)
- `GET http://127.0.0.1:8000/api/v1/health` — service, Redis, Postgres pool stats, and secret-free `kite_session` status
- `GET http://127.0.0.1:8000/api/v1/stream` — live SSE (`snapshot`, `tick`, `killswitch`, `15s` `heartbeat`)
- `GET http://127.0.0.1:8000/api/v1/markets/{symbol}` & `GET /api/v1/candles/{symbol}?timeframe=5m`
- `GET http://127.0.0.1:8000/api/v1/auth/login` & `/api/v1/auth/callback`
- `GET/POST http://127.0.0.1:8000/api/v1/kill-switch` · `POST /api/v1/ticks`
- `/api/v1/harness/*` — baselines, runs (`start`/`stop`/portfolio/trades), 5-baseline Stage 1 benchmark (`POST /benchmark`, `GET /benchmark/latest`), and promotion proofs (`POST /promote`, `GET /promotions`)
- `/api/v1/risk/*` — live risk limits/state snapshot and severity-filtered `risk_events` audit
- `/api/v1/live/*` — 4-lock canary status readout, reconciliation view, and authenticated Arm/Disarm controls

### Stage 1 Operational CLIs

```bash
# 1) Historical data, /instruments sync & chunked Kite warmup (<= 3 req/s)
python scripts/backfill.py sync-instruments
python scripts/backfill.py load-ohlcv --file path/to/ohlcv.csv --timeframe 5m
python scripts/backfill.py fetch-warmup --symbols RELIANCE,HDFCBANK --days 30 --interval 5minute

# 2) Stage 1 5-baseline OHLCV alpha benchmark + 7-stage validation gate
python scripts/run_stage1_benchmark.py --source synthetic --sessions 35 --symbols RELIANCE,HDFCBANK
python scripts/run_stage1_benchmark.py --source postgres --products MIS,CNC --timeframe 5m --start-date 2025-01-01 --end-date 2026-12-01 --json-out benchmark.json
python scripts/run_stage1_benchmark.py --source csv --csv-file path/to/ohlcv.csv --products MIS

# 3) Mode 3 live shadow session orchestrator (ephemeral ticks, 15:15 IST flatten, 15:45 IST purge)
python scripts/run_shadow_session.py --mock-feed --ticks 25 --genome vwap_reversion
python scripts/run_shadow_session.py --live-kite --sync-instruments --warmup-days 5 --restore-checkpoint

# Optional off-hours multi-symbol dev feed
python scripts/sim_feed.py --seed-minutes 90 --interval 0.25
```

### Run Regression, Lint, Typecheck & Frontend Tests

```bash
# Backend (requires Docker Postgres 16 and Redis 7 running)
APP_ENV=test POSTGRES_URL=postgresql://tradingbot:tradingbot@127.0.0.1:5432/tradingbot \
  REDIS_URL=redis://127.0.0.1:6379/0 ALLOW_MOCK_AUTH=false \
  pytest -q --strict-markers

# Code quality
ruff check app tests scripts .agents/hooks .agents/plugins/tradingbot-mcp
mypy app

# Frontend
cd frontend && npm run lint && npm test && npx tsc --noEmit && npm run build && npm audit --audit-level=high
```

Expected results on `feat/phase1-completion`: **`127 passed, 0 skipped`** backend tests and **`8 passed`** frontend Vitest tests.

---

## 4. Repository Layout

```text
Trading-bot/
├── .github/workflows/ci.yml     # 4-job CI (backend-tests, code-quality, frontend-build, docker-smoke)
├── app/
│   ├── main.py                  # FastAPI lifespan, SPA static mount, legacy routes & middleware
│   ├── config.py                # pydantic-settings Settings.from_env()
│   ├── models.py                # Tick, TickIngest, MarketState, Candle Pydantic models
│   ├── adapters.py              # KiteMarketDataAdapter (token sub, UTC, MODE_FULL) & MockZerodhaAdapter
│   ├── kite_auth.py             # KiteAuthClient (official v3 login_url, Fernet session encryption)
│   ├── state_manager.py         # Thread-safe MarketStateManager (injected clock, circuit locks)
│   ├── candle_engine.py         # 1m / 5m / 15m CandleAggregator (delta volume, IST buckets)
│   ├── service.py               # MarketDataService (shared ingress, SSE pub/sub, kill-switch flag)
│   ├── storage.py               # RedisStateStore, PostgresCandleStore & pooled PostgresHarnessStore
│   ├── time_utils.py            # IST/UTC normalization & 06:00 IST Kite flush TTL helpers
│   ├── api/                     # Versioned /api/v1 router, error envelopes & bearer auth/rate limit
│   ├── execution/               # 4-lock KiteLiveBroker (hard-disabled by default)
│   ├── harness/                 # HarnessRunner, baselines, benchmark, feeds, genome, ledger, promotion, shadow
│   ├── risk/                    # 10-layer RiskGovernor, HardRiskLimits & KillSwitchController
│   ├── routes/                  # harness_routes.py, risk_routes.py & live_routes.py
│   ├── sim/                     # PR-4 NSE engine: tick_size.py, session_fsm.py, costs.py, broker_sim.py
│   └── validation/              # 7-stage statistical validation: cv.py, stats.py, stress.py
├── frontend/                    # React 19 + Vite 6 + TypeScript + KLineCharts v9 Operator Cockpit (4 tabs)
├── docs/                        # 11-file Architecture, Licensing, ADR, Schema, Ops & UI Spec
├── scripts/
│   ├── backfill.py              # /instruments sync, OHLCV/CA/universe/holiday loaders & chunked Kite warmup
│   ├── run_stage1_benchmark.py  # 5-baseline Stage 1 benchmark + 7-stage validation gate CLI
│   ├── run_shadow_session.py    # Mode 3 ephemeral live-tick shadow runner (--mock-feed / --live-kite)
│   └── sim_feed.py              # 90m OHLCV Postgres seeder + 10-symbol quantized tick streamer
├── storage/postgres/
│   ├── 001_phase1_mvp.sql       # Idempotent 20-table Phase 1 MVP schema & migration
│   ├── 002_stage2_prism_qd.sql  # Conditional Stage 2 tables (llm_decisions, generation_lineage)
│   └── schema.sql               # Canonical fresh-DB MVP schema
├── tests/                       # 127 tests (API v1, sim, harness, benchmark, risk fuzz, validation, shadow, live gate)
├── docker-compose.yml           # Redis 7 + PostgreSQL 16 (+ optional app profile)
├── Dockerfile & start.sh        # Non-root container (tzdata + healthcheck) & local launch script
├── pyproject.toml, requirements.txt & requirements-dev.txt
└── AGENTS.md                    # Git sync, atomic rollback commits & worktree rules
```
