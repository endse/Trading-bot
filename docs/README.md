# Trading-Bot Architecture Blueprint & Documentation Hub

> **Repository State:** Day 1 Market-Data FastAPI + Redis + PostgreSQL foundation ([`app/main.py`](../app/main.py), [`storage/postgres/schema.sql`](../storage/postgres/schema.sql)) extended with an end-to-end **PRISM-QD**, **3-Tier Compile-Don't-Prompt**, and **10-Layer Capital-Preservation** architecture blueprint grounded in verified **December 2026** Indian market microstructure, SEBI/Zerodha Kite Connect rules, and frontier AI/ML economics.

---

## 1. Executive Summary: Locked Architecture Decisions (D1–D6)

| Decision | Locked Choice | Canonical Specifications & Quantitative Guards |
|---|---|---|
| **D1. Target Segment & Cadence** | **Long-Only `1×` Cash-Backed NSE Equity Intraday (`MIS`)**, plus optional Swing (`CNC`) sleeve | Universe: 10 liquid NIFTY large-caps ([`app/config.py`](../app/config.py)). Target cadence: **5–15 selective round-trip trades/day** on **5m–30m** horizons. Post-April 2026 Zerodha/NSE explicit fees: `MIS` `3.55 bps` floor (`₹26.57 / 10.63 bps` @ `₹25k`, `₹82.68 / 8.27 bps` @ `₹1L`, `₹224.61 / 4.49 bps` @ `₹5L`; `~12–18 bps` all-in w/ spread); `CNC` `22.25 bps + ₹15.34 DP` (`₹237.82 / 23.78 bps` @ `₹1L`); Futures `0.05%` sell STT (`5.66 bps` floor); Options `0.15%` sell STT (`23.71+ bps` floor). Proves "hundreds of trades/min" hits Kite's `400 OPM` / `5,000 orders/day` cap and drains equity in minutes. |
| **D2. Capital-Preservation Risk Posture** | **Strict Capital Preservation & Mathematical Zero-Debt** | **Zero Debt (`Cash >= 0`, `Equity >= 0`)** enforced by construction (`1×` long-only equity, zero shorting or T+1 upper-circuit short-delivery auction risk, atomic pre-trade `cash + max_RT_cost + ₹500 buffer` lock, Postgres `CHECK (cash >= 0)`, collared `LIMIT` orders). **Zero loss per trade is impossible**; mitigated via non-bypassable **10-layer deterministic `RiskGovernor`**: `95%` ratcheting CPPI floor (`0.97 × HWM`), `-1.0%` daily kill-switch, `-3%` half-size / `-5%` hard drawdown halt, `+0.5R` breakeven lock (`entry + RT_cost + 1 tick`), `>= 3.0×` RT cost edge gate, `3` losses -> `45m` cooldown + `0.5×` size, client rate cap `<= 5 OPS` (below SEBI `10 OPS`), mandatory `15:15 IST` MIS flatten ahead of Zerodha `15:25 IST` (`₹59` penalty), plus optional **Two-Bucket Yield-Funded Sleeve** (`95%` T-Bills/Liquid ETF + `5%` active sleeve). |
| **D3. Training Algorithm (`PRISM-QD`)** | **Predictive Regime-conditioned Inference & Semantically-guided MAP-Elites Quality-Diversity** | Fuses **Idea A** (Cost-Adjusted Triple-Barrier labels, Calibrated LightGBM/ONNX Meta-Labeler `< 1 ms`, L2 OBI/Micro-Price/OFI from `Tick.depth`, 6-regime HMM/LGBM + Parkinson vol forecaster; Phase 2 IQL/GRPO) with **Idea B** (MAP-Elites / CMA-MAE / `GoAnt` label-free behavioral archive + Frontier LLM offline Explorer/Connector mutators + CMA-ES continuous refinement, `<= 10` free numeric genes, AST depth `<= 3`, `CASH_ONLY` sentinel per cell). Protected by a **7-Stage Anti-Overfitting Gate**: Purged & Embargoed K-Fold, `N=10, k=2` CPCV (`9` OOS paths), WFO (`WFE >= 0.50`) + Untouched Holdout Vault, per-period `DSR >= 0.95` (ONC clustering), CSCV `PBO < 0.20`, Hansen `SPA p < 0.05` + Circular-Shift `p < 0.05`, and 1,000-draw MC stress. |
| **D4. Multi-Model Architecture** | **3-Tier Compile-Don't-Prompt** via Dual-Protocol `ModelRouter` | **Tier 1 (Offline Slow Brain):** `Claude Opus 5.5` (`$4/$20`), `Claude Fable 5.2` (`$8/$40` — public coding/finance sibling of restricted `Claude Mythos 5.2`), `GPT-6.2 Sol` (`$2/$10`), `Gemini 4 Carbon` (`$4/$20`) (~10 calls/day). **Tier 2 (Intraday Async Control):** `TypeSafe Jev 1.16.0` (`$0.042/M in / $0 out`, US-only until mid-Jan 2027, strict Python pre-bucketing, pinned `jev-1.16.0`), `Google gemini-decision-2` (`$0.10/M in / $0 out`), open-weight `NVIDIA Nemotron 3.5 Decision 8B`, fast LLM fallbacks (`Haiku 5.5`, `GPT-6 Luna`, `Flash-Lite`, Cerebras/Groq); writes Redis `RegimeOverlay` (`180s` TTL -> `FAIL_SAFE_HOLD`). **Tier 3 (Tick Reflex):** Compiled DSL AST + ONNX (`< 1 ms`, `₹0/tick`). Total API spend `~₹193–₹212/day` (`~₹4,050–₹4,450/mo`), with `LIVE_RECORD` / `REPLAY_STRICT` / `MOCK_DETERMINISTIC` / `SHADOW_COMPARE` cache modes and PIT anti-leakage guard. |
| **D5. Unified Harness & 2026 NSE Simulator** | **Single `Policy` Protocol Across Modes 1–4** | Mode 1 Backtest (2-stage vectorized + event replay), Mode 2 Evolutionary Arena (50–500 bots with shared `FeatureEngine` fan-out), Mode 3 Live-Tick Shadow Paper (+ L2 Parquet capture), Mode 4 Live Capital (`KiteLiveBroker`, hard-disabled by default). Realistic `SimulatedBroker`: `pykiteconnect >= 5.2.2`, Apr-2025/2026 price-tiered tick sizes (`<₹250: 0.01`, `₹250–1k: 0.05`, `₹1k–5k: 0.10`), min-heap latency (`50–500 ms`), 5-level `MODE_FULL` depth sweep (`35%` cap), FIFO queue, Sep-2026 Pre-Open + `09:15–15:30` continuous + Dec 7, 2026 CAS (`15:30–15:40`), LC/UC locks, and chunked `<= 3 req/s` historical backfill. |
| **D6. Safety, SEBI Compliance & Promotion Gate** | **AWS Mumbai Static IP + 4-Lock Live Unlock + Automated Promotion Proof** | Complies with **1 Apr 2026** SEBI retail algo mandate (static IPv4/IPv6 in `ap-south-1`, `<= 10 OPS` threshold, `market_protection`, `NSE/INSP/77559` undertaking, `06:00 IST` daily Kite OAuth+2FA refresh). Live execution requires **4 simultaneous locks** (`LIVE_TRADING_ENABLED=true`, `LIVE_CAPITAL_CAP_INR`, Redis TTL `LIVE_UNLOCK_TOKEN`, `mode="live"`), a passing `promotion_proofs` record (`>= 15–20` live shadow NSE sessions, `>= 50` RT trades, `>= 2` vol regimes, `1.5×–2.0×` stressed CPCV/DSR, `0` hard risk violations, slippage drift `<= 1.35×–1.5×`), staged Canary ramp (`10% -> 25% -> 50% -> 100%`), and `15s` broker reconciliation (`qty != 0` or `cash > ₹10` -> instant `HALT`). |

