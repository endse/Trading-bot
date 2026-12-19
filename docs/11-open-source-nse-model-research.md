# 11 — Open-Source NSE Model Research & Locked Stage 2 Local ML Stack

> **Document Suite**: [Documentation Hub](./README.md) · **Related**: [01 — Market Microstructure & SEBI](./01-market-microstructure-kite-sebi.md) · [02 — Forecasting, Strategy-Training & Validation](./02-training-algorithm-prism-qd.md) · [03 — Multi-Model Architecture (Future)](./03-multi-model-architecture.md) · [04 — Trading Harness & Simulator](./04-trading-harness-simulator.md) · [05 — Risk Engine & Capital Preservation](./05-risk-engine-capital-preservation.md) · [06 — Codebase Audit & Backlog](./06-codebase-audit-and-roadmap.md) · [07 — Operations Runbook](./07-operations-runbook.md) · [08 — Historical Data, Licensing & TCO](./08-historical-data-licensing-and-tco.md) · [09 — Database Schema & ADRs](./09-database-schema-and-adr.md) · [10 — Operator Interface Spec](./10-operator-interface-spec.md)
>
> **Scope & Activation Gate (`ADR-001` / `ADR-006` / `ADR-008`) — ZERO ML/LLM RUNTIME DEPENDENCY IN STAGE 1**:
> - **Stage 1 MVP (`₹0/mo` ML/LLM):** Executes the 5 deterministic OHLCV rule baselines in [`app/harness/baselines.py`](../app/harness/baselines.py) inside Mode 3 live-tick shadow trading with the 10-layer [`RiskGovernor`](../app/risk/governor.py).
> - **Stage 2 Local ML (`PR-8`, `₹0/mo` marginal API cost):** Activates the locked open-source local model stack specified below **strictly behind** the 7-stage statistical firewall ([`app/validation/`](../app/validation/)) and `>= 20`-session Mode 3 forward live-tick shadow proof (`ADR-006`). No pre-trained community Buy/Sell checkpoint may bypass validation or place live orders directly.

---

## 1. Executive Verdict: Why NSE Microstructure & Costs Decide Model Selection

Choosing an open-source model for Indian NSE cash equities is governed more by **post-April 1, 2026 transaction friction, regulatory rate limits, and noise-to-signal ratio** than by raw deep-learning parameter count:

1. **Transaction-Cost Wipeout:** Under Zerodha's post-April 2026 fee schedule ([Doc 01](./01-market-microstructure-kite-sebi.md)), round-trip friction is **`~12–18 bps` for `MIS`** (`@ ₹1L` notional; `~15–21 bps @ ₹25k`) and **`~28–34 bps` for `CNC`**. Empirical 2024–2026 NSE ML studies show that even `~10 bps`/trade friction turns high-turnover directional models net negative. Only **low-turnover, selective systems** (`5–15` `MIS` trades/day, `5m–30m` holding horizons, **`>= 3.0×` RT cost hurdle**) combined with regime and volatility filtering survive out-of-sample.
2. **Hard Retail Broker & SEBI Limits:** Zerodha Kite Connect caps throughput at **`10 OPS` / `400 orders/min` / `5,000 orders/day`**, and SEBI's retail algo framework enforces exchange registration at `10 OPS` plus static IP whitelisting. This rules out high-frequency tick-churn RL or uncalibrated scalpers.
3. **Tabular Resilience Over Vanilla Sequence Models:** On noisy intraday equity bars, **gradient-boosted decision trees (`LightGBM`, `Qlib DoubleEnsemble`)** remain the most reliable, fastest, and most overfit-resistant tabular workhorse—outperforming unadapted Transformers and matching or beating LSTMs on risk-adjusted net returns when paired with stationary features and dynamic stops.
4. **Public Cautionary Proof (`Trade-Intelix/nse-swing-trading-lightgbm`):** Even a well-structured Hugging Face NSE swing model trained on 5 years (May 2021 – May 2026) of NSE large-caps (`RELIANCE.NS`, `TCS.NS`, `INFY.NS`, `HDFCBANK.NS`, `ICICIBANK.NS`, `WIPRO.NS`, `AXISBANK.NS`, `SBIN.NS`) plus `^NSEI` and `^INDIAVIX` reports only **`37.8%` 3-class accuracy** (`Macro F1: 0.370`) on 80/20 chronological holdout + 5-split `TimeSeriesSplit`:

