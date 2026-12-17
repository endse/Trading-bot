# Trading-Bot — NSE Market-Data Foundation & PRISM-QD Capital-Preservation Blueprint

> [!WARNING]
> **PAPER & RESEARCH MODE ONLY — LIVE TRADING HARD-DISABLED BY DEFAULT**
> The current codebase contains **zero live order-placement code**. Under the aligned target architecture, live broker execution (`app/sim/broker_kite.py`) remains hard-disabled until **Phase 5** is implemented and a candidate strategy clears all **4 simultaneous live-unlock locks** plus the automated **Promotion Proof Gate** (`>= 15–20` live shadow NSE sessions, `>= 50` round-trip trades across `>= 2` volatility regimes, OOS `DSR >= 0.95`, `PBO < 0.20`, `0` hard risk breaches).

---

## 1. Current Status vs. Aligned Target Architecture

| Dimension | Current Implementation (`HEAD`) | Aligned Target Blueprint ([`docs/`](./docs/README.md)) |
|---|---|---|
| **Runtime Scope** | Day 1 FastAPI market-data PoC ([`app/main.py`](./app/main.py)) exposing 8 REST routes for 10 NIFTY large-caps ([`app/config.py`](./app/config.py)), `1m`/`5m`/`15m` candles ([`app/candle_engine.py`](./app/candle_engine.py)), and Kite OAuth/WebSocket stubs ([`app/adapters.py`](./app/adapters.py), [`app/kite_auth.py`](./app/kite_auth.py)) | Unified 4-Mode Event-Driven Harness (`BACKTEST`, 50–500 bot `ARENA`, `PAPER_LIVE` shadow, and 4-lock gated `LIVE`) built over an accurate 2026 NSE L2 simulator (`5-level` `MODE_FULL` depth, `50–500 ms` latency injection, Zerodha post-Apr 2026 fee schedule) |
| **Segment & Cadence** | Passive tick ingestion & candle rollup | **Long-only `1×` cash-backed NSE Equity Intraday (`MIS`)** targeting **5–15 selective trades/day** (`5m–30m` horizons) + optional Swing (`CNC`) sleeve; mathematically avoids sub-minute HFT fee ruin (`MIS` `~12–18 bps` all-in vs `10 OPS / 400 OPM / 5,000 orders/day` Kite limits) |
| **Training & AI** | Not yet implemented (Day 1 dummy [`scripts/backfill.py`](./scripts/backfill.py)) | **PRISM-QD** (*Idea A*: Cost-Adjusted Triple-Barrier + Calibrated LightGBM/ONNX Meta-Labeler `< 1 ms` + 6-regime HMM/Vol + L2 OBI/OFI; *Idea B*: MAP-Elites/CMA-MAE quality-diversity + Frontier LLM Explorer/Connector mutators) validated by a 7-stage statistical gate (`DSR >= 0.95`, `PBO < 0.20`, Hansen `SPA p < 0.05`) |
| **Model Stack** | Not yet implemented | **3-Tier Compile-Don't-Prompt**: Offline **Tier 1** (`Claude Opus 5.5`, `Claude Fable 5.2` [public sibling of restricted `Mythos 5.2`], `GPT-6.2 Sol`, `Gemini 4 Carbon`) -> Async **Tier 2** (`TypeSafe Jev 1.16.0`, `gemini-decision-2`, `Nemotron 3.5 Decision 8B`, fast fallbacks; `180s` Redis TTL) -> `< 1 ms` **Tier 3** compiled DSL + ONNX (`~₹193–₹212/day` API budget) |
| **Risk & Zero-Debt** | Stale/disconnected feed status only ([`app/state_manager.py`](./app/state_manager.py)) | Non-bypassable **10-Layer `RiskGovernor`**: strict `Cash >= 0` / `Equity >= 0` zero-debt invariants, `95%` ratcheting CPPI floor, `-1.0%` daily kill-switch, `-3%` half-size / `-5%` hard drawdown halt, `+0.5R` breakeven lock, `>= 3.0×` RT cost edge gate, `15:15 IST` MIS auto-flatten |
| **Persistence & Tests** | Redis 7 + Postgres 16 ([`docker-compose.yml`](./docker-compose.yml)), **17-table idempotent [`schema.sql`](./storage/postgres/schema.sql)** (6 Day 1 + 11 PRISM-QD/Harness tables), **10/10 tests passing** (`pytest -q`) | Phase 1 PRs fix all 8 P0 & 5 P1 Day 1 bugs (cumulative volume bug, token WS subscription, UTC timestamps, clock injection, `.env` loading, `kiteconnect >= 5.2.2`, pooled `PostgresHarnessStore`, chunked backfill) with zero breakage |