---

## 2. End-to-End 3-Tier Architecture

```mermaid
flowchart TB
    subgraph T1["Tier 1: Offline Slow Brain (Pre-Market 08:15 / EOD 15:45 / Weekend)"]
        direction LR
        M1["Frontier Models\nOpus 5.5 | Fable 5.2 | GPT-6.2 Sol | Gemini 4 Carbon"]
        R1["Daily Playbook, Trade Post-Mortem\n& StrategyGenome Explorer/Connector"]
        V1["7-Stage Anti-Overfitting Gate\n(Purged CV, CPCV, DSR >= 0.95, PBO < 0.20, SPA, MC)"]
        M1 --> R1 --> V1
    end

    subgraph T2["Tier 2: Intraday Async Control Plane (1m-15m / Event-Driven)"]
        direction LR
        BKT["Python Feature Bucketer\n(Zero Raw Arithmetic in Prompts)"]
        M2["System-One & Fast Cloud Tier\nJev 1.16.0 | Gemini Decision 2 | Nemotron 8B | Haiku 5.5"]
        BKT --> M2
    end

    subgraph STATE["Shared Durable & Hot State"]
        PG[("PostgreSQL (17 Tables)\ncandles_* | genomes | runs | trades\nrisk_events | llm_decisions | promotion_proofs")]
        RD[("Redis Hot State (TTL Fail-Safe)\nmarket:{symbol} | overlay:{symbol} (180s)\nactive_genome:{regime} | killswitch:global")]
    end

    subgraph T3["Tier 3: Real-Time Compiled Execution Reflex (< 1 ms Local, ₹0/tick)"]
        direction LR
        FEED["KiteTicker MODE_FULL / Replay\n-> MarketDataService -> FeatureEngine"]
        COMP["Compiled StrategyGenome DSL\n+ LightGBM/ONNX Meta-Labeler"]
        RISK["10-Layer RiskGovernor (Non-Bypassable)\n95% CPPI | >= 3x Edge | +0.5R Lock | -1% Daily / -5% DD"]
        EXEC["ExecutionBroker\nSimulatedBroker (Modes 1-3) | 4-Lock KiteLiveBroker (Mode 4)"]
        FEED --> COMP --> RISK --> EXEC
    end

    V1 -->|"Validated StrategyGenome JSON"| PG
    PG -->|"Load Active Elites + Thresholds"| RD
    M2 -->|"Atomic RegimeOverlay (Timeout -> FAIL_SAFE_HOLD)"| RD
    RD -->|"0 ms In-Memory Sync"| COMP
    EXEC -->|"Orders, Fills, Daily PnL & Risk Audit"| PG
    PG -->|"EOD Shadow/Live Telemetry"| M1
```