| Class | Precision | Recall | F1-Score | Operational Takeaway |
|---|---|---|---|---|
| **SELL** | `0.329` | `0.352` | `0.340` | Raw 3-class directional precision barely exceeds random `33.3%` |
| **HOLD** | `0.496` | `0.441` | `0.467` | Dominant signal is abstention (`CASH`) |
| **BUY** | `0.292` | `0.315` | `0.303` | Cannot clear `28–34 bps` `CNC` RT costs blindly |

> [!WARNING]
> **Locked Policy:** Community pre-trained Buy/Sell checkpoints on Hugging Face must **never** be wired directly to order execution. Use open-source **architectures trained locally on our exact [`OHLCVFeatureEngine`](../app/harness/features.py)** for trade gating, and restrict pre-trained foundation/NLP models strictly to **fail-open async priors or risk vetoes**.

---

## 2. Audited Open-Source Model Landscape & License Matrix (Dec 2026)

| Tier | Model / Framework | Category & Specs | License & Commercial Safety | NSE Strengths | Known Limits / Failure Modes | **Locked Verdict in `Trading-bot`** |
|---|---|---|---|---|---|---|
| **A** | **`LightGBM`** + **`ONNX Runtime`** | GBDT tabular classifier/regressor exported to ONNX | **`MIT`** (clean commercial) | Blazing CPU speed, handles non-linear tabular/regime interactions, `< 1.5 ms` ONNX inference, zero train/serve skew | Overfits noisy intraday data without `PurgedKFold` / strong regularization & sample-uniqueness weights | **LOCKED PRIMARY (`PR-8a`):** Stage 2 Meta-Labeler $q_t = \mathbb{P}(\Pi_{\text{net}} > 0 \mid \mathbf{x}_t, s_t)$ on Cost-Adjusted Triple-Barrier labels (`>= 3.0×` Zerodha RT fees) |
| **A** | **`Microsoft Qlib DoubleEnsemble`** *(note: `MASTER` / `TRA` research-only)* | Iterative sample-reweighting + feature-subspace GBDT ensemble | **`MIT`** (clean commercial) | Explicitly built to fight financial concept drift and sample-selection bias; typically lifts OOS Sharpe over vanilla `LightGBM` on volatile NIFTY names | Heavier training time than single `LightGBM` (still fast on 16 CPU cores); `MASTER`/`TRA` require heavy GPUs and large cross-sectional data | **LOCKED PRIMARY (`PR-8a`):** Upgrade/benchmark alongside vanilla `LightGBM` inside `CPCV(10, 2)`; keep `MASTER`/`TRA` as Stage 2+ cross-sectional research only |
| **A** | **`GARCH` / `Parkinson EWMA` + 6-State `HMM`** | Volatility & latent regime estimator (`BSD`/`MIT` Python stack) | **`BSD` / `MIT`** (clean commercial) | Volatility persistence ($R^2 \approx 0.3\text{–}0.6$); drives deterministic rule routing & position sizing | Does not predict trade direction directly | **LOCKED PRIMARY:** Regime posterior over `RegimeState` (`TREND_LOWVOL`, `TREND_HIGHVOL`, `MEANREV_LOWVOL`, `MEANREV_HIGHVOL`, `CHOP_FLAT`, `SHOCK_EVENT`) feeding Layer 3/6 |
| **B** | **`NeoQuasar/Kronos`** (`shiyu-coder/Kronos`, AAAI 2026) | Decoder-only K-line (OHLCV) foundation model w/ BSQ tokenizer (`12B+` K-lines, `45+` exchanges): `mini` (`4.1M`, ctx `2048`), `small` (`24.7M`, ctx `512`), `base` (`102.3M`, ctx `512`), `large` (`499.2M`, weights restricted) | **`MIT`** (clean commercial for open checkpoints) | Purpose-built for OHLCV candlesticks; paper reports `+93%` RankIC vs general TSFMs / `-9%` MAE on volatility; ships Qlib `finetune/` + `qlib_test.py`; community NSE fine-tune `andreiramani/kronos-ft` exists | Autoregressive token sampling is too slow for raw sub-second tick loops; pre-trained weights carry historical lookahead (`ADR-006`) | **LOCKED OPTIONAL (`PR-8b`):** Async `5m`/`15m` bar-close volatility & directional prior feature on RTX 4050; retained **only** if ablation clears `DSR >= 0.95` & `PBO < 0.20` |
| **B** | **`amazon/chronos-2`** & **`google/timesfm-2.5-200m-pytorch`** *(plus `FinText/TimesFM_20M_2023_Augmented`)* | General / financial-augmented time-series foundation models | **`Apache-2.0`** *(note: `TimesFM 3.0` shifted away from Apache-2.0 for self-hosted weights)* | Strong zero-shot on realized volatility & multivariate quantile bounds; covariate ICL | **`~50%` coin-flip** zero-shot on 1-step raw return direction; unadapted TSFMs lag tuned `LightGBM` during abrupt regime shifts | **OPTIONAL BENCHMARK:** Volatility/uncertainty prior benchmark against `GARCH`/`Parkinson` in `PR-8b`; never a standalone entry signal |
| **B** | **`sapt3009/AI4Invest-Indian-FinBERT`** | Indian financial sentiment (fine-tuned `ProsusAI/finbert` on `11,931` NSE/BSE headlines & chatter; 20% val split `2,387`) | **Caution — `CC-BY-NC-SA-4.0` inherited from `ProsusAI/finbert`** (card has no separate license override) | Tailored to Indian market phrasing; Bullish/Bearish/Neutral logits | **Non-commercial (`NC`) restriction** blocks clean commercial redistribution; no PIT filing history built in | **PERSONAL R&D ONLY:** Prototype Layer-3 NSE/BSE filing shock veto; do **not** treat as commercial-clean |
| **B** | **`Vansh180/FinBERT-India-v1`** & **`kdave/FineTuned_Finbert`** | Indian news sentiment (`7,451` headlines: `76.8%` acc, `76.4%` F1; `kdave` built on `yiyanghkust/finbert-tone`) | **Undeclared** *(audit upstream repo terms before commercial use)* | Compact encoder footprint (`~0.5 GB` FP16); fast headline scoring | Missing explicit license metadata; synthetic/LLM-assisted label noise | **PERSONAL R&D / AUDIT ONLY:** Reference baseline for headline shock classification |
| **B** | **`DeBERTa-v3` (`MIT`) / `ModernBERT` (`Apache-2.0`)** *(or local `Qwen 3.5-4B` / `Gemma 4`)* | Commercial-clean base encoders / SLMs fine-tuned on `raeidsaqur/NIFTY` + PIT NSE filings | **`MIT` / `Apache-2.0`** (verify dataset terms separately) | Fully clean licensing for production / commercial deployment; strong headline classification once fine-tuned | Requires labeled PIT NSE/BSE filing dataset and fine-tuning pass | **LOCKED COMMERCIAL-CLEAN PATH (`PR-8b`):** Preferred long-term local Layer-3 filing veto encoder |
| **C** | **`Trade-Intelix/nse-swing-trading-lightgbm`** | Community NSE 5-day swing LightGBM (`8` large-caps + `^NSEI` + `^INDIAVIX`) | Undeclared | Useful feature-idea reference (India VIX, Nifty log returns, rolling beta) | `37.8%` 3-class acc (`BUY` P=`29.2%`), 5-day `CNC` swing vs intraday `MIS`, no Zerodha cost/circuit modeling, `ADR-006` lookahead | **REJECTED for execution** (feature reference only) |
| **C** | **`tiiip/indian-stock-market-analyzer`** · **`RohithKoripelli/indian-bank-stock-models`** · **`Gokulesh/nifty-vol-trading-model`** | Community HF wavelet Transformers, banking Transformers (`BankNifty` + `USD/INR`), Nifty VRP model | Undeclared / unverified | Illustrates domain covariates (`BankNifty`, `USD/INR` FII proxy, VRP) | Four disqualifiers: (1) swing/index horizon mismatch, (2) zero April-2026 Zerodha fee/tick-tier/circuit-limit modeling, (3) `ADR-006` pre-training lookahead bias, (4) missing license metadata | **REJECTED for execution** (reference only) |

