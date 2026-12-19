# Trading-Bot — NSE Market-Data Foundation, PR-4 Simulator & Operator Cockpit

> [!WARNING]
> **PAPER & SIMULATION MODE ONLY — LIVE TRADING HARD-DISABLED BY DEFAULT**
> The current codebase contains **zero live order-placement code**. Under the aligned Gated Two-Stage architecture ([`docs/README.md`](./docs/README.md)), live broker execution (`app/execution/broker_kite.py`) remains hard-disabled until Stage 1 completes and a candidate strategy clears all **4 simultaneous live-unlock locks** plus the automated **Promotion Proof Gate** (`>= 20` live shadow NSE sessions, `>= 50` round-trip trades across `>= 2` volatility regimes, `CPCV` median net Sharpe `>= 1.2` at `1.5×` slippage, `DSR >= 0.95`, `PBO < 0.20`, `0` hard risk breaches).

---

## 1. Current Status vs. Aligned Target Architecture

| Dimension | Current Implementation (`HEAD`) | Aligned Gated Blueprint ([`docs/`](./docs/README.md)) |
|---|---|---|
| **Runtime & API** | Hardened FastAPI service ([`app/main.py`](./app/main.py), [`app/api/v1.py`](./app/api/v1.py)) with `/api/v1/*` envelopes, bearer auth + rate limits, deprecation headers on 8 legacy routes, SSE stream (`GET /api/v1/stream`), kill-switch API, and Kite v3 OAuth + Fernet-encrypted Redis session ([`app/kite_auth.py`](./app/kite_auth.py)) | **Stage 1 MVP**: Unified Event-Driven Harness (`BACKTEST`, `PAPER_LIVE` shadow, and 4-lock `LIVE` canary) built on deterministic `OHLCV` (`DecimalCandle`), `50–500 ms` simulated latency, and `ZerodhaNSECostModel`. **Stage 2**: L2 5-level `MODE_FULL` & 500-bot Arena |
| **NSE Sim & Costs (PR-4)** | Implemented in [`app/sim/`](./app/sim/): exact `Decimal` Apr-2025/2026 price-tiered tick grid ([`tick_size.py`](./app/sim/tick_size.py)), 12-phase late-2026 `SessionFSM` incl. Aug 3–Dec 4 CAS pilot replay & MWCB halts ([`session_fsm.py`](./app/sim/session_fsm.py)), and `ZerodhaNSECostModel` (`exact`/`contract_note`, `reconcile_same_day_cnc`, Budget 2026 F&O STT) ([`costs.py`](./app/sim/costs.py)) | **PR-5** adds `app/harness/*` + dual-mode `SimulatedBroker`; **PR-6** adds 10-layer `RiskGovernor` & CPCV/DSR/PBO suite; **PR-7** adds Mode 3 shadow & 4-lock `KiteLiveBroker` |
| **Operator Cockpit UI** | Static React + Vite + TypeScript SPA ([`frontend/`](./frontend/)) powered by **KLineCharts v9 (Apache-2.0)** with built-in indicators (`EMA`, `BOLL`, `VOL`, `RSI`, `MACD`), drawing tools, IST crosshair, `Kite: <user_id>` connected badge, 1.2s Hold-to-Kill, and `scripts/sim_feed.py` 10-symbol live dev feed ([`docs/10-operator-interface-spec.md`](./docs/10-operator-interface-spec.md)) | Stage 1B–1C tabs add Two-Bucket Floor & Risk Event Audit, Promotion Scorecard, and 4-Lock Canary Arm/Disarm |
| **Segment & Cadence** | Passive tick ingestion, candle rollup (`1m`/`5m`/`15m`, `ADJUSTED`/`RAW`, DB+live merge), and NSE session/cost simulation | **Live `MIS` MVP** (`1×` cash-backed NSE cash equities, `5m–30m` horizons, **`36–54 bps` hurdle** at `3.0×` RT cost; `<= 20` SEBI mods/s cap, `<= 5 OPS` bot throttle). **`CNC`** benchmarked offline and gated in Stage 2 |
| **Model Stack** | Zero LLM on tick path | **Stage 1 MVP**: **`₹0/mo` cloud LLM spend**. **Stage 2 Conditional ([`ADR-008`](./docs/09-database-schema-and-adr.md#adr-008--conditional-future-expansion-prism-qd-weeklyevent-llms-l2-overlay-ml-stage-2))**: Weekly Tier-1 batch synthesis + fail-open event-driven Tier-2 overlay gated at `>= ₹15L–₹25L+` capital |
| **Risk & Zero-Debt** | Global kill-switch (`harness:killswitch:global`), staleness/circuit-lock tracking, and hard-disabled Mode 4 | Non-bypassable **10-Layer `RiskGovernor`**: `Cash >= 0` / `Equity >= 0` (`DEBT_INVARIANT`), Two-Bucket outer wealth floor, `-1.0%` daily / `-5.0%` HWM halts, Stage 1 canary (`1` pos, `₹25k–₹50k`, `₹500/d` loss limit), `15:15 IST` OCO Cancel-Before-Flatten |
| **Persistence, CI & Tests** | Redis 7 + Postgres 16 ([`docker-compose.yml`](./docker-compose.yml)), idempotent **20-table MVP schema** ([`001_phase1_mvp.sql`](./storage/postgres/001_phase1_mvp.sql)) + Stage 2 DDL ([`002_stage2_prism_qd.sql`](./storage/postgres/002_stage2_prism_qd.sql)), pooled `PostgresHarnessStore`, GitHub Actions CI ([`.github/workflows/ci.yml`](./.github/workflows/ci.yml)), and **`69/69 tests passing`** (`pytest -q`, 0 skipped with live Docker DB/Redis) | PR-5..PR-7 add full harness telemetry, `Hypothesis` 10,000-draw zero-debt fuzz, anti-overfitting null gate, and Kite sandbox integration smoke tests |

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

## 3. Quickstart: Local Run, Operator Cockpit, Simulated Feed & Tests

### Prerequisites & Environment Setup

```bash
cp .env.example .env
python -m venv .venv
# Windows: .venv\Scripts\activate | Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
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
- `GET http://127.0.0.1:8000/` — Operator Cockpit (`KLineCharts` v9 SPA)
- `GET http://127.0.0.1:8000/api/v1/health` — service, Redis, Postgres pool stats, and secret-free `kite_session` status
- `GET http://127.0.0.1:8000/api/v1/stream` — live SSE (`snapshot`, `tick`, `killswitch`, `15s` `heartbeat`)
- `GET http://127.0.0.1:8000/api/v1/markets/{symbol}` & `GET /api/v1/candles/{symbol}?timeframe=5m`
- `GET http://127.0.0.1:8000/api/v1/auth/login` & `/api/v1/auth/callback`
- `GET/POST http://127.0.0.1:8000/api/v1/kill-switch` · `POST /api/v1/ticks`

### Optional: Stream Simulated Multi-Symbol Live Ticks (Off-Hours / Dev)

```bash
python scripts/sim_feed.py --seed-minutes 90 --interval 0.25
```

### Run Regression & Live Integration Tests

```bash
pytest -q --strict-markers
```

With Docker Postgres 16 and Redis 7 running, expected result on `HEAD`: **`69 passed, 0 skipped`**.

---

## 4. Repository Layout

```text
Trading-bot/
├── .github/workflows/ci.yml     # 3-job CI (Postgres/Redis pytest, frontend build/audit, Docker smoke)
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
│   └── sim/                     # PR-4 NSE engine: tick_size.py, session_fsm.py, costs.py
├── frontend/                    # React + Vite + TypeScript + KLineCharts v9 Operator Cockpit
├── docs/                        # 11-file Architecture, Licensing, ADR, Schema, Ops & UI Spec
├── scripts/
│   ├── backfill.py              # Day 1 sample history stub (PR-3 vendor/session loader target)
│   └── sim_feed.py              # 90m OHLCV Postgres seeder + 10-symbol quantized tick streamer
├── storage/postgres/
│   ├── 001_phase1_mvp.sql       # Idempotent 20-table Phase 1 MVP schema & migration
│   ├── 002_stage2_prism_qd.sql  # Conditional Stage 2 tables (llm_decisions, generation_lineage)
│   └── schema.sql               # Canonical fresh-DB MVP schema
├── tests/                       # 69 tests (API v1, live DB/Redis, market data, sim/costs, storage, SSE/UI)
├── docker-compose.yml           # Redis 7 + PostgreSQL 16 (+ optional app profile)
├── Dockerfile & start.sh        # Non-root container (tzdata + healthcheck) & local launch script
├── pyproject.toml & requirements.txt
└── AGENTS.md                    # Git sync, atomic rollback commits & worktree rules
```