---

## 3. Core Glossary

| Term | Expansion & Exact Role in Trading-Bot |
|---|---|
| **PRISM-QD** | *Predictive Regime-conditioned Inference & Semantically-guided MAP-Elites Quality-Diversity*: the bot's core hybrid training loop combining calibrated ML world-model prediction (Idea A) with LLM-guided QD evolution of bounded strategy genomes across regime niches (Idea B). |
| **System One** | Discriminative, non-generative decision models (`TypeSafe Jev 1.16.0`, `Google gemini-decision-2`, `NVIDIA Nemotron 3.5 Decision`) that return typed booleans, choices, or rubric probabilities in a single forward pass with zero decoded text (`$0` output tokens). |
| **CPPI** | *Constant Proportion Portfolio Insurance*: dynamic capital allocation rule setting a ratcheting equity floor `F_t = max(F_{t-1}, 0.95 * C_0, 0.97 * HWM_t)` and scaling max active exposure by `m * max(0, E_t - F_t)`, collapsing smoothly to 100% CASH near the floor. |
| **CPCV** | *Combinatorial Purged Cross-Validation*: evaluates `S(N, k) = C(N, k)` purged & embargoed train/test splits to assemble `phi(N, k) = C(N-1, k-1)` complete non-overlapping OOS backtest paths (`N=10, k=2` yields `45` splits / `9` OOS paths). |
| **DSR** | *Deflated Sharpe Ratio*: Bailey & López de Prado multiple-testing correction adjusting per-period Sharpe for non-normal skewness/kurtosis and the expected maximum noise Sharpe across `N_eff` effective independent evolutionary trials (gate: `DSR >= 0.95`). |
| **PBO** | *Probability of Backtest Overfitting*: CSCV estimate across `C(16, 8) = 12,870` symmetric splits measuring how often the in-sample winner ranks below the out-of-sample median (gate: `PBO < 0.20`). |
| **CAS** | *Closing Auction Session*: NSE's `15:30–15:40 IST` closing call auction (revised **7 Dec 2026**) covering all F&O-enabled cash equities (including all 10 default symbols in [`app/config.py`](../app/config.py)); bot remains flat/no-order during CAS. |
| **MIS / CNC** | Zerodha product codes: **MIS** (*Margin Intraday Square-off*, traded strictly `1×` cash-backed long-only here and force-flattened by `15:15 IST` before Zerodha's `15:25 IST` `₹59` auto-square-off) vs **CNC** (*Cash and Carry* equity delivery). |
| **OBI / OFI** | *Order-Book Imbalance* (static depth imbalance across 5 `MODE_FULL` levels) and *Order Flow Imbalance* (dynamic changes in bid/ask queue sizes across additions, cancellations, and trades); drives micro-timing and meta-labeling. |
| **WFE / SPA** | *Walk-Forward Efficiency* (`OOS Return / IS Return >= 0.50`) and *Hansen's Superior Predictive Ability* bootstrap test (`p < 0.05` against CASH benchmark with consistent recentering). |

---

## 4. Documentation Index & Recommended Reading Order

| Order | Document | Scope & Audience |
|---:|---|---|
| **0** | [`docs/README.md`](./README.md) *(this file)* | Executive D1–D6 alignment, 3-Tier Mermaid diagram, glossary, reading order, and Phase 1–5 summary |
| **1** | [`docs/01-market-microstructure-kite-sebi.md`](./01-market-microstructure-kite-sebi.md) | Late-2026 Kite Connect v3 limits (`10 OPS`, `400 OPM`, `5,000/day`), sandbox, SEBI `1 Apr 2026` static-IP/`NSE/INSP/77559` compliance, NSE Pre-Open/CAS/tick sizes, and post-April 2026 fee & HFT ruin proof |
| **2** | [`docs/05-risk-engine-capital-preservation.md`](./05-risk-engine-capital-preservation.md) | Zero-Debt vs Zero-Loss mathematical boundary, `95%` ratcheting CPPI + Two-Bucket Yield Sleeve, non-bypassable 10-layer `RiskGovernor`, `+0.5R` BE lock, and 4-Lock Promotion Proof Gate |
| **3** | [`docs/04-trading-harness-simulator.md`](./04-trading-harness-simulator.md) | Unified `Policy` / `ExecutionBroker` / `PortfolioLedger` contracts, Modes 1–4 runner, L2 5-level `SimulatedBroker`, min-heap latency, 2026 NSE SessionFSM, LC/UC locks, and chunked backfill |
| **4** | [`docs/02-training-algorithm-prism-qd.md`](./02-training-algorithm-prism-qd.md) | Deep critique of Idea A & Idea B, full 4-loop **PRISM-QD** algorithm, bounded `StrategyGenome` DSL, Pareto + Plateau fitness, and 7-stage statistical validation protocol |
| **5** | [`docs/03-multi-model-architecture.md`](./03-multi-model-architecture.md) | Late-2026 model catalog (`Opus 5.5`, `Fable 5.2` vs `Mythos 5.2`, `GPT-6.2 Sol`, `Gemini 4 Carbon`, `Jev 1.16.0`, `gemini-decision-2`, `Nemotron 3.5`), Mumbai RTT & token economics, and dual-protocol `ModelRouter` |
| **6** | [`docs/06-codebase-audit-and-roadmap.md`](./06-codebase-audit-and-roadmap.md) | Line-verified audit of all 8 P0 & 5 P1 bugs/gaps, zero-breakage test migration, target `app/` layout, REST & Redis contracts, and Phase 1–5 PR plan |
| **7** | [`docs/07-operations-runbook.md`](./07-operations-runbook.md) | Production deployment on AWS Mumbai `ap-south-1`, daily IST schedule (`06:00` OAuth -> `15:45` EOD), emergency kill-switch, broker reconciliation triage, and Canary live unlock/disarm |

---

## 5. Phase 1–5 Delivery Summary

1. **Phase 1 — Market-Data & DB Fixes (PR-1..PR-3):** Fix all 8 P0 & 5 P1 bugs (`delta(volume_traded)`, token WS subscription, UTC timestamp normalization, clock injection removing the 7-day `FRESH` bypass, `.env` loading, `kiteconnect >= 5.2.2`, `lifespan`, pooled `PostgresHarnessStore`, additive `instruments` migration, real `<= 3 req/s` [`scripts/backfill.py`](../scripts/backfill.py)).
2. **Phase 2 — 2026 NSE Simulator & 10-Layer Risk Engine (PR-4..PR-7):** Build `app/sim/`, `app/risk/`, `app/harness/` Mode 1 backtester, exact post-Apr 2026 `ZerodhaNSECostModel`, 5-level `SimulatedBroker`, `Decimal` zero-debt `PortfolioLedger`, and 10-layer `RiskGovernor`.
3. **Phase 3 — Loop 1 World Model & 3-Tier `ModelRouter` (PR-8..PR-10):** Build incremental OBI/OFI `FeatureEngine`, Triple-Barrier + Calibrated LightGBM/ONNX Meta-Labeler, Regime+Vol HMM/ONNX, `ModelRouter` with `REPLAY_STRICT` CI determinism, and TTL-protected Tier-2 `RegimeOverlay`.
4. **Phase 4 — PRISM-QD Evolution & Live-Tick Shadow Arena (PR-11..PR-13):** Build MAP-Elites/CMA-MAE archive, isolated Explorer/Connector/Exploiter workers, 7-stage statistical gate (`DSR >= 0.95`, `PBO < 0.20`, `SPA p < 0.05`, 1,000-draw MC), 50–500 bot Mode 2 Arena, and Mode 3 Live-Tick Shadow Paper + L2 Parquet recording.
5. **Phase 5 — Promotion Proof Gate & Canary Live Execution (PR-14..PR-15):** Build `PromotionProofEvaluator`, 4-lock `KiteLiveBroker`, `15s` reconciliation divergence halt, staged `10% -> 25% -> 50% -> 100%` Canary ramp, CUSUM drift demotion, and optional Phase 2+ IQL/GRPO extensions.

See [`docs/06-codebase-audit-and-roadmap.md`](./06-codebase-audit-and-roadmap.md) for exact PR scopes, file paths, and acceptance gates.