> [!NOTE]
> **Microsoft Qlib NSE Pitfalls Already Solved in `Trading-bot`:** Using `Qlib` (`dump_bin.py`, `Alpha158`) with NSE equities requires corporate-action adjustment (`RAW` vs `ADJUSTED` price continuity), strict IST trading-hour filtering (`09:15–15:30 IST`), holiday awareness, and `5%/10%/20%` circuit-limit modeling. All four are already implemented across [`scripts/backfill.py`](../scripts/backfill.py) and `app/sim/` ([Doc 04](./04-trading-harness-simulator.md)).

---

## 3. The NSE/BSE Corporate-Announcement Look-Ahead Trap (2024–2026 Empirical Finding)

A recurring failure mode in published Indian stock-market FinBERT/NLP backtests is **manufacturing fake next-day alpha through sloppy timestamp alignment**:

1. **After-Hours Filing Skew:** **`>70%`** of NSE/BSE exchange corporate announcements drop outside continuous market hours (`15:30–09:15 IST`).
2. **Spurious Calendar-Date Alpha vs. Real IC:** Joining announcements to bars by **calendar date** leaks post-close disclosures into the prior/same-day decision boundary and manufactures deceptive next-day returns (`t > 3.0`). When timestamps are aligned **strictly to the second** against the first valid tradable session close, next-session Information Coefficient (IC) collapses to **`~ -0.0001`**, because NSE prices public filings into the same session or opening auction.
3. **Locked Roles for Local Indian NLP in `Trading-bot`:**
   - **Real-Time Intraday Layer-3 Shock Veto (`09:15–15:15 IST`):** Score incoming NSE/BSE announcements within seconds and set `RegimeOverlay(veto_active=True)` (`risk_scale = 0.0`) on material negative shocks.
   - **Pre-Market Gap / Event Screening (`08:30–09:00 IST`):** Flag overnight material filings (`results`, `auditor`, `SEBI`, `pledge`, `block deal`) before the opening auction so high-risk symbols are held in `CASH` or throttled.
   - **Explicitly Excluded:** Naive next-day close-to-close sentiment trading based on calendar-date joins.

