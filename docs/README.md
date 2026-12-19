# NSE/Zerodha Algorithmic Trading Bot — Master Architecture & Research Approval Suite

This suite defines the **Gated Two-Stage Architecture**, **Research Approval Sign-Off Deliverables (`01`–`09`)**, execution harness, risk engine, empirical backlog, and live operations runbook for building an Indian cash-equity trading system on **Zerodha Kite Connect** (`MIS` live MVP; `CNC` benchmarked offline and gated in Stage 2).

> [!IMPORTANT]
> **Docs-Only Research Approval Posture**: Per the active project decisions, all work on this branch (`feat/docs-research-approval-review`) is strictly **documentation-only**. Code, schema (`storage/postgres/schema.sql`), and dependencies remain untouched until all 11 Research Approval deliverables below pass sign-off.
>
> **Gated Two-Stage MVP vs. Future Expansion**:
> - **Stage 1 MVP (`₹1L–₹5L` Active Capital, `< ₹2,000/mo` VPS, `₹0/mo` LLM)**: Deterministic OHLCV-first strategy execution, `RiskGovernor`, Two-Bucket outer wealth floor, live `MIS`-only canary execution (`1` position, `₹25k–₹50k` max notional, `₹500/day` hard loss limit), and bounded authorized historical backtesting.
> - **Stage 2 Conditional Expansion (`>= ₹15L–₹25L+` Capital or `<= 0.15%/mo` Spend Cap)**: Multi-model Tier-1/2 `ModelRouter` ([`ADR-008`](09-database-schema-and-adr.md#adr-008--conditional-future-expansion-prism-qd-weeklyevent-llms-l2-overlay-ml-stage-2)), PRISM-QD/L2 overlays, 500-bot Arena, and live `CNC` delivery support (subject to DDPI, `kite.holdings()`, GTT stops, and `T-1` ex-date flattening).

---

## 1. Research Approval Gate Checklist (11 Deliverables)

| # | Research Approval Deliverable | Single Source of Truth (SSOT) Document(s) | Status |
|---|---|---|---|
| 1 | **Source-backed technical research report** | [Doc 01](01-market-microstructure-kite-sebi.md) · [Doc 02](02-training-algorithm-prism-qd.md) · [Doc 03](03-multi-model-architecture.md) · [Doc 08](08-historical-data-licensing-and-tco.md) | Complete (Pre-Purchase Gate) |
| 2 | **Comparison of at least three historical data options** | [Doc 08 §1](08-historical-data-licensing-and-tco.md#1-comparison-of-five-historical-data-options-deliverable-2) *(Kite Connect vs TrueData vs Global Datafeeds vs DhanHQ/Upstox/Breeze vs NSE D&A)* | Complete |
| 3 | **Data licensing and usage assessment** | [Doc 08 §2](08-historical-data-licensing-and-tco.md#2-data-licensing-archival--third-party-usage-assessment-deliverable-3) · [Doc 04 §10](04-trading-harness-simulator.md) | Complete |
| 4 | **Final architecture decision record** | [Doc 09 §1 (ADR-001 to ADR-008)](09-database-schema-and-adr.md#1-final-architecture-decision-records-deliverable-4) | Complete |
| 5 | **Database schema specification** | [Doc 09 §2–§3](09-database-schema-and-adr.md#2-database-entity-relationship-architecture) · [`storage/postgres/schema.sql`](../storage/postgres/schema.sql) | Complete (Deferred to Phase 1) |
| 6 | **Forecasting and strategy-training methodology** | [Doc 02](02-training-algorithm-prism-qd.md) · [Doc 03](03-multi-model-architecture.md) | Complete |
| 7 | **Backtesting and validation methodology** | [Doc 04](04-trading-harness-simulator.md) · [Doc 02 §5](02-training-algorithm-prism-qd.md#5-seven-stage-anti-overfitting--statistical-validation-protocol) | Complete |
| 8 | **Risk policy and paper execution specification** | [Doc 05](05-risk-engine-capital-preservation.md) · [Doc 07](07-operations-runbook.md) | Complete |
| 9 | **Resource and cost feasibility report** | [Doc 08 §4](08-historical-data-licensing-and-tco.md#4-resource-sizing--cost-feasibility-report-deliverable-9) · [Doc 03 §6](03-multi-model-architecture.md) | Complete |
| 10 | **Prioritized engineering backlog** | [Doc 06 §8](06-codebase-audit-and-roadmap.md#8-prioritized-engineering-backlog-deliverable-10--gated-two-stage) | Complete |
| 11 | **Repository audit and change proposal** | [Doc 06 §2](06-codebase-audit-and-roadmap.md#2-critical-bugs--gaps-9-p0--8-p1-with-zero-breakage-fixes) | Complete (9 P0, 8 P1 Logged) |

---

## 2. Locked System Decisions (D1–D6)

| ID | Decision Area | Locked Principle | Authoritative Reference |
|---|---|---|---|
| **D1** | **Cash-Only `1×` Leverage & Zero Borrowing** | Zero MTF, F&O, Pledge, or Intraday Margin Borrowing. `MIS` cash trades use strict `1×` cash-backed sizing; `CNC` is benchmarked offline and gated in live execution until Stage 2 DDPI + `kite.holdings()` reconciliation. | [Doc 01](01-market-microstructure-kite-sebi.md) · [Doc 05 §1–§3](05-risk-engine-capital-preservation.md) |
| **D2** | **Gated Two-Stage Evolution (`Stage 1` MVP → `Stage 2`)** | Stage 1 ships a deterministic OHLCV-first strategy harness (`₹0/mo` LLM) on a `< ₹2,000/mo` Mumbai VPS. Stage 2 unlocks PRISM-QD, Tier-1/2 `ModelRouter`, L2 overlays, and 500-bot Arena only after capital & net-alpha gates pass. | [Doc 02](02-training-algorithm-prism-qd.md) · [Doc 03](03-multi-model-architecture.md) · [Doc 09](09-database-schema-and-adr.md) |
| **D3** | **Licensed Historical Research vs. Ephemeral Live Execution** | Multi-year offline backtests use NSE Bhavcopy/corporate actions + bounded TrueData or Global Datafeeds OHLCV packs. Kite Connect (`₹500/mo`) runs strictly live execution and ephemeral in-memory ring buffers purged at EOD (`15:45 IST`); raw Kite ticks are never archived locally. | [Doc 08 §2–§3](08-historical-data-licensing-and-tco.md) · [Doc 04 §10](04-trading-harness-simulator.md) |
| **D4** | **Deterministic Harness & Unified Execution Engine** | One unified engine (`StrategyRunner` + `RiskGovernor` + `ZerodhaNSECostModel`) drives historical replay, live shadow, and live canary via an abstract `ExecutionBroker` (`SimBroker` vs `KiteLiveBroker` in `app/execution/broker_kite.py`). | [Doc 04](04-trading-harness-simulator.md) · [Doc 06 §2](06-codebase-audit-and-roadmap.md) |
| **D5** | **Fail-Safe Two-Bucket Capital Floor & Canary Limits** | Outer Two-Bucket wealth floor keeps reserve capital in liquid T-Bills/liquid funds (`30%` tax-adjusted drag modeled), while the active `₹1L–₹5L` sleeve enforces `-1.0%` daily / `-5.0%` HWM halts and `₹500/day` Stage 1 canary cap (`>= 5 sessions AND >= 20 trades`). Optional internal CPPI (`F_t = max(F_{t-1}, 0.95*C_0, 0.95*HWM_t)`) activates at `>= ₹10L`. | [Doc 05](05-risk-engine-capital-preservation.md) · [Doc 07 §7](07-operations-runbook.md) |
| **D6** | **Code Preservation & Pre-Implementation Fixes** | Existing 17-table `schema.sql`, Docker topology, and ingest core remain preserved for Phase 1 migration. Before live or simulator runs execute, `Phase 1` resolves all **9 P0** and **8 P1** codebase defects (including `tzdata`, `kiteconnect >= 5.2.2`, `/auth/callback`, and `asyncio`/thread locks). | [Doc 06 §1](06-codebase-audit-and-roadmap.md) · [Doc 09 §2](09-database-schema-and-adr.md) |

---

## 3. Canonical Architecture Diagram (Stage 1 MVP & Stage 2 Boundary)

```mermaid
flowchart TB
    subgraph STAGE2["Stage 2 Conditional Expansion (ADR-008 | Disabled in Stage 1 MVP)"]
        T1["Weekly Batch Tier-1 Strategist + PRISM-QD"]
        T2["Event-Driven Tier-2 Overlay (TTL = max(2.5*interval, 180s), Fail-Open)"]
        T1 -.->|"Weekly DailyRegimePlaybook JSON"| T2
    end

    subgraph DATA["Data & Auth Boundary (ADR-003)"]
        VD["Licensed OHLCV Vendors (TrueData / GFDL + NSE Bhavcopy)"]
        KT["Kite Connect Live Feed + Ephemeral Ring Buffer (Purged EOD)"]
    end

    subgraph HARNESS["Stage 1 Deterministic Trading Harness (app/)"]
        RUN["StrategyRunner + FeatureEngine (OHLCV-first)"]
        COST["ZerodhaNSECostModel (2026 Taxes: exact / contract_note)"]
        RG["RiskGovernor + Two-Bucket Outer Floor + BrokerMarginMirror"]
        SIM["SimBroker (Modes 1–3)"]
        LIVE["KiteLiveBroker (app/execution/broker_kite.py, Mode 4)"]
        KS["harness:killswitch:global + Dual-View 15s Recon Loop"]
    end

    VD -->|"Offline Research (Mode 1–2)"| RUN
    KT -->|"Live Shadow & Canary (Modes 3–4)"| RUN
    T2 -.->|"Risk Scalar [0.0, 1.0] (Defaults 1.0 in MVP)"| RG
    RUN --> COST --> RG
    RG -->|"Backtest / Paper"| SIM
    RG -->|"mode='LIVE' + 4 Locks"| LIVE
    KS <--> LIVE
```

---

## 4. Document Index & Single Source of Truth (SSOT) Ownership

File numbers follow topical domain grouping (`01`–`11`). New reviewers should start with this index, review licensing/economics ([`08`](08-historical-data-licensing-and-tco.md)) and ADRs/schema ([`09`](09-database-schema-and-adr.md)) first, then read [`01`](01-market-microstructure-kite-sebi.md) through [`07`](07-operations-runbook.md), [`10`](10-operator-interface-spec.md), and [`11`](11-open-source-nse-model-research.md) in numerical order.

| # | Document | Authoritative Scope (SSOT Owner) |
|---|---|---|
| **01** | [NSE Market Microstructure, Zerodha Kite Connect & SEBI Compliance](01-market-microstructure-kite-sebi.md) | NSE cash-equity ticks/auctions, `CLOSED_PRE`/`HOLIDAY_WEEKEND` states, `MIS` `15:15`–`15:25` rules, Budget 2026 taxes/STT rounding, SEBI CAS `20` mods/s & `kiteconnect >= 5.2.2` constraints |
| **02** | [Training & Strategy Evolution Methodology (Stage 1 MVP → PRISM-QD)](02-training-algorithm-prism-qd.md) | Stage 1 deterministic OHLCV baselines vs Stage 2 PRISM-QD MAP-Elites/CMA-MAE, walk-forward, `CPCV`, `DSR`, `MinTRL`, `N_eff`, Hansen `SPA`, and Shadow Promotion Gates |
| **03** | [Multi-Model Tiered Architecture (Stage 2 Conditional Expansion)](03-multi-model-architecture.md) | `ADR-008` `₹0` MVP spend vs Stage 2 `ModelRouter`, weekly Tier-1 batch synthesis, fail-open event-driven Tier-2 overlay, `DailyRegimePlaybook` schema, and itemized token costs |
| **04** | [Unified Simulation & Live Trading Harness Specification](04-trading-harness-simulator.md) | Canonical `StrategyGenome` AST/DSL, `v1_ohlcv`/`v2_ohlcv_l2`, `DecimalCandle`, `ExecutionBroker`, `ZerodhaNSECostModel`, WAL crash recovery, OCO Cancel-Before-Flatten, and ephemeral Mode 3 policy |
| **05** | [Capital Preservation, Zero-Debt Policy & Risk Engine](05-risk-engine-capital-preservation.md) | Zero-debt `DEBT_INVARIANT`, Two-Bucket outer wealth floor + `0.95*HWM` CPPI option, account-wide `₹500` reserve, 10-layer pre-trade risk chain, Reject CB, and `BrokerMarginMirror` |
| **06** | [Codebase Audit, Technical Gaps & Delivery Roadmap](06-codebase-audit-and-roadmap.md) | Exact bug register (**9 P0**, **8 P1**), target `app/` package layout (`app/execution/broker_kite.py`, `app/routes/*`), Unified CI Matrix, and `Phase 0` → `Stage 1 (PR-1..PR-7)` → `Stage 2 (PR-8..PR-15)` backlog |
| **07** | [Operations, Testing & Live Deployment Runbook](07-operations-runbook.md) | Lean `< ₹2,000/mo` VPS topology, `06:00`–`15:45 IST` schedule, Dual-View `15s` reconciliation (`3–5s` grace, `> ₹50` halt), 4-lock Mode 4 Canary arming, and hot Redis alerting SLIs |
| **08** | [Historical Data Comparison, Licensing Compliance & TCO Analysis](08-historical-data-licensing-and-tco.md) | Side-by-side comparison of Kite Connect, TrueData, Global Datafeeds, DhanHQ/Upstox/Breeze, and NSE D&A; Kite ToS compliance; `ap-south-1` VPS/AWS & tax drag TCO |
| **09** | [Database Schema Specification & Architecture Decision Records](09-database-schema-and-adr.md) | `ADR-001` through `ADR-008`, preservation audit of `storage/postgres/schema.sql`, and PostgreSQL DDL spec (`6` Day-1 + `14` additive MVP tables + `2` Stage 2 tables) |
| **10** | [Operator Interface & Real-Time Cockpit Specification](10-operator-interface-spec.md) | Phase 1B static React + Vite + TypeScript SPA, TradingView `lightweight-charts v5` multi-pane terminal, `GET /api/v1/stream` SSE, Hold-to-Kill UX, and `ADR-003` safety boundaries |
| **11** | [Open-Source NSE Model Research & Local ML Stack](11-open-source-nse-model-research.md) | Audited Hugging Face & open-source model catalog for NSE (LightGBM/DoubleEnsemble, Kronos, Chronos-2/TimesFM, Indian FinBERT), license & lookahead traps, RTX 4050 6 GB hardware sizing, and Stage 2 PR-8 ML roadmap |

---

## 5. Canonical Constants & Enums Reference

| Constant / Symbol | Canonical Value / Signature | SSOT Document |
|---|---|---|
| Session states (`SessionPhase`) | `HOLIDAY_WEEKEND`, `CLOSED_PRE`, `PRE_OPEN_ALL`, `PRE_OPEN_LIMIT`, `PRE_OPEN_MATCH_BUF`, `CONTINUOUS_ACTIVE`, `NO_NEW_MIS`, `MIS_FORCE_SQUAREOFF`, `CONTINUOUS_CNC_ONLY`, `CLOSING_AUCTION_CAS`, `HALTED_FROZEN`, `CLOSED_POST` | [Doc 01 §4.1](01-market-microstructure-kite-sebi.md#41-complete-2026-nse--zerodha-session-state-machine) · [Doc 04 §3.1](04-trading-harness-simulator.md) |
| Regime enums (`RegimeState`) | `TREND_LOWVOL`, `TREND_HIGHVOL`, `MEANREV_LOWVOL`, `MEANREV_HIGHVOL`, `CHOP_FLAT`, `SHOCK_EVENT` | [Doc 02 §3](02-training-algorithm-prism-qd.md) · [Doc 04 §3.1](04-trading-harness-simulator.md) |
| Risk codes (`rule_code` & halts) | `DEBT_INVARIANT`, `SESSION_OR_STALE`, `LOW_CONFIDENCE`, `INSUFFICIENT_EDGE`, `CPPI_FLOOR_CAP`, `POSITION_SIZER`, `STOP_AND_LOCK`, `DAILY_LOSS_HALT`, `DRAWDOWN_HALT`, `STREAK_OR_RATE`, `UNSQUARED_MIS`, `MARGIN_NEGATIVE` | [Doc 05 §2.2](05-risk-engine-capital-preservation.md#22-master-summary-of-the-10-deterministic-layers) |
| Broker adapter path & client | `app/execution/broker_kite.py` (`kiteconnect >= 5.2.2`, Python `tzdata` required on Windows) | [Doc 06 §1–§2](06-codebase-audit-and-roadmap.md) · [Doc 07 §6](07-operations-runbook.md) |
| SEBI CAS order modification cap | `<= 20` order modifications per second (`MODS_PER_SEC_LIMIT = 20`); operational bot throttle `<= 5 OPS` | [Doc 01 §4](01-market-microstructure-kite-sebi.md) · [Doc 04 §9](04-trading-harness-simulator.md) |
| Rounding & fee modes | `ZerodhaNSECostModel(rounding_mode="exact" | "contract_note")` (`₹26.57` vs `₹26.32` `MIS`; `₹70.96` vs `₹70.97` `CNC`; DP fee `₹15.34` male / `₹15.05` female) | [Doc 01 §3](01-market-microstructure-kite-sebi.md) · [Doc 04 §5](04-trading-harness-simulator.md) |
| Statistical promotion thresholds | `WFE >= 0.50`, `CPCV` (`N=10, k=2`) median net Sharpe `>= 1.2` at `1.5×` slippage (`1.5×–2.0×` sweep), `DSR >= 0.95`, `MinTRL`, `PBO < 0.20`, `N_eff >= 1` (`fisher=False`), Hansen `SPA` `p < 0.05` | [Doc 02 §5](02-training-algorithm-prism-qd.md) · [Doc 07 §7.2](07-operations-runbook.md) |
| Shadow & live canary gates | Shadow: `>= 20` live sessions, `>= 50` round-trip trades, `>= 2` vol regimes, `<= 1.35×` slip, `0` breaches. Canary Stage 1: `1` pos, `₹25k–₹50k`, `₹500/d` loss limit, graduates at `>= 5` profitable sessions AND `>= 20` trades, demotes at `> 1.75×` slip | [Doc 05 §5](05-risk-engine-capital-preservation.md) · [Doc 07 §7.3](07-operations-runbook.md) |
| Kill switch & live unlock | Global halt key `harness:killswitch:global`; live token `harness:live:unlock`; Mode 4 launch requires `mode="LIVE"` + `effective_cap = min(req, LIVE_CAPITAL_CAP_INR)` | [Doc 05 §6](05-risk-engine-capital-preservation.md) · [Doc 07 §7.1](07-operations-runbook.md) |

---

## 6. Glossary & Abbreviations

| Term | Expansion & Role in This System |
|---|---|
| **ADR** | **Architecture Decision Record** — Formal engineering decision log (`ADR-001` to `ADR-008` in [Doc 09](09-database-schema-and-adr.md)). |
| **ASM / GSM** | **Additional / Graded Surveillance Measure** — NSE exchange lists imposing tighter circuit bands or `100%` margin; blocked from `MIS` entry. |
| **ATR** | **Average True Range** — Volatility measure used in stop distances and slippage sensitivity stress tests. |
| **BBO** | **Best Bid and Offer** — Top-of-book Level-1 prices (`best_bid`, `best_ask`) used for spread checks and `MIS` marketability guards. |
| **Bhavcopy / Corp Actions** | Official daily NSE EOD OHLCV CSV/ZIP archives and split/bonus/dividend announcements used for survivorship- and split-safe backtesting. |
| **CAS** | **SEBI Algo Circular** — SEBI retail algorithmic trading circular (`HO/47/11/11(3)2025-MRD-POD2/I/23843/2026`, `20` OPS cap, static IP, daily auto-logout). |
| **CDSL DP** | **Central Depository Services (India) Ltd Depository Participant** — Demat debit fee on `CNC` sell transactions (`₹15.34` male / `₹15.05` female). |
| **CMA-ES / CMA-MAE** | **Covariance Matrix Adaptation Evolution Strategy / MAP-Elites** — Quality-Diversity emitters used in Stage 2 PRISM-QD ([Doc 02](02-training-algorithm-prism-qd.md)). |
| **CNC** | **Cash and Carry** — Delivery cash-equity product requiring `100%` cash upfront (offline-benchmarked in Stage 1; live-gated in Stage 2). |
| **CPCV / CSCV** | **Combinatorially Purged Cross-Validation / Combinatorially Symmetric CV** — Leakage-free backtest cross-validation generating `PBO`. |
| **CPPI** | **Constant Proportion Portfolio Insurance** — Optional internal floor formula (`F_t = max(F_{t-1}, 0.95*C_0, 0.95*HWM_t)`) enabled at `>= ₹10L` active capital. |
| **CQL / IQL / PPO / SAC** | **Conservative Q-Learning / Implicit Q-Learning / Proximal Policy Optimization / Soft Actor-Critic** — Stage 2 RL overlay candidates gated behind ML validation. |
| **CUSUM** | **Cumulative Sum Control Chart** — Sequential detector firing when live expectancy drifts below backtest/shadow expectation. |
| **DDPI / eDIS** | **Demat Debit and Pledge Instruction / Electronic Delivery Instruction Slip** — Authorizations required before automated `CNC` sell execution. |
| **DSR / MinTRL / PBO** | **Deflated Sharpe Ratio / Minimum Track Record Length / Probability of Backtest Overfitting** — Multiple-testing overfitting filters ([Doc 02 §5](02-training-algorithm-prism-qd.md)). |
| **ECE / GT-Score / ONC** | **Expected Calibration Error / Goodness-of-Trend Score / Optimal Number of Clusters** — Secondary calibration and clustering diagnostics. |
| **GRPO / GSPO** | **Group Relative Policy Optimization / Group Sequence Policy Optimization** — Stage 2 policy-gradient candidates for sequence overlays. |
| **GTT** | **Good Till Triggered** — Broker-side conditional trigger order needed for overnight `CNC` stop protection ([Doc 05](05-risk-engine-capital-preservation.md)). |
| **IOC / TIF / BBO / L2** | **Immediate-or-Cancel / Time-in-Force / Best Bid-Offer / 5-Level Market Depth** — Execution order semantics and depth schemas (`v2_ohlcv_l2`). |
| **L1 / L2 / L3 / TBT** | **Market Data Feed Tiers** — Top-of-book (`L1`), 5-level depth (`L2`), full order-book / Tick-by-Tick (`L3`/`TBT`). |
| **LTCG / STCG** | **Long-Term / Short-Term Capital Gains** — Indian delivery equity tax brackets (`12.5%` >1yr / `20%` <=1yr; distinct from Sec 43(5) `MIS` speculative income). |
| **MAP-Elites / PRISM-QD** | **Multi-dimensional Archive of Phenotypic Elites** — Quality-Diversity archive engine deferred to Stage 2 expansion ([Doc 02](02-training-algorithm-prism-qd.md)). |
| **MIS** | **Margin Intraday Square-off** — Cash-backed intraday equity product forced-closed by broker RMS at `15:20–15:25 IST` (bot flattens at `15:15 IST`). |
| **MTF / NRML** | **Margin Trading Facility / Normal Carry-Forward** — Leveraged / derivatives product types permanently blocked by `DEBT_INVARIANT`. |
| **MVC / ZDR / NVFP4** | **Model-View-Controller / Zero-Data-Retention / NVIDIA 4-bit Floating Point** — Pattern/privacy/quantization terms referenced in Stage 2 router infrastructure. |
| **ORB / VWAP / EMA** | **Opening Range Breakout / Volume-Weighted Average Price / Exponential Moving Average** — Core Stage 1 MVP deterministic signal primitives. |
| **RMS / SEBI** | **Risk Management System / Securities and Exchange Board of India** — Broker liquidation engine and statutory market regulator. |
| **SPA / WFE** | **Hansen Superior Predictive Ability test / Walk-Forward Efficiency** — Data-snooping hypothesis test and out-of-sample stability ratio. |
| **WAL** | **Write-Ahead Log** — Crash-safe durable intent state (`PENDING_SUBMIT`, `ACKED`) persisted before network dispatch ([Doc 04 §9](04-trading-harness-simulator.md)). |

---

## 7. Implementation Sequence Summary

1. **Phase 0 (Research Approval Sign-Off)**: Complete this review suite across `01`–`09`, sign off on `PR-0` gate criteria, provision lean `< ₹2,000/mo` `ap-south-1` VPS + TrueData/GFDL historical research pack.
2. **Phase 1 & Stage 1 MVP (`PR-1` through `PR-7`)**: Fix the **9 P0** and **8 P1** codebase defects ([`06 §1`](06-codebase-audit-and-roadmap.md)), apply additive schema (`09 §3`), ship deterministic OHLCV `StrategyRunner` + `RiskGovernor` + `ZerodhaNSECostModel` + `SimBroker` (Modes 1–3) + `KiteLiveBroker` (`app/execution/broker_kite.py`, Mode 4 Stage 1 Canary).
3. **Go / No-Go Alpha & Capital Gate**: Require `>= 20` profitable live shadow sessions (`<= 1.35×` slip) AND `>= ₹15L–₹25L+` active capital (or `<= 0.15%/mo` AI/data spend ceiling) before unlocking Stage 2.
4. **Stage 2 Conditional Expansion (`PR-8` through `PR-15`)**: Enable weekly/event `ModelRouter` (`ADR-008`), PRISM-QD/L2 overlays, 500-bot Arena, and live `CNC` DDPI support.
