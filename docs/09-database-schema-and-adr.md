# 09 — Database Schema Specification & Architecture Decision Records

> **Document Suite**: [Documentation Hub](./README.md) · **Related**: [02 — Forecasting, Strategy-Training & Validation](./02-training-algorithm-prism-qd.md) · [04 — Trading Harness & Simulator](./04-trading-harness-simulator.md) · [05 — Risk Engine & Capital Preservation](./05-risk-engine-capital-preservation.md) · [06 — Codebase Audit & Backlog](./06-codebase-audit-and-roadmap.md) · [08 — Historical Data, Licensing & TCO](./08-historical-data-licensing-and-tco.md)
>
> **Status**: Pre-purchase Research Approval specification (Deliverables #4 and #5). **Pre-Approval Guard:** [`storage/postgres/schema.sql`](../storage/postgres/schema.sql) remains unmodified until Research Approval sign-off and Phase 1 PR-2 execution; Section 3 defines the exact approved schema specification and migration diff.

---

## 1. Final Architecture Decision Records (Deliverable #4)

### ADR-001 — Gated Two-Stage Architecture (OHLCV-First Zero-LLM MVP -> Conditional Expansion)
- **Status**: Accepted (Locked via Research Approval)
- **Context**: The repository is a ~750-line Day-1 FastAPI PoC with 9 P0 and 8 P1 defects, zero historical data, and no backtest evidence. Building PRISM-QD, 4 frontier LLM adapters, System-One gates, L2 microstructure ML, and a 500-bot mmap Arena simultaneously introduces severe YAGNI risk and unverified fixed burn (`₹9.5k–₹16k+/mo`).
- **Options Considered**:
  1. Build full 5-phase PRISM-QD + 3-Tier LLM stack upfront.
  2. Build an **OHLCV-first, zero-LLM deterministic MVP** first, gating PRISM-QD/LLMs/L2/Arena behind an explicit Go/No-Go alpha and capital proof.
- **Rejected Alternatives & Rationale**: Option 1 violates YAGNI, assumes unverified `MIS` intraday alpha, and burns `₹1L+` in infra/API costs before proving baseline expectancy clears `12–18 bps` Zerodha friction.
- **Decision**: Lock Option 2. **Stage 1 (MVP)** fixes Day-1 bugs, acquires 5+ years of licensed OHLCV data, builds a single-process deterministic bar backtester + `RiskGovernor`, benchmarks 3–5 simple OHLCV rules (`MIS` vs `CNC`), and optionally adds 1 calibrated LightGBM meta-labeler. **Stage 2 (Conditional Future Expansion)** activates PRISM-QD, weekly-batch/event-driven LLMs, L2 execution overlays, and the multi-bot Arena **only** after MVP clears positive net OOS expectancy (`CPCV median Sharpe >= 1.2` under `1.5×` cost stress, `WFE >= 0.50`, `DSR >= 0.95`) AND active capital satisfies the spend ceiling (`<= 0.15%/mo`).
- **Consequences**: Eliminates cloud LLM spend (`₹0/mo`) and L2 train/serve skew during MVP; delays LLM-guided AST discovery until baseline statistical edge is proven.

### ADR-002 — Target Segment & Cadence (`1×` Long-Only `MIS` Live MVP; Offline `MIS`/`CNC` Benchmark)
- **Status**: Accepted
- **Context**: Post-April 1, 2026 Budget STT hikes raised Futures sell STT to `0.05%` (`5.66 bps` floor) and Options sell STT to `0.15%`, while Equity `MIS` remains `0.025%` sell STT (`3.55 bps` asymptotic floor, `8.27 bps` explicit @ `₹1L`). Meanwhile, `CNC` overnight incurs `22.25 bps + ₹15.34 DP` (`23.78 bps` @ `₹1L`), `20%` STCG tax, DDPI/eDIS sell gates, and Day-2 `kite.holdings()` reconciliation complexity.
- **Options Considered**: (1) `MIS`-only live MVP + offline `MIS`/`CNC` comparison; (2) Live `MIS` + overnight `CNC` from Day 1; (3) Nifty Futures/Options.
- **Rejected Alternatives & Rationale**: Futures/Options carry higher April 2026 STT floors, lot-size/leverage debt risks, and missing zero-debt invariants. Enabling overnight `CNC` live in MVP adds gap risk, DDPI/eDIS complexity, and corporate-action ex-date risks before validating intraday viability.
- **Decision**: Benchmark **both** `MIS` (`5m–30m` holding, `5–15` selective RT/day) and `CNC` multi-day swing in offline Mode 1 backtests. Keep MVP **live/shadow execution strictly `MIS`-only** (`1×` cash-backed long-only), unlocking live `CNC` only if offline backtests prove `CNC` superior AND `kite.holdings()`, DDPI verification, broker-side GTT stops, and `T-1` ex-date flatten rules are implemented.
- **Consequences**: Guarantees zero overnight gap risk and zero Day-2 `holdings()`/`DDPI` failure in MVP while preserving objective offline evidence on whether `CNC` outperforms `MIS` after tax and fees.

### ADR-003 — Bounded Authorized-Vendor Research + Ephemeral Kite Execution
- **Status**: Accepted (see [08 — Historical Data, Licensing & TCO](./08-historical-data-licensing-and-tco.md))
- **Context**: Kite Connect Paid (`₹500/mo`) returns retroactively adjusted OHLCV only, omits delisted symbols, has zero historical L2 depth, and restricts permanent local historical databases and standalone paper-trading apps. Direct NSE DotEx feeds cost `₹23.9L–₹51.9L/yr`.
- **Options Considered**: (1) Always-on TrueData (`₹3,067–₹4,719/mo`); (2) Personal broker API archival (ToS/survivorship violation); (3) **Bounded authorized-vendor historical pack + free NSE archives for offline research, paired with ephemeral Kite execution**.
- **Decision**: Lock Option 3. Acquire a bounded 1–2 month / one-time TrueData or GFDL historical pack + official NSE Bhavcopy/corporate-action/constituent archives for 5+ year backtests. Use Kite Connect strictly for live runtime execution and ephemeral in-memory session buffers (purged at EOD), persisting only bot-generated order/fill/PnL telemetry.
- **Consequences**: Complies with Kite Connect terms, mitigates survivorship and split-adjustment distortions, and keeps steady-state monthly burn under `₹2,000/mo`.

### ADR-004 — Outer Two-Bucket Wealth Floor + `1×` Deployable Active Sleeve + Loss-Capped Canary
- **Status**: Accepted
- **Context**: Stacking internal `95%` CPPI (`m = 3.0` -> `15%` max active exposure) inside a `₹1L` account (`₹15k` cap) or Stage 1 Canary (`₹25k` cap -> `₹3,750` max exposure) cannot purchase 1 share of `TCS`/`LT`, breaks fee amortization, and suffers a `56%` cushion cliff under the `I(HWM > 1.02*C_0) * 0.97*HWM` ratchet.
- **Options Considered**: (1) Internal `95%` CPPI on `₹1L–₹5L` restricted to sub-`₹1,000` stocks; (2) **Outer Two-Bucket wealth floor + `1×` deployable active sleeve + risk-capped Stage 1 Canary**.
- **Decision**: Lock Option 2. Place principal preservation at the outer wealth boundary (`90%–95%` in sovereign T-Bills/Liquid ETFs outside the bot; `5%–10%` inside the bot as a `1×` cash-backed active sleeve deployable up to `100%` under `-1.0%` daily / `-3%` half-size / `-5.0%` hard DD halts). Optional internal CPPI (`>= ₹10L` accounts) uses the continuous cushion-preserving formula $F_t = \max(F_{t-1}, 0.95\,C_0, 0.95\,\text{HWM}_t)$. Size Canary Stage 1 by **`1` concurrent position, `₹25,000–₹50,000` max single-position notional, and `₹500/day` hard INR daily loss limit**, graduating strictly on `>= 5 profitable sessions AND >= 20 live trades`.
- **Consequences**: Eliminates zero-share paralysis in Canary Stage 1 while preserving strict `1×` zero-debt and `-5.0%` sleeve drawdown bounds.

### ADR-005 — Single-Process Python Runtime, Direct-EIP Mumbai VPS & External Dead-Man's Watchdog
- **Status**: Accepted
- **Context**: `KiteTicker` allows max `3` WS connections/key; multi-worker `uvicorn` forks duplicate state and breaches WS limits. AWS NAT Gateways add `~₹4,678–₹5,440/mo` idle burn, pushing TCO past the `₹2,000/mo` ceiling, while collocating monitoring on the same host creates a silent SPOF.
- **Options Considered**: (1) Multi-AZ EC2 + NAT Gateway + RDS; (2) **Single-host Mumbai VPS/Lightsail (`2 vCPU, 2–4 GB RAM`, bundled static IPv4, `~₹1,088–₹1,305/mo` incl. GST) + Postgres 16 + Redis 7 AOF + off-box S3 WAL backups + external dead-man's-switch watchdog**.
- **Decision**: Lock Option 2 for MVP (`--workers 1`, strict UFW/Security Group, non-root Docker, `.dockerignore`, `tzdata` installed). Offline backtests run on developer hardware or ephemeral spot compute, never on the live host during market hours.
- **Consequences**: Meets the `< ₹2,000/mo` steady-state cost ceiling while providing SEBI static-IPv4 compliance and external failure detection within 60s.

### ADR-006 — 5-Year OHLCV Statistical Validation (`MinTRL`) & Execution-Parity Shadow Gate
- **Status**: Accepted
- **Context**: A `200`-day backfill is too short for `DSR >= 0.95` (`MinTRL`), produces zero-trade blocks in 16-split CSCV, and 15 shadow days (`SE ≈ 4.24` annualized Sharpe) cannot prove `Sharpe >= 0.8` or `p < 0.05`.
- **Decision**: Require `>= 5` years (`>= 1,250` trading days) of historical OHLCV bars for Mode 1 CPCV (`N=10, k=2`, `9` paths, median net Sharpe `>= 1.2` under `1.5×` stress, `0` losing paths), `DSR >= 0.95` (with `MinTRL` enforcement, `N_eff <= 1` guard, raw kurtosis `fisher=False`), and ensemble/dynamic-block CSCV (`PBO < 0.20`). Replace the underpowered 15-day shadow Sharpe significance test with an **Execution Parity & Non-Inferiority Gate** (`>= 20` live shadow sessions, `>= 50` RT trades, net PnL `> 0`, MDD `<= 2.5%`, slippage drift `<= 1.35×`, `0` hard risk breaches).
- **Consequences**: Prevents false mathematical confidence from short histories and realistic statistical power in shadow testing.

### ADR-007 — Crash-Safe Order WAL, Cancel-Before-Flatten OCO & Dual-View Reconciliation
- **Status**: Accepted
- **Context**: Crashing mid-submit causes duplicate orders; duplicate WS postbacks double-apply fills; submitting `15:15` flatten `SELL` before cancelling resting `SL_LMT` risks flipping 1× long to 1× short; Zerodha `MIS` blocks `~20%` margin and settles fees EOD (breaking `₹10` cash reconciliation on Trade #1).
- **Decision**: Persist `PENDING_SUBMIT` with unique `client_order_tag` before broker HTTP dispatch; enforce `broker_trade_id` + monotonic `filled_qty` delta deduplication; require a **Cancel-Before-Flatten OCO barrier** (`CANCEL_PENDING` -> `CANCELLED` ack -> flatten); separate `BrokerMarginMirror` from `1×` `PortfolioLedger` with a `3–5s` in-flight grace window + `kite.trades()` self-healing poll; relocate live broker code out of `app/sim/` into `app/execution/broker_kite.py`.
- **Consequences**: Eliminates Trade #1 false halts and guarantees zero-debt survival across mid-order crashes and cancel races.

### ADR-008 — Conditional Future Expansion (PRISM-QD, Weekly/Event LLMs, L2 Overlay, `ML-Stage 2`)
- **Status**: Proposed / Conditional (Deferred until MVP Go/No-Go + Capital Gate)
- **Decision**: Keep [02](./02-training-algorithm-prism-qd.md) Section 3–5 (PRISM-QD), [03](./03-multi-model-architecture.md) (`ModelRouter`), Tier-B L2 `OBI`/`OFI` execution overlays, and `ML-Stage 2` IQL/GRPO behind a strict gate: MVP proves positive net OOS expectancy AND active capital reaches `>= ₹15L–₹25L+` (keeping burn `<= 0.15%/mo`). When activated, Tier-1 runs via weekly/CUSUM-triggered Batch API (`50%` off) and Tier-2 runs strictly as an **event-driven, fail-open** veto (`TTL = max(2.5 × trigger_interval, 180s)`).

---

## 2. Database Entity-Relationship Architecture

```mermaid
erDiagram
    instruments ||--o{ candles_1m : "token + basis"
    instruments ||--o{ corporate_actions : "exchange + symbol"
    instruments ||--o{ universe_membership : "PIT index"
    genomes ||--o{ virtual_portfolios : "runs"
    runs ||--o{ virtual_portfolios : "isolates"
    virtual_portfolios ||--o{ positions : "holds open"
    virtual_portfolios ||--o{ simulated_orders : "submits"
    simulated_orders ||--o{ fills : "executes legs"
    virtual_portfolios ||--o{ roundtrip_trades : "closes"
    virtual_portfolios ||--o{ daily_pnl : "aggregates"
    runs ||--o{ risk_events : "audits"
    genomes ||--o{ promotion_proofs : "certifies"
    genomes ||--o{ canary_state : "ramps live"
```

---

## 3. Target PostgreSQL Schema Specification (Deliverable #5)

> **Scope Split**: **20 Stage 1 MVP Tables** (**6** preserved/updated Day-1 market-data tables in §3.1 + **14** additive harness, ledger, risk audit, shadow parity, and live Canary tables in §3.2) support Phases 1–2. **Conditional Future Tables (2 tables: `llm_decisions`, `generation_lineage`)** are deferred until `ADR-008` activates (`22` tables total if Stage 2 unlocks).

### 3.1 Existing Day-1 Tables & Proposed Phase 1 Fixes

1. **`instruments`** *(Modify in Phase 1 PR-2)*:
   - Keep `instrument_token BIGINT PRIMARY KEY`, `symbol TEXT NOT NULL`, `exchange TEXT NOT NULL DEFAULT 'NSE'`, `lot_size INTEGER NOT NULL DEFAULT 1`, `created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()`.
   - **Add**: `segment TEXT NOT NULL DEFAULT 'NSE'`, `instrument_type TEXT NOT NULL DEFAULT 'EQ'`, `tick_size NUMERIC(10, 4) NOT NULL DEFAULT 0.05 CHECK (tick_size > 0)`, `cas_eligible BOOLEAN NOT NULL DEFAULT FALSE`, `expiry DATE`, `strike NUMERIC(12, 2)`, `last_synced_at TIMESTAMPTZ`.
   - **Fix Constraint**: Drop `UNIQUE (symbol)`; add `UNIQUE (exchange, symbol, instrument_type, expiry)` (or `UNIQUE (exchange, symbol)` for equity cash) so cross-exchange/F&O token refreshes never collide.

2. **`candles_1m`, `candles_5m`, `candles_15m`** *(Modify in Phase 1 PR-2)*:
   - **Fix Constraints**: Enforce `NOT NULL` on `open`, `high`, `low`, `close`, `volume`; add `CHECK (high >= low)`, `CHECK (open > 0 AND high > 0 AND low > 0 AND close > 0)`, `CHECK (volume >= 0)`.
   - **Add Columns**: `price_basis TEXT NOT NULL DEFAULT 'ADJUSTED' CHECK (price_basis IN ('RAW', 'ADJUSTED'))`, `volume_basis TEXT NOT NULL DEFAULT 'DELTA' CHECK (volume_basis IN ('DELTA', 'CUMULATIVE'))`.
   - **Fix Primary Key**: Promote `(instrument_token, timeframe, ts, price_basis)` to `PRIMARY KEY` (allowing side-by-side `RAW` simulation candles and `ADJUSTED` feature candles if desired) and keep `INDEX (symbol, ts DESC)`.
   - **Partitioning Guidance**: Partition by monthly `RANGE (ts)` when scaling past 20 symbols × 5 years (`> 20M` rows/table).

3. **`market_sessions` & `data_quality_events`**: Preserved intact from Day 1.

### 3.2 MVP Core Reference, Ledger, Execution & Audit Tables

| Table | Primary Key | Key Columns, Foreign Keys & Constraints |
|---|---|---|
| **`corporate_actions`** *(New)* | `action_id UUID` | `exchange TEXT NOT NULL`, `symbol TEXT NOT NULL`, `ex_date DATE NOT NULL`, `action_type TEXT CHECK ('SPLIT','BONUS','RIGHTS','DEMERGER','SPECIAL_DIV')`, `ratio_num NUMERIC(12,4)`, `ratio_den NUMERIC(12,4)`, `cash_amount NUMERIC(12,4) DEFAULT 0`, `cum_price_factor NUMERIC(18,8) NOT NULL CHECK (cum_price_factor > 0)`, `UNIQUE (exchange, symbol, ex_date, action_type)` |
| **`universe_membership`** *(New)* | `(as_of_date, index_name, exchange, symbol)` | `is_active BOOLEAN NOT NULL`, `liquidity_rank INTEGER`; eliminates ex-post survivorship bias in Mode 1 backtests |
| **`market_holidays`** *(Fix PK)* | **`(exchange, holiday_date)`** | `kind TEXT CHECK ('HOLIDAY_WEEKEND','SPECIAL_SESSION')`, `open_time TIME`, `close_time TIME`, `mis_squareoff_time TIME`, `description TEXT` |
| **`genomes`** *(Align w/ `04`)* | `genome_id UUID` | `name TEXT NOT NULL`, `generation INT NOT NULL CHECK (>=0)`, `compiled_policy_version TEXT NOT NULL`, `niche_cell TEXT NOT NULL`, `product TEXT CHECK ('MIS','CNC')`, `config_json JSONB NOT NULL`, `config_hash TEXT NOT NULL UNIQUE`, `status TEXT CHECK ('CANDIDATE','ARENA','PAPER_SHADOW','PROMOTED','LIVE','RETIRED','REJECTED')`, `created_by TEXT NOT NULL`, `created_at TIMESTAMPTZ` |
| **`runs`** | `run_id UUID` | `mode TEXT CHECK ('BACKTEST','ARENA','PAPER_LIVE','LIVE')`, `status TEXT CHECK ('PENDING','RUNNING','COMPLETED','HALTED','FAILED','STOPPED')`, `data_source TEXT CHECK ('VENDOR','BROKER_EPHEMERAL','SYNTHETIC')`, `data_start TIMESTAMPTZ`, `data_end TIMESTAMPTZ`, `seed BIGINT NOT NULL`, `sim_config_json JSONB NOT NULL`, `hard_limits_json JSONB NOT NULL`, `started_at`, `ended_at`, `summary_json` |
| **`virtual_portfolios`** *(Extend)* | `portfolio_id UUID` | `run_id REFERENCES runs`, `bot_id TEXT`, `genome_id REFERENCES genomes`, `initial_cash > 0`, `cash >= 0`, `reserved_cash >= 0`, `equity >= 0`, `day_start_equity >= 0`, `high_water_mark >= 0`, `principal_floor >= 0`, `realized_pnl`, `total_fees >= 0`, `trades_today INT DEFAULT 0`, `consecutive_losses INT DEFAULT 0`, `cooldown_until TIMESTAMPTZ`, `size_multiplier NUMERIC(6,4) DEFAULT 1.0`, `risk_state CHECK ('ACTIVE','COOLDOWN','DAILY_HALT','HARD_HALT')`, `updated_at`, `UNIQUE (run_id, bot_id)` |
| **`positions`** *(New)* | `(portfolio_id, symbol, product)` | `run_id REFERENCES runs`, `qty INTEGER NOT NULL CHECK (qty >= 0)`, `avg_entry_price NUMERIC(18,4) NOT NULL CHECK (avg_entry_price >= 0)`, `stop_loss_price NUMERIC(18,4)`, `take_profit_price NUMERIC(18,4)`, `peak_price NUMERIC(18,4)`, `breakeven_locked BOOLEAN NOT NULL DEFAULT FALSE`, `opened_ts TIMESTAMPTZ NOT NULL`, `opened_bar_idx BIGINT`, `updated_at TIMESTAMPTZ NOT NULL`; durable across restarts |
| **`simulated_orders`** *(Extend)* | `order_id UUID` | `run_id`, `portfolio_id`, `genome_id`, `client_order_tag TEXT NOT NULL UNIQUE` *(<=20 char Kite `tag` WAL)*, `broker_order_id TEXT`, `parent_order_id UUID REFERENCES simulated_orders(order_id)`, `symbol`, `instrument_token`, `product CHECK ('MIS','CNC')`, `side CHECK ('BUY','SELL')`, `order_type CHECK ('LIMIT','SL_LMT','MARKET_COLLAR')`, `tif TEXT NOT NULL DEFAULT 'DAY' CHECK ('DAY','IOC')`, `qty > 0`, `filled_qty >= 0 AND <= qty`, `limit_price`, `trigger_price`, `avg_fill_price`, `stop_loss_price`, `take_profit_price`, `market_protection_pct SMALLINT`, `algo_id TEXT`, `reserved_cash NUMERIC(18,2) DEFAULT 0 CHECK (>=0)`, `mod_count SMALLINT NOT NULL DEFAULT 0`, `status CHECK ('PENDING_SUBMIT','PENDING_LATENCY','OPEN','PARTIAL','CANCEL_PENDING','FILLED','CANCELLED','REJECTED')`, `reject_reason`, `injected_latency_ms >= 0`, `submitted_ts`, `ack_ts`, `completed_ts`, `updated_at`; **Partial Unique Index** on `(broker_order_id) WHERE broker_order_id IS NOT NULL` |
| **`fills`** *(New — replaces leg role of `trades`)* | `fill_id UUID` | `run_id`, `portfolio_id`, `genome_id`, `order_id REFERENCES simulated_orders`, `broker_trade_id TEXT`, `symbol`, `product`, `side`, `qty > 0`, `exec_price > 0`, `ref_mid_price`, `slippage_bps`, `brokerage`, `stt`, `exchange_tx`, `sebi_fee`, `stamp_duty`, `gst`, `dp_charge`, `total_cost >= 0`, `executed_ts TIMESTAMPTZ NOT NULL`; **Partial Unique Index** on `(order_id, broker_trade_id) WHERE broker_trade_id IS NOT NULL` for webhook dedup |
| **`roundtrip_trades`** *(Replaces `trades`)* | `trade_id UUID` | `run_id`, `portfolio_id`, `genome_id`, `entry_order_id REFERENCES simulated_orders`, `exit_order_id REFERENCES simulated_orders`, `symbol`, `product`, `qty > 0`, `entry_price > 0`, `exit_price > 0`, `gross_pnl NOT NULL`, `total_cost >= 0`, `net_pnl NOT NULL`, `regime TEXT NOT NULL`, `tax_bucket TEXT NOT NULL CHECK ('SPECULATIVE_INTRADAY','STCG_CNC','LTCG_CNC')`, `exit_reason TEXT NOT NULL`, `opened_ts TIMESTAMPTZ NOT NULL`, `closed_ts TIMESTAMPTZ NOT NULL` |
| **`daily_pnl`** *(Extend)* | `(run_id, portfolio_id, session_date)` | `genome_id`, `start_equity >= 0`, `end_equity >= 0`, `gross_pnl`, `total_fees >= 0`, `net_pnl`, `daily_return_pct`, `intraday_max_dd_pct`, `trade_count >= 0`, `win_count >= 0 AND <= trade_count`, `turnover >= 0`, `abs_pnl_turnover NUMERIC(20,2) NOT NULL DEFAULT 0 CHECK (>=0)` *(Sec 44AB)*, `avg_slippage_bps`, `regime_counts JSONB NOT NULL DEFAULT '{}'::jsonb`, `halted BOOLEAN DEFAULT FALSE` |
| **`risk_events`** | `id BIGSERIAL` | `run_id`, `portfolio_id`, `genome_id`, `symbol`, `severity CHECK ('INFO','WARN','BLOCK','CRITICAL_HALT')`, `rule_code TEXT NOT NULL`, `decision TEXT NOT NULL`, `detail JSONB NOT NULL`, `event_ts TIMESTAMPTZ NOT NULL`, `created_at` |
| **`promotion_proofs`** *(Fix)* | `proof_id UUID` | `genome_id`, `backtest_run_id REFERENCES runs`, `paper_run_ids UUID[] NOT NULL`, `checks_json JSONB NOT NULL`, `passed BOOLEAN NOT NULL`, `approved_by`, `approved_at`, `expires_at NOT NULL`, `created_at`; application/trigger guard verifies `backtest_run.mode = 'BACKTEST'` and all `paper_run_ids` have `mode = 'PAPER_LIVE'` and `data_source != 'SYNTHETIC'` |
| **`canary_state`** *(New)* | `genome_id UUID` | `current_stage SMALLINT NOT NULL CHECK (current_stage BETWEEN 0 AND 4)`, `capital_cap_inr NUMERIC(18,2) NOT NULL`, `stage_profitable_sessions INT NOT NULL DEFAULT 0`, `stage_live_trades INT NOT NULL DEFAULT 0`, `last_demoted_at TIMESTAMPTZ`, `demotion_reason TEXT`, `updated_at TIMESTAMPTZ NOT NULL` |

### 3.3 Conditional Future Tables *(Deferred Until `ADR-008` Stage 2)*

1. **`llm_decisions`**: Enforce ONE canonical `tier` enum `CHECK (tier IN ('tier1_reasoning', 'tier2_decision', 'tier2_fast_llm', 'tier3_local_slm'))`, add `seed INTEGER NOT NULL`, `schema_hash TEXT NOT NULL`, `threshold_profile_id TEXT`, `estimated_cost_inr NUMERIC(12, 4) NOT NULL DEFAULT 0`, `fx_rate_inr NUMERIC(8, 4) NOT NULL DEFAULT 92.20`, and make `UNIQUE (cache_key) WHERE cache_key IS NOT NULL` for deterministic `REPLAY_STRICT` lookups.
2. **`generation_lineage`**: Add `niche_cell TEXT NOT NULL`, `dsr NUMERIC(8, 5)`, `pbo NUMERIC(8, 5)`, `spa_p_value NUMERIC(8, 5)`, `wfe NUMERIC(8, 4)`, `plateau_score NUMERIC(8, 5)`, `trade_count INTEGER`, `disqualify_reason TEXT`.

### 3.4 Backup, Retention, RPO & RTO Policy

- **PostgreSQL 16**: Continuous WAL archiving or hourly `pg_dump` snapshots synced to encrypted Mumbai S3 (`RPO <= 5 minutes` for live WAL or EOD snapshot for research; `RTO <= 15 minutes` automated restore).
- **Redis 7**: `--appendonly yes` (`appendfsync everysec`) on persistent host volume; authoritative financial records always live in Postgres, never Redis alone.
- **Raw Tick Policy (`ADR-003`)**: Zero permanent retention of Kite raw ticks/L2 packets; live session ring buffers purge at `15:50 IST` post-reconciliation.

### 3.5 Proposed Migration Diff Outline (For Phase 1 PR-2 Execution)

When Phase 1 PR-2 executes post-approval, apply idempotent `ALTER TABLE` / `CREATE TABLE` migrations (or split `storage/postgres/001_phase1_mvp.sql` and `002_stage2_prism_qd.sql`) to: (1) upgrade `instruments` and `candles_*` constraints without breaking existing Day-1 rows, (2) fix `market_holidays` PK to `(exchange, holiday_date)`, (3) add `corporate_actions`, `universe_membership`, `positions`, `fills`, `roundtrip_trades`, `canary_state`, (4) extend `virtual_portfolios`, `simulated_orders`, `daily_pnl`, `promotion_proofs`, and (5) migrate/retire the ambiguous legacy `trades` table before any Phase 2 simulator data is written.