---

## 4. Locked Best-Fit Architecture & Verified Workstation Hardware Sizing

Hardware verified directly on the active development workstation:
- **CPU:** 13th Gen Intel Core `i7-13700HX` (**16 cores / 24 threads**)
- **RAM:** **16 GB** (`15.7 GB` usable)
- **GPU:** **NVIDIA GeForce RTX 4050 Laptop GPU** (**6,141 MiB / 6 GB VRAM**, driver `596.36`)

This hardware comfortably hosts the entire **zero-API-cost (`₹0/mo`)** Stage 2 local ML stack with **strict process isolation** between the hot tick reflex path and async GPU workers:

| Execution Lane | Device | Model / Component | Est. Memory / VRAM | Target Latency / Cadence | Failure Policy |
|---|---|---|---|---|---|
| **Tier 3b — Hot Tick Reflex** | CPU (in-process) | Compiled `StrategyGenome` AST + `LightGBM` / `DoubleEnsemble` ONNX Meta-Labeler + 10-layer [`RiskGovernor`](../app/risk/governor.py) | `< 100 MB` RAM *(est.)* | **`< 1.5 ms`/eval** on every tick/bar; full 45-fold `CPCV(10, 2)` trains in `< 30 s` on 16 cores *(est.)* | Deterministic fail-closed (`CASH` on error) |
| **Tier 2-Local — Async Bar-Close Prior** | RTX 4050 (6 GB) | Optional `NeoQuasar/Kronos-small` (`24.7M`, `MIT`) or `Kronos-base` (`102.3M`, `MIT`) | `~< 0.4 GB` (`small`) / `~< 1.0 GB` FP16 (`base`) VRAM *(est.)* | Async `5m`/`15m` bar close (`predict_batch` across `10` symbols) | **Fail-open Redis TTL** (`max(2.5 × bar_interval, 180s)`) |
| **Tier 2-Local — Async Filing Veto** | RTX 4050 (6 GB) | Local `ModernBERT` / `DeBERTa-v3` (`PR-8b`, commercial-clean) or `AI4Invest-Indian-FinBERT` (personal R&D only) | `~0.5 GB` FP16 VRAM *(est.)* | Event-driven (`~5–15 ms`/headline on GPU, *est.*) | **Fail-open Redis TTL** to deterministic Layer-3 quant guards (`regime_conf`, `vol_z`, `spread`) |

