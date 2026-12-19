---
name: alpha-data-validation
description: >-
  Guides PR-3 historical NSE data ingestion (TrueData/GFDL CSV/Parquet, NSE Bhavcopy,
  corporate actions, universe membership, market holidays), deterministic HarnessRunner
  backtests, 7-stage CPCV/WFO/DSR/MinTRL/PBO/SPA anti-overfitting validation, and
  PromotionProof evaluation. Use when loading historical market data, building or
  benchmarking Stage 1 OHLCV strategies, or auditing promotion gates.
---

# Stage 1 Data Ingestion & Alpha Validation Runbook

References: `docs/02-training-algorithm-prism-qd.md`, `docs/04-trading-harness-simulator.md`, `docs/08-historical-data-licensing-and-tco.md`.

## 1. Historical Data Ingestion (`scripts/backfill.py`)
- Follow `ADR-003`: multi-year offline backtests use licensed OHLCV packs (TrueData / GFDL) + official NSE Bhavcopy, **never** archived raw Kite live ticks.
- Keep `RAW` and `ADJUSTED` `price_basis` cleanly separated in `candles_1m`, `candles_5m`, and `candles_15m`.
- Populate survivorship- and split-safe reference tables in Postgres (`storage/postgres/001_phase1_mvp.sql`):
  - `instruments` (`tick_size`, `segment`, `(exchange, symbol)` unique)
  - `corporate_actions` (splits, bonuses, dividends, ex-dates)
  - `universe_membership` (historical NIFTY constituents per date range)
  - `market_holidays` (NSE holidays, weekends, Muhurat `SPECIAL_SESSION` overrides)
- Respect Kite historical rate limit (`<= 3 req/s`) when using authorized Kite session helpers and sync `/instruments` daily at `08:30 IST`.

## 2. Deterministic Backtests (`app/harness/`)
- Use `SimClock` (`app/harness/clock.py`) and `DecimalCandle` (`app/harness/events.py`) for bit-identical replay.
- Separate `forming_candle` vs finalized `closed_candles` (`BAR_CLOSE`) — zero same-tick lookahead or repainting.
- Keep `SimulatedBroker` (`app/sim/broker_sim.py`) pessimistic tie-breaking: SL-before-TP, LC refusal, partial-fill reserve adjustment, `50–500 ms` simulated latency.
- Compare `MIS` (primary live MVP, `36–54 bps` hurdle at `3.0×` RT cost) vs `CNC` (offline benchmark only in Stage 1) using `app/harness/baselines.py`.

## 3. Seven-Stage Anti-Overfitting Gate (`app/validation/`)
Run candidates through `cv.py`, `stats.py`, and `stress.py` and verify **all** thresholds before claiming promotion readiness:
- **WFE**: `>= 0.50`
- **CPCV** (`N=10, k=2`): median net Sharpe `>= 1.2` under `1.5×` slippage stress (`1.5×–2.0×` sweep), `0` losing paths
- **DSR**: `>= 0.95` (with `MinTRL` check, `N_eff >= 1` guard, `fisher=False` raw kurtosis)
- **CSCV PBO**: `< 0.20`
- **Hansen SPA** (`arch.bootstrap` or implemented stat test): `p < 0.05`
- **Anti-overfitting null gate**: confirm synthetic random-walk strategies are rejected (`DSR < 0.50`, `PBO >= 0.50`, `p_SPA > 0.20`).
- **Shadow parity (`app/harness/promotion.py`)**: `>= 20` live shadow NSE sessions, `>= 50` round-trip trades across `>= 2` volatility regimes, `phi_slip <= 1.35×`, `0` hard risk breaches.

## 4. Verification Commands
```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_backfill.py tests/test_harness_core.py tests/test_harness_runner.py tests/test_validation.py tests/test_shadow_and_promotion.py -v
```
Use the `tradingbot-diagnostics` MCP tool `pg_readonly_query` to inspect `candles_*`, `runs`, `roundtrip_trades`, and `promotion_proofs` read-only.
