# Trading-Bot — NSE Market-Data Foundation & Research Approval Blueprint

> [!WARNING]
> **DOCS-ONLY RESEARCH APPROVAL & PAPER MODE — LIVE TRADING HARD-DISABLED BY DEFAULT**
> The current codebase contains **zero live order-placement code**. Under the aligned Gated Two-Stage architecture ([`docs/README.md`](./docs/README.md)), live broker execution (`app/execution/broker_kite.py`) remains hard-disabled until Phase 1–Stage 1 completes and a candidate strategy clears all **4 simultaneous live-unlock locks** plus the automated **Promotion Proof Gate** (`>= 20` live shadow NSE sessions, `>= 50` round-trip trades across `>= 2` volatility regimes, `CPCV` median net Sharpe `>= 1.2` at `1.5×` slippage, `DSR >= 0.95`, `PBO < 0.20`, `0` hard risk breaches).

---

## 1. Current Status vs. Aligned Target Architecture

| Dimension | Current Implementation (`HEAD`) | Aligned Gated Blueprint ([`docs/`](./docs/README.md)) |
|---|---|---|
| **Runtime Scope** | Day 1 FastAPI market-data PoC ([`app/main.py`](./app/main.py)) exposing 8 REST routes for 10 NIFTY large-caps ([`app/config.py`](./app/config.py)), `1m`/`5m`/`15m` candles ([`app/candle_engine.py`](./app/candle_engine.py)), and Kite OAuth/WebSocket stubs ([`app/adapters.py`](./app/adapters.py), [`app/kite_auth.py`](./app/kite_auth.py)) | **Stage 1 MVP**: Unified Event-Driven Harness (`BACKTEST`, `PAPER_LIVE` shadow, and 4-lock `LIVE` canary) built on deterministic `OHLCV` (`DecimalCandle`), `50–500 ms` simulated latency, and `ZerodhaNSECostModel` (`exact` / `contract_note`). **Stage 2**: L2 5-level `MODE_FULL` & 500-bot Arena |
| **Segment & Cadence** | Passive tick ingestion & candle rollup | **Live `MIS` MVP** (`1×` cash-backed NSE cash equities, `5m–30m` horizons, **`36–54 bps` hurdle** at `3.0×` RT cost; `<= 20` SEBI mods/s cap, `<= 5 OPS` bot throttle). **`CNC`** benchmarked offline and gated in Stage 2 (DDPI, `kite.holdings()`, GTT stops, `T-1` ex-date flatten) |
| **Training & AI** | Not yet implemented (Day 1 dummy [`scripts/backfill.py`](./scripts/backfill.py)) | **Stage 1 MVP**: Deterministic OHLCV baselines validated by walk-forward `WFE >= 0.50`, `CPCV`, `DSR >= 0.95`, `PBO < 0.20`, `MinTRL`, `N_eff >= 1`, and Hansen `SPA`. **Stage 2 Conditional**: PRISM-QD (`MAP-Elites`/`CMA-MAE`) + calibrated LightGBM/ONNX overlays |
| **Model Stack** | Not yet implemented | **Stage 1 MVP**: **`₹0/mo` cloud LLM spend** (zero always-on LLM polling on `< ₹2,000/mo` `ap-south-1` VPS). **Stage 2 Conditional ([`ADR-008`](./docs/09-database-schema-and-adr.md#adr-008--conditional-future-expansion-prism-qd-weeklyevent-llms-l2-overlay-ml-stage-2))**: Weekly Tier-1 batch synthesis + fail-open event-driven Tier-2 overlay gated at `>= ₹15L–₹25L+` capital |
| **Risk & Zero-Debt** | Stale/disconnected feed status only ([`app/state_manager.py`](./app/state_manager.py)) | Non-bypassable **10-Layer `RiskGovernor`**: `Cash >= 0` / `Equity >= 0` (`DEBT_INVARIANT`), Two-Bucket outer wealth floor (post-tax 30% T-Bill drag; optional `0.95 * HWM` CPPI at `>= ₹10L`), `-1.0%` daily / `-5.0%` HWM halts, Stage 1 canary (`1` pos, `₹25k–₹50k`, `₹500/d` loss limit), `15:15 IST` OCO Cancel-Before-Flatten |
| **Persistence & Tests** | Redis 7 + Postgres 16 ([`docker-compose.yml`](./docker-compose.yml)), **17-table [`schema.sql`](./storage/postgres/schema.sql)** (untouched until Research Approval sign-off), **10/10 tests passing** (`pytest -q`) | Phase 1 resolves all **9 P0 & 8 P1** Day 1 defects (cumulative volume bug, `tzdata` Windows crash, token WS subscription, UTC timestamps, clock injection, `.env` overwrite/loading, `/auth/callback` test seam, `kiteconnect >= 5.2.2`, additive schema from [`docs/09`](./docs/09-database-schema-and-adr.md)) with zero regression |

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

---

## 3. Quickstart: Local Run, Docker Compose & Tests

### Prerequisites & Environment Setup

```bash
cp .env.example .env
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### Start Redis & PostgreSQL (Docker Compose)

```bash
docker compose up -d
# Verify services defined in docker-compose.yml
docker compose exec -T postgres pg_isready -U tradingbot -d tradingbot
docker compose exec -T redis redis-cli ping
```

### Run the Day 1 Market-Data FastAPI Service

```bash
uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

Or use [`start.sh`](./start.sh). Available Day 1 endpoints:

- `GET http://localhost:8000/health` — service, Redis, and PostgreSQL status
- `GET http://localhost:8000/market/RELIANCE` — latest normalized `MarketState`
- `GET http://localhost:8000/candles/RELIANCE?timeframe=5m` — in-memory `1m`/`5m`/`15m` candles
- `GET http://localhost:8000/status/data` and `GET http://localhost:8000/status/instruments`
- `GET http://localhost:8000/auth/login` and `GET http://localhost:8000/auth/callback?request_token=...`
- `POST http://localhost:8000/tick` — ingest a normalized `Tick` payload

### Run Regression Tests

```bash
pytest -q
```

Expected output on current `HEAD`: `10 passed`.

---

## 4. Repository Layout

```text
Trading-bot/
├── app/                         # Day 1 FastAPI & market-data modules (Phase 1–5 targets live under app/)
│   ├── main.py                  # FastAPI app + 8 Day 1 routes
│   ├── config.py                # Static Settings dataclass (10 NSE large-caps)
│   ├── models.py                # Tick, MarketState, Candle Pydantic models
│   ├── adapters.py              # KiteMarketDataAdapter & MockZerodhaAdapter
│   ├── kite_auth.py             # KiteAuthClient OAuth helper
│   ├── state_manager.py         # Thread-safe MarketStateManager
│   ├── candle_engine.py         # 1m / 5m / 15m CandleAggregator
│   ├── service.py               # MarketDataService (to be wired in Phase 1)
│   └── storage.py               # RedisStateStore & PostgresCandleStore
├── docs/                        # 10-file Architecture, Licensing, ADR, Schema & Ops Blueprint (`README` + `01`–`09`)
├── scripts/backfill.py          # Day 1 sample history stub (to become authorized vendor/bounded session loader in Phase 1)
├── storage/postgres/schema.sql  # 17 idempotent tables (6 Day 1 + 11 PRISM-QD/Harness/Risk)
├── tests/                       # 10 regression tests (test_market_data.py, test_storage.py)
├── docker-compose.yml           # Redis 7 + PostgreSQL 16 local stack
├── Dockerfile & start.sh        # Container & local launch helpers
├── pyproject.toml & requirements.txt
└── AGENTS.md                    # Git workflow, branch sync & worktree rules
```