> [!TIP]
> **VRAM Budget Headroom:** Even running `Kronos-base` (`~1.0 GB` FP16 est.) and a local FinBERT/`ModernBERT` encoder (`~0.5 GB` FP16 est.) concurrently leaves **`> 4 GB` VRAM headroom** on the RTX 4050 (6 GB) for batched inference and desktop display overhead. *(All memory and timing figures above are engineering estimates to be benchmarked empirically during `PR-8a`/`PR-8b`.)*

```mermaid
flowchart TB
    subgraph T2L["Tier 2-Local: Async GPU Workers (RTX 4050 6 GB | ₹0/mo | Isolated Process)"]
        direction LR
        BARS["Closed 5m / 15m OHLCV Bars\n(10 NSE Symbols)"] --> KRONOS["Optional NeoQuasar/Kronos-small (MIT)\nAsync Vol & Return Prior"]
        NEWS["Timestamped NSE/BSE Filings\n(08:30 Pre-Market & 09:15-15:15 IST)"] --> NLP["Local Indian NLP Veto Encoder\n(ModernBERT/DeBERTa-v3 | R&D: Indian-FinBERT)"]
    end

    subgraph RD["Redis Hot State (Fail-Open TTL Boundary)"]
        PKEY["harness:prior:{symbol}\nTTL = max(2.5 * bar_interval, 180s)"]
        VKEY["harness:overlay:{symbol}\nveto_active=True -> risk_scale=0.0"]
    end

    subgraph T3B["Tier 3b: Hot In-Process Tick Reflex (CPU | < 1.5 ms | ₹0/tick)"]
        direction LR
        FEAT["OHLCVFeatureEngine\n(Shared Train/Serve Features)"] --> AST["Compiled StrategyGenome AST\n(5 Baselines -> Candidate s_t)"]
        AST --> META["LightGBM / Qlib DoubleEnsemble\n(ONNX Meta-Labeler q_t)"]
        META --> RG["10-Layer RiskGovernor\n(Defaults to L3 Quant Guards on TTL Expiry)"]
        RG --> EXEC["ExecutionBroker\n(SimBroker Mode 3 | 4-Lock KiteLiveBroker)"]
    end

    KRONOS -.->|"Fail-Open Write"| PKEY
    NLP -.->|"Fail-Open Write"| VKEY
    PKEY -.->|"Optional Feature / Fallback Neutral"| META
    VKEY -.->|"Veto Only / Fail-Open on Expiry"| RG
```

---

## 5. India-Specific Feature Extensions & Stage 2 `PR-8` Execution Roadmap

### 5.1 High-Signal NSE Covariates to Extend [`OHLCVFeatureEngine`](../app/harness/features.py)

Add these strictly causal, point-in-time covariates alongside existing bar-native features (`atr_14`, `rsi_norm`, `rel_vol`, `realized_vol_30m`, `sigma_ann`, `vol_zscore`, `vwap` deviations):

1. **India VIX (`^INDIAVIX`) Regime & Z-Score:** Rolling percentile and rate-of-change separating calm trend sessions from event/expiry shock regimes.
2. **NIFTY 50 & BankNifty Rolling Beta / Relative Strength:** Decomposes stock-specific move from index beta and flags sector-wide liquidity sweeps.
3. **USD/INR Proxy for FII Flows:** Intraday / previous-session `USD/INR` return as a macro risk-off covariate (especially impactful for banking & IT heavyweights).
4. **IST Session-Window Cyclical Encoding:** Explicit features for NSE's U-shaped volatility curve (`09:15–09:45` opening imbalance, `11:30–13:30` midday chop, `14:30–15:15` `MIS` square-off flow).
5. **Strict Turnover & Cost Hurdle Gate:** Every label and trade decision enforces `expected_move >= 3.0 × Zerodha RT cost` (`>= 36–54 bps` `MIS @ ₹1L`) and `5–15` selective trades/day.

### 5.2 Phased Implementation Roadmap

