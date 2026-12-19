# 08 — Historical Data Options, Data Licensing, Taxation & Cost Feasibility

> **Document Suite**: [Documentation Hub](./README.md) · **Related**: [01 — Market Microstructure & SEBI](./01-market-microstructure-kite-sebi.md) · [02 — Forecasting, Strategy-Training & Validation](./02-training-algorithm-prism-qd.md) · [03 — Multi-Model Architecture (Future)](./03-multi-model-architecture.md) · [05 — Risk Engine & Capital Preservation](./05-risk-engine-capital-preservation.md) · [06 — Codebase Audit & Backlog](./06-codebase-audit-and-roadmap.md) · [09 — Database Schema & ADRs](./09-database-schema-and-adr.md)
>
> **Status**: Pre-purchase Research Approval specification (Deliverables #2, #3, and #9), calibrated for the locked **Lean Retail Validation Posture (`₹1,00,000–₹5,00,000` active capital, `< ₹2,000/month` steady-state fixed burn)**.

---

## 1. Comparison of Five Historical Data Options (Deliverable #2)

A viable research pipeline for Indian NSE equities requires multi-year intraday bars (`>= 5` years / `~1,250` trading days to satisfy Minimum Track Record Length in [02 — Forecasting & Validation](./02-training-algorithm-prism-qd.md)), clean corporate-action handling, survivorship-free constituent history, and clear exchange licensing rights.

| Dimension | 1. Zerodha Kite Connect Paid | 2. TrueData Market Data API *(Authorized NSE Vendor)* | 3. Global Datafeeds / GFDL *(Authorized NSE Vendor)* | 4. Alternative Broker APIs *(DhanHQ / Upstox / ICICI Breeze / Angel One)* | 5. NSE Data & Analytics (Direct) + NSE Official Archives |
|---|---|---|---|---|---|
| **Monthly / One-Time Cost** | `₹500/mo` *(effectively `₹0/mo` once brokerage `>= ₹500/mo` via Nov 2026 Developer Credits)* | Historical-Only: `~₹2,599/mo + 18% GST` (`₹3,067/mo`); RT-Only: `~₹2,599/mo + GST`; Combined RT+Hist: `~₹3,999/mo + GST` (`₹4,719/mo`); Velocity desktop: `₹1,699–₹3,299/mo + GST` *(7-day trial)* | Custom quote via `sales@globaldatafeeds.in`; supports one-time historical IEOD CSV/zip bundles or recurring API subscriptions *(evaluation trial available)* | **DhanHQ**: `₹499 + 18% GST` (`₹589/mo`)<br>**Upstox**: `₹0/mo`<br>**ICICI Breeze**: `₹0/mo`<br>**Angel One**: `₹0/mo` | **Direct CM Non-Display (Single Site)**: L1 `~₹23.9L/yr`, L2 `~₹32.9L/yr`, L3 `~₹34.5L/yr`, TBT `~₹51.9L/yr` (+ taxes)<br>**NSE Website Archives (Bhavcopy/CA)**: `₹0` |
| **Intraday Lookback & Granularity** | `1m` (`60d`/req), `5m` (`100d`/req), `15m` (`200d`/req), `day` (`2,000d`/req); equity `1m` back to ~2015 | Multi-year intraday `1m` + historical tick + L1/L2 snapshots (`5 req/s` tick, `10 req/s` minute) | Multi-year IEOD `1m` CSV/REST + tick archives across NSE Cash, F&O (back-adjusted futures), Currency | **DhanHQ**: `5 yr` (`90d`/poll, `5 req/s`)<br>**Upstox**: Jan 2022+ (`1 mo`/poll, `50 req/s`)<br>**Breeze**: `3 yr` incl. `1-sec` OHLC (`1,000 rows`/req, `5,000/day`)<br>**Angel**: `30d` `1m` (`8k rows`, `3 req/s`) | Direct Historical SFTP Order/Trade TBT dumps (`GB–TB` scale) via Historical Data Undertaking; NSE web archives provide EOD Bhavcopy + corporate actions only |
| **Historical L2 Order Book Depth?** | **No** (OHLCV + OI only; `MODE_FULL` 5-level depth is live WebSocket only) | **Partial / Tier-dependent** (L1/L2 snapshots & Futprint tools available on higher plans) | **Limited** (primarily tick trade/quote & IEOD bars; L2 depends on custom tier) | **No** (Breeze `1-sec` is OHLC/LTP, not 5-level depth) | **Yes** (Full L2 & L3 TBT order book; cost-prohibitive for retail) |
| **Corporate Actions (Splits / Bonuses)** | Retroactively **adjusted only** (no raw unadjusted series returned; breaks historical tick-size & price parity when mixed with raw live bars) | Vendor-maintained adjusted & raw feeds (verify exact basis on onboarding) | Supports raw and split/bonus-adjusted IEOD series | Broker-specific retroactive adjustments; unstandardized dividend treatment | Official exchange corporate-action circulars & unadjusted EOD Bhavcopy |
| **Delisted / Dropped Index Constituents (Survivorship Bias)** | **Active symbols only** (no delisted equity lookup via standard master) | Broader expired/historical coverage (verify delisted equity retention by plan) | Historical IEOD packs can include retired/expired instruments if requested | **Active symbols only** (high survivorship bias on historical backtests) | Complete authoritative exchange master & historical index constituents |
| **Backtest Storage & Paper-App Licensing** | Restricts building permanent local historical DBs and standalone paper-trading platforms; retention barred post-subscription | Authorized NSE data vendor; exchange compliance handled in subscription | Authorized NSE data vendor; exchange compliance handled in subscription | Similar retail broker T&Cs prohibiting external redistribution or independent database vending | Direct Historical Data Undertaking + Non-Display License permits internal quant backtesting |

### 1.1 Selected Strategy (Decision 3 / `ADR-003`)

To honor licensing rules while keeping steady-state monthly burn under `₹2,000/month`:

1. **Research & Multi-Year Backtest Plane (Bounded Authorized Vendor + Free NSE Archives)**:
   - Use free official NSE daily archives (Bhavcopy, corporate-action files, historical index constituent changes) combined with a **short-term (1–2 month) or one-time licensed historical intraday pack** from an NSE-authorized vendor (**TrueData** `~₹3,067` for 1 month historical pull, or a **Global Datafeeds** historical IEOD bundle) to populate the 5+ year `1m`/`5m`/`15m` OHLCV research dataset.
   - Store **both** unadjusted (`RAW`) prices (needed for accurate historical NSE price-tiered `tick_size` and fee/share-count simulation) and point-in-time cumulative adjustment factors (`corporate_actions`), alongside `universe_membership` to prevent survivorship bias.
2. **Live Execution & Ephemeral Runtime Plane (Zerodha Kite Connect Paid, `₹500/month`)**:
   - Restrict Kite Connect (`KiteTicker` `MODE_FULL` and REST) strictly to **live trading/shadow validation and ephemeral in-memory session ring buffers** (purged at EOD).
   - Persist only **non-reconstructible bot-generated telemetry** (`simulated_orders`, `fills`, `roundtrip_trades`, `daily_pnl`, `risk_events`) — never build a permanent raw Kite tick/L2 Parquet warehouse.
   - This eliminates the L2 chicken-and-egg trap: the **OHLCV-first MVP** trains and validates on 5+ years of licensed OHLCV bars with 100% train/serve feature parity against live `CandleAggregator` closed bars, while L2 `OBI`/`OFI` overlays remain strictly gated for Conditional Future Expansion (`ADR-008`).

### 1.2 Corporate Actions & Survivorship Bias Controls

- **Corporate-Action Contamination Rule**: Kite Historical API adjusts past OHLCV prices before 08:00 IST on ex-dates for splits, bonuses, rights issues, demergers, and extraordinary dividends (`> 2%` of market value). Never upsert split-adjusted historical REST candles over unadjusted live-captured candles via `ON CONFLICT DO UPDATE` without matching `price_basis` (`RAW` vs `ADJUSTED`).
- **Price-Tiered Tick Parity**: Because NSE equity `tick_size` depends on nominal share price (`< ₹250: 0.01`, `₹250–1,000: 0.05`, `> ₹1,000–5,000: 0.10`), backtesting a stock that split `1:10` in 2024 using 2026 split-adjusted 2022 prices (`₹250` instead of `₹2,500`) applies the wrong historical tick size and share quantity. `SimulatedBroker` simulates fills on `RAW` historical prices and uses `ADJUSTED` series strictly for continuous indicator/return calculation.
- **Point-in-Time NIFTY 50/100 Universe**: Backtesting strictly on the 10 current large-caps in [`app/config.py`](../app/config.py#L15-L28) introduces severe ex-post survivor bias (omitting historical dropouts such as `YESBANK`, `ZEEL`, `INDUSINDBK`, `VEDL`, `IBULHSGFIN`) and concentrates `40%` in banks plus `20%` in IT. Mode 1 multi-year evaluation must filter eligible symbols through the `universe_membership` table on `as_of_date` (see [09 — Database Schema & ADRs](./09-database-schema-and-adr.md)).

---

## 2. Data Licensing, Archival & Third-Party Usage Assessment (Deliverable #3)

*Compliance notice: This section summarizes published vendor terms and exchange circulars as of December 2026 for engineering architecture governance; it does not constitute formal legal advice. Obtain legal review before commercializing, pooling external capital, or operating across non-family accounts.*

### 2.1 Zerodha Kite Connect API Terms & Compliance Boundaries

Under Zerodha Kite Connect Terms & Conditions and NSE info-vending rules:

1. **No Permanent Historical Market Database**: Kite Connect is licensed as a personal execution and live analytical interface, not a historical data warehouse. Users may cache transient data for active strategy execution under a paid subscription, but building permanent multi-year local historical databases or retaining Kite-derived market datasets after subscription termination violates Kite Connect terms.
2. **No Redistribution or Public Display**: Broadcasting, reselling, or displaying Kite quotes or derived price feeds on public websites, Discord/Telegram bots, or multi-user apps is prohibited without a direct commercial exchange data-vending license from NSE Data & Analytics.
3. **No Standalone Mock/Paper-Trading Platforms**: Kite Connect terms prohibit using Kite feeds to power standalone virtual/paper-trading applications or trading games. Internal **Mode 3 shadow verification** is strictly an operational pre-deployment validation stage on a personal/family account leading toward Mode 4 live execution, operating on ephemeral session buffers purged at EOD.

### 2.2 NSE Data & Analytics Non-Display Licensing Boundary

- Direct exchange non-display feeds (automated execution, backtesting, risk systems without human screen display) carry domestic single-site annual fixed fees starting around `₹23.9L/year` (L1) to `₹51.9L/year` (TBT) plus taxes.
- For individual retail self-use (`<= 10 OPS`, own/immediate-family account under `NSE/INSP/77559`), procuring historical backtesting datasets through **NSE-authorized vendors (TrueData / GFDL)** and live execution quotes through a **SEBI-registered broker API (Kite Connect)** satisfies retail operational compliance without a direct `₹23.9L+` DotEx contract.

### 2.3 Third-Party Cloud LLM Data Transmission Policy *(Conditional Future Expansion Only)*

The **MVP (`Stage 1`) sends zero market data to any external LLM (`₹0/month`)**. If Conditional Future Expansion (`ADR-008`) activates Tier-1/Tier-2 cloud models (`Anthropic`, `OpenAI`, `Google Gemini Paid`, `TypeSafe Jev`, `Cerebras`, `Groq`):

1. **No Raw Market-Feed Redistribution**: Never transmit raw tick streams, 5-level `MODE_FULL` depth arrays, or raw OHLCV tables to external cloud APIs. Send only **abstracted, pre-bucketed qualitative descriptors** (`"vol_regime": "95th_pct"`, `"spread_state": "wide_2.5x"`) and **anonymized symbol tokens** (`SYM_01`..`SYM_10`) stripped of account IDs, capital balances, and personal identifiers.
2. **Zero Data Retention (ZDR) & Non-Training Contractual Terms**: Require enterprise/paid API tiers with explicit **zero training on API inputs/outputs** and minimal/zero retention (`ZDR`), avoiding free consumer tiers and disabling multi-hop aggregator routing (`OpenRouter`) unless verified ZDR endpoints are pinned.
3. **Self-Hosted Alternative**: If vendor terms or internal policy forbid forwarding even abstracted NSE regime summaries outside India, run `Nemotron 3.5 Decision 8B` or `Qwen 3.5-4B` locally inside `ap-south-1` — keeping 100% of telemetry inside the Indian VPC (justified only once capital exceeds `₹50L–₹1Cr+`; see Section 4.3).

---

## 3. Indian Income Tax & Regulatory Accounting Rules

Ignoring Indian tax classification distorts net expected edge between `MIS` and `CNC`:

| Dimension | `MIS` (Intraday Equity) | `CNC` (Same-Day Round-Trip) | `CNC` (Overnight / Swing `< 12m`) |
|---|---|---|---|
| **Income Tax Act Classification** | **Speculative Business Income** (Section 43(5)) | **Speculative Business Income** (Section 43(5), zero delivery) | **Short-Term Capital Gains — STCG** (Section 111A) |
| **Tax Rate (FY 2026–27)** | **Marginal Slab Rate** (`5%–30%` + surcharge + `4%` cess, up to `~31.2%–39%`) | **Marginal Slab Rate** | **`20%`** (+ surcharge + `4%` cess) |
| **Loss Set-Off & Carry-Forward** | Set off **ONLY** against speculative profits; carry forward **4 assessment years** (requires timely ITR-3) | Same as `MIS` | Set off against STCG/LTCG; carry forward **8 assessment years** |
| **ITR Form & Tax Audit (Sec 44AB)** | **ITR-3**; ICAI turnover = `Σ \|trade_pnl\|`. Audit (`₹15k–₹40k/yr`) triggered if turnover `> ₹10 Cr` (digital) OR if reporting net loss / `< 6%` profit under Sec 44AD with total income above basic exemption | Same as `MIS` | **ITR-2 / ITR-3** (no Sec 44AB turnover audit on capital gains) |
| **Deductible Expenses** | Brokerage, STT/exch/SEBI/GST, VPS hosting, Kite/data APIs, CA fees | Same as `MIS` | **Only** direct transfer costs (`STT` is explicitly non-deductible under capital gains) |

- **Impact on Two-Bucket Principal Protection**: In [05 — Risk Engine & Capital Preservation](./05-risk-engine-capital-preservation.md), Bucket 1 (`95%` T-Bills / G-Sec Liquid ETF yielding `6.0%–6.8%` pre-tax) is taxed at the taxpayer's slab rate (interest / debt-mutual-fund gains). At a `30% + 4% cess` (`31.2%`) marginal slab, post-tax yield drops to **`4.13%–4.68%`**. On `₹19,00,000` in Bucket 1, post-tax annual interest is **`₹78,470–₹88,920`** (not `₹1,14,000–₹1,29,200` pre-tax). True 12-month wealth preservation therefore requires sizing Bucket 2 + fixed annual infra/tax burn strictly within post-tax Bucket 1 yield.
- **Schema Support**: `roundtrip_trades` tags every closed trade with `tax_bucket` (`SPECULATIVE_INTRADAY`, `STCG_CNC`, `LTCG_CNC`), and `daily_pnl` tracks `abs_pnl_turnover` (`Σ |net_pnl|`) for Section 44AB monitoring.

---

## 4. Resource Sizing & Cost Feasibility Report (Deliverable #9)

### 4.1 Verified Infrastructure & Service Pricing (`ap-south-1`, Dec 2026)

Basis: `1 USD = ₹92.20` (Dec 2026 spot) + **`18%` Indian GST** on AWS India (`AISPL`) invoices and domestic Indian SaaS/data subscriptions.

| Component | Tier / Specification | Monthly Cost (USD / Pre-GST) | **Monthly Cost (INR incl. 18% GST)** | Included in MVP Lean? |
|---|---|---|---|---|
| **VPS / Lightsail (`ap-south-1`)** | `2 vCPU, 2–4 GB RAM, 60 GB SSD`, bundled Static IPv4, zero NAT Gateway | `$10.00–$12.00` | **`₹1,088–₹1,305 / mo`** | **Yes (MVP Runtime)** |
| **EC2 `t3.medium` + EIP + EBS** | `2 vCPU, 4 GB RAM` (`$33.87`) + EIP (`$3.65`) + `40 GB gp3` (`$3.84`) | `$41.36` | `₹4,500 / mo` | Optional EC2 upgrade |
| **EC2 `c7i.large` + EIP + EBS** | `2 vCPU, 4 GB RAM` compute-opt (`$62.05`) + EIP + `80 GB gp3` (`$7.68`) | `$73.38` | `₹7,984 / mo` | Conditional Expansion |
| **AWS NAT Gateway** | Hourly (`$40.88`) + data processing | `$43.00–$50.00` | `₹4,678–₹5,440 / mo` | **ELIMINATED** (use direct EIP + strict UFW/SG) |
| **AWS `g6.xlarge` (1x L4 GPU)** | `4 vCPU, 16 GB RAM, 24 GB VRAM` (`$0.9664/hr`, for local `Nemotron 8B`) | `$705.47` | **`₹76,752 / mo`** | **Rejected** (`< ₹50L–₹1Cr` infeasible) |
| **External Dead-Man's Watchdog** | Outside-region uptime/heartbeat pager (UptimeRobot / Cronitor / external micro-check) | `$0–$5` | **`₹0–₹544 / mo`** | **Yes (MVP Safety)** |
| **Zerodha Kite Connect Paid** | Live WS + order execution (`₹500` base; offset by `500` Developer Credits if brokerage `>= ₹500/mo`) | — | **`₹0–₹500 / mo`** *(or `₹590` w/ GST)* | **Yes (MVP Execution)** |
| **Licensed Historical Data (Bounded)** | 1-month TrueData Historical (`₹3,067` incl. GST) OR one-time GFDL IEOD pack (amortized over 12 mo = `~₹256–₹500/mo`) | — | **`₹256–₹500 / mo` amortized** *(one-time `₹3,067–₹6,000`)* | **Yes (Phase 0 Research)** |
| **TrueData Always-On Combined** | Real-Time + Historical continuous subscription (`₹3,999 + 18% GST`) | — | `₹4,719 / mo` | Conditional Expansion |
| **Cloud LLMs (Tier-1 + Tier-2)** | MVP = **`₹0`**; Lean Conditional (weekly Batch Tier-1 + event veto) = `₹400–₹700`; Full-cadence ref ([03](./03-multi-model-architecture.md)) = `₹4,050–₹4,450` | `$0` (MVP) | **`₹0 / mo` (MVP)** | **No (`₹0` in MVP)** |
| **CA Section 44AB Tax Audit** | Required only if live `MIS` triggers Sec 44AB audit (`₹15k–₹40k/yr`) | — | `₹1,250–₹3,333 / mo` *(live conditional)* | Only if Sec 44AB triggered |

### 4.2 Total Cost of Ownership (TCO): MVP Lean vs. Conditional Expansion

| Stack Configuration | Monthly Fixed Burn (incl. GST) | Annualized Fixed Burn | Notes |
|---|---|---|---|
| **MVP Lean Stack (Locked Target)** | **`₹1,344 – ₹1,895 / mo`** | **`₹16,128 – ₹22,740 / yr`** | Mumbai Lightsail/VPS w/ bundled static IP (`₹1,088–₹1,305`) + Kite (`₹0–₹500` after credits) + external free watchdog (`₹0`) + `₹0` LLM + `₹0` NAT Gateway; offline backtests run on developer workstation using bounded TrueData/GFDL historical pack (`~₹3,067` one-time). |
| **Conditional Expansion (Lean AI)** | `~₹6,500 – ₹9,500 / mo` | `~₹78,000 – ₹1,14,000 / yr` | `t3.medium`/`c7i.large` + weekly Batch Tier-1 + event-driven Tier-2 (`₹400–₹700/mo`) + continuous data feed (`₹3,067–₹4,719/mo`). |
| **Full Blueprint Reference (`03` + `07`)** | `~₹13,500 – ₹18,500 / mo` | `~₹1,62,000 – ₹2,22,000 / yr` | `c7i.large` + NAT Gateway + always-on TrueData + full `₹4,450/mo` LLM cadence + CA audit reserve. |

### 4.3 Minimum Viable Capital (MVC) & Break-Even Return Analysis

To ensure infrastructure and data overhead never consume the strategy's expected alpha, enforce the **AUM-Proportional Cost Ceiling**: ongoing fixed burn should stay **`<= 2.5%–3.0% / year`** of active capital in Lean MVP validation (and **`<= 0.15% / month` = `1.8% / year`** before unlocking paid Conditional Expansion).

| Active Trading Capital | MVP Lean Burn (`₹18k–₹22.7k/yr`) as % of Capital | Full Blueprint Burn (`₹1.62L/yr`) as % of Capital | Pre-Tax Strategy Return Needed Just to Break Even on MVP Lean (after 30% Speculative Tax) | Feasibility Verdict |
|---:|---:|---:|---|---|
| **`₹1,00,000`** | `18.0% – 22.7%` | `162.0%` *(Ruin)* | `~25.7% – 32.4%` net of trading fees | **MVP Research / Stage-1 Canary Proof Only** (viable only during temporary validation; must scale or keep zero paid add-ons) |
| **`₹3,00,000`** | `6.0% – 7.6%` | `54.0%` *(Infeasible)* | `~8.6% – 10.9%` net of trading fees | **Viable Lean MVP Live Sleeve** (breaks even within realistic 10–15% net strategy returns) |
| **`₹5,00,000`** | **`3.6% – 4.5%`** | `32.4%` *(Infeasible)* | **`~5.1% – 6.4%`** net of trading fees | **Recommended MVP Active Target** (`< ₹2,000/mo` fixed burn; full AI stack still blocked) |
| **`₹15,00,000`** | `1.2% – 1.5%` | `10.8%` | `1.7% – 2.1%` | Minimum capital to consider **Lean Conditional Expansion (`ADR-008`)** |
| **`₹25,00,000+`** | `0.7% – 0.9%` | `6.5%` | `1.0% – 1.3%` | Supports `c7i.large` + continuous vendor feed + weekly/event AI tiers |

### 4.4 Compute, Memory & Disk Sizing (Lean MVP Host)

- **Runtime Process (`tradingbot-app`, `--workers 1`)**: `< 400 MB` RAM (10-symbol `FeatureEngine` OHLCV ring buffers + FastAPI + `KiteTicker` queue).
- **PostgreSQL 16**: `~512 MB–1 GB` RAM (`shared_buffers = 256MB`), `< 10 GB` disk for 5+ years of 10–100 symbol `1m`/`5m`/`15m` OHLCV + telemetry (`1m` bars for 100 symbols × 5 yrs ≈ `47M` rows ≈ `5–7 GB` indexed).
- **Redis 7 (AOF)**: `< 128 MB` RAM (hot states, session state, kill-switch, unlock lease).
- **Offline Backtesting / Walk-Forward Runs**: Executed on developer workstation or ephemeral weekend compute (`ProcessPoolExecutor`), **never** sharing CPU/RAM with the live `tradingbot-app` execution host during `09:00–15:45 IST`.

---

## 5. Verified Sources & Citations

- **Zerodha Kite Connect Terms, Pricing & Sandbox**:
  - [Kite Connect Pricing](https://zerodha.com/products/api/) · [Kite API Charges & Developer Credits](https://support.zerodha.com/category/trading-and-markets/general-kite/kite-api/articles/what-are-the-charges-for-kite-apis)
  - [Kite Connect Historical Candle API](https://kite.trade/docs/connect/v3/historical/) · [Kite Developer Forum (Storage, Paper Apps, Corporate Actions & Survivorship Clarifications)](https://kite.trade/forum/)
- **Authorized Indian Data Vendors & Exchange Feeds**:
  - [TrueData Market Data API & Pricing](https://www.truedata.in/products/market-data-api)
  - [Global Datafeeds (GFDL) Historical & IEOD Offerings](https://globaldatafeeds.in/)
  - [NSE Data & Analytics (DotEx) Tariff & Non-Display Policies](https://www.nseindia.com/market-data/real-time-data-subscription) · [NSEIX / NSE Historical Trade Data](https://www.nseix.com/)
- **Alternative Broker APIs**:
  - [DhanHQ Data API Pricing & Limits](https://dhanhq.co/) · [Upstox Developer API](https://upstox.com/developer/api-documentation/) · [ICICI Direct Breeze API](https://api.icicidirect.com/breezeapi/documents/index.html) · [Angel One SmartAPI](https://smartapi.angelbroking.com/)
- **AWS Mumbai (`ap-south-1`) Pricing & Indian Tax Law**:
  - [AWS EC2 / Lightsail / EBS / VPC Pricing (`ap-south-1`)](https://aws.amazon.com/ec2/pricing/on-demand/) · [AWS Public IPv4 Charge](https://aws.amazon.com/blogs/aws/new-aws-public-ipv4-address-charge-public-ip-insights/)
  - [Income Tax Act Section 43(5) Speculative Business, Section 111A STCG (20%) & Section 44AB Audit](https://www.incometax.gov.in/)