---

## 2. Architecture Documentation Index (`docs/`)

| Document | Focus |
|---|---|
| [`docs/README.md`](./docs/README.md) | Master hub: executive summary of locked Decisions **D1–D6**, end-to-end 3-Tier Mermaid diagram, glossary, reading order, and Phase 1–5 overview |
| [`docs/01-market-microstructure-kite-sebi.md`](./docs/01-market-microstructure-kite-sebi.md) | Late-2026 Kite Connect v3 tiers/limits (`10 OPS / 400 OPM / 5,000 orders/day`), sandbox, SEBI `1 Apr 2026` static IP & `NSE/INSP/77559` compliance, NSE Pre-Open/CAS/tick sizes, and post-April 2026 fee & HFT ruin proof |
| [`docs/02-training-algorithm-prism-qd.md`](./docs/02-training-algorithm-prism-qd.md) | Deep critique of Idea A & Idea B, full 4-loop **PRISM-QD** algorithm, bounded `StrategyGenome` DSL (`<= 10` numeric genes), MAP-Elites fitness, and 7-stage anti-overfitting validation (`CPCV`, `DSR`, `PBO`, `SPA`, MC stress) |
| [`docs/03-multi-model-architecture.md`](./docs/03-multi-model-architecture.md) | Late-2026 model catalog (`Opus 5.5`, `Fable 5.2` vs `Mythos 5.2`, `GPT-6.2 Sol`, `Gemini 4 Carbon`, `Jev 1.16.0`, `gemini-decision-2`, `Nemotron 3.5`), AWS Mumbai RTT & token economics, and dual-protocol `ModelRouter` |
| [`docs/04-trading-harness-simulator.md`](./docs/04-trading-harness-simulator.md) | Unified `Policy` / `ExecutionBroker` / `PortfolioLedger` Python protocols, Modes 1–4 runner, L2 5-level `SimulatedBroker`, min-heap latency, 2026 NSE SessionFSM, LC/UC locks, and chunked backfill |
| [`docs/05-risk-engine-capital-preservation.md`](./docs/05-risk-engine-capital-preservation.md) | Zero-Debt vs Zero-Loss mathematical proof, `95%` ratcheting CPPI + Two-Bucket Yield-Funded Sleeve, 10-layer `RiskGovernor`, `+0.5R` breakeven lock, and 4-Lock Promotion Proof Gate |
| [`docs/06-codebase-audit-and-roadmap.md`](./docs/06-codebase-audit-and-roadmap.md) | Line-verified audit of all 8 P0 & 5 P1 bugs/gaps, zero-breakage test strategies, target `app/` layout, REST & Redis contracts, and Phase 1–5 PR roadmap |
| [`docs/07-operations-runbook.md`](./docs/07-operations-runbook.md) | AWS Mumbai (`ap-south-1`) static-IP deployment, Kite console setup, daily IST schedule (`06:00` OAuth -> `15:45` EOD), emergency kill-switch, reconciliation triage, and Canary unlock/disarm |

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
├── docs/                        # 8-part Architecture, Compliance, PRISM-QD & Ops Blueprint
├── scripts/backfill.py          # Day 1 sample history stub (to become <= 3 req/s Kite backfill)
├── storage/postgres/schema.sql  # 17 idempotent tables (6 Day 1 + 11 PRISM-QD/Harness/Risk)
├── tests/                       # 10 regression tests (test_market_data.py, test_storage.py)
├── docker-compose.yml           # Redis 7 + PostgreSQL 16 local stack
├── Dockerfile & start.sh        # Container & local launch helpers
├── pyproject.toml & requirements.txt
└── AGENTS.md                    # Git workflow, branch sync & worktree rules
```