| Stage / PR | Scope | Models Activated | Promotion / Exit Gate |
|---|---|---|---|
| **Now / Monday `09:15 IST`** *(Stage 1 MVP)* | Live Kite Connect ticks in **Mode 3 Paper-Live Shadow** (`0` real money; Mode 4 4-lock disabled) | 5 deterministic baselines in [`app/harness/baselines.py`](../app/harness/baselines.py) (`₹0/mo`) | Clean shadow session telemetry, `0` risk breaches, baseline calibration log |
| **`PR-8a`** *(Stage 2 Core Local ML)* | Cost-Adjusted Triple-Barrier labeling + `LightGBM` & `Qlib DoubleEnsemble` Meta-Labeler + `ONNX` export (`< 1.5 ms` CPU) + India VIX / NIFTY / session features | **`LightGBM` + `DoubleEnsemble` (`MIT`)** + `GARCH`/`Parkinson`/`HMM` | 7-stage [`app/validation/`](../app/validation/) firewall (`WFE >= 0.50`, `CPCV` median Sharpe `>= 1.2` at `1.5×` slippage, `DSR >= 0.95`, `PBO < 0.20`, `SPA p < 0.05`) + `>= 20` Mode 3 shadow sessions |
| **`PR-8b`** *(Stage 2 Optional Async Augmentation)* | Isolated GPU worker for `Kronos-small` bar-close prior + commercial-clean local Indian filing veto (`ModernBERT`/`DeBERTa-v3` fine-tune on PIT filings; `AI4Invest-Indian-FinBERT` for personal R&D ablation only) | **`NeoQuasar/Kronos-small` (`MIT`)** + local NLP veto encoder | Strict ablation vs `PR-8a` alone: retained **only** if out-of-sample net Sharpe improves after `1.5×` friction with zero added lookahead (`ADR-006`) |

---

## 6. Verified References & Cross-Links

### Architecture Cross-References
- Microstructure, April-2026 Zerodha Fees & SEBI Limits: [01 — Market Microstructure & SEBI](./01-market-microstructure-kite-sebi.md)
- Triple-Barrier, Meta-Labeling, PRISM-QD & 7-Stage Validation: [02 — Forecasting, Strategy-Training & Validation](./02-training-algorithm-prism-qd.md)
- Tier-1/2/3 `ModelRouter` & Cloud LLM Economics: [03 — Multi-Model Architecture (Future)](./03-multi-model-architecture.md)
- Unified Harness, `SimulatedBroker` & Data Integrity: [04 — Trading Harness & Simulator](./04-trading-harness-simulator.md)
- Non-Bypassable 10-Layer `RiskGovernor`: [05 — Risk Engine & Capital Preservation](./05-risk-engine-capital-preservation.md)
- Delivery Roadmap & PR Backlog: [06 — Codebase Audit & Backlog](./06-codebase-audit-and-roadmap.md)
- Historical Data Licensing & TCO: [08 — Historical Data, Licensing & TCO](./08-historical-data-licensing-and-tco.md)
- Database Schema & ADRs (`ADR-001`–`ADR-008`): [09 — Database Schema & ADRs](./09-database-schema-and-adr.md)

### External Open-Source Repositories & Model Cards (Audited Dec 2026)
- **Kronos K-Line Foundation Model (`MIT`):** [`shiyu-coder/Kronos`](https://github.com/shiyu-coder/Kronos) · [`NeoQuasar` on Hugging Face](https://huggingface.co/NeoQuasar)
- **Microsoft Qlib (`DoubleEnsemble`, `MASTER`, `TRA`, `Alpha158`, `MIT`):** [`microsoft/qlib`](https://github.com/microsoft/qlib)
- **Time-Series Foundation Models (`Apache-2.0`):** [`amazon/chronos-2`](https://huggingface.co/amazon/chronos-2) · [`google/timesfm-2.5-200m-pytorch`](https://huggingface.co/google/timesfm-2.5-200m-pytorch)
- **Indian Financial NLP & Datasets:** [`sapt3009/AI4Invest-Indian-FinBERT`](https://huggingface.co/sapt3009/AI4Invest-Indian-FinBERT) *(inherits `ProsusAI/finbert` `CC-BY-NC-SA-4.0`)* · [`Vansh180/FinBERT-India-v1`](https://huggingface.co/Vansh180/FinBERT-India-v1) · [`raeidsaqur/NIFTY` dataset](https://huggingface.co/datasets/raeidsaqur/NIFTY)
- **Community NSE Reference Checkpoints (Not Approved for Direct Execution):** [`Trade-Intelix/nse-swing-trading-lightgbm`](https://huggingface.co/Trade-Intelix/nse-swing-trading-lightgbm)
