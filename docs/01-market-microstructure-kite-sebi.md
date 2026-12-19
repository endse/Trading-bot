# 01 — Indian Market Microstructure, Kite Connect v3 & SEBI Compliance (Late 2026)

> **Document Suite**: [Documentation Hub](./README.md) · **Related**: [Trading Harness & Simulator](./04-trading-harness-simulator.md) · [Risk Engine & Capital Preservation](./05-risk-engine-capital-preservation.md) · [Codebase Audit & Backlog](./06-codebase-audit-and-roadmap.md) · [Operations Runbook](./07-operations-runbook.md) · [Historical Data, Licensing & TCO](./08-historical-data-licensing-and-tco.md) · [Database Schema & ADRs](./09-database-schema-and-adr.md)
>
> **Status**: Verified architectural specification as of **December 17, 2026** (incorporating the April 1, 2026 SEBI retail algo mandate & Budget 2026–27 F&O STT hike, September 7, 2026 NSE Pre-Open split, November 20, 2026 `NSE/INSP/77559` undertaking, and December 7, 2026 Closing Auction Session revision).

---

## 1. Strategic Grounding: Target Segment, Cadence & Repo Universe

Under the aligned architecture decisions (**D1**, **D2** & **D5**), this trading system targets **long-only, 1× cash-backed NSE Equity Intraday (`MIS`)** across liquid NIFTY 50 large-cap equities (`5–15` selective round-trips per session on `5m–30m` holding horizons, targeting `40–150 bps` moves), paired with an optional **Swing (`CNC`)** sleeve benchmarked offline (kept gated for live execution behind DDPI, `kite.holdings()`, broker GTT stops, and `T-1` ex-date flattening per [`ADR-002`](./09-database-schema-and-adr.md#adr-002--target-segment--cadence-1-long-only-mis-live-mvp-offline-miscnc-benchmark)). Live execution is governed by a **Strict Capital Preservation** posture (outer Two-Bucket wealth floor + `1×` deployable sleeve, `-1.0%` daily loss kill-switch, `-3.0%` half-size / `-5.0%` hard drawdown halt, `+0.5R` breakeven lock, `>= 3.0×` round-trip cost edge gate, and `<= 5 OPS` client-side order rate cap). See [08 — Historical Data, Licensing & TCO](./08-historical-data-licensing-and-tco.md) for historical vendor comparison, data licensing, corporate actions, and Indian tax classification (`MIS` Speculative Business Income vs. `CNC` 20% STCG).

The default instrument universe defined in [`Settings.instruments`](../app/config.py#L15-L28) and [`.env.example`](../.env.example#L4) comprises 10 high-liquidity NIFTY 50 constituents:

| Symbol | NSE Segment | Derivatives Eligibility | CAS Applicable (Dec 7, 2026)? | Typical Price Band & NSE Tick Tier |
|---|---|---|---|---|
| `RELIANCE`, `HDFCBANK`, `ICICIBANK`, `INFY`, `TCS`, `LT`, `AXISBANK`, `BHARTIARTL` | NSE Cash (`EQ`) | F&O-enabled | **Yes (`15:30–15:40 IST`)** | `₹1,000–₹5,000` → **`₹0.10` tick** (price-dependent monthly review) |
| `SBIN`, `ITC` | NSE Cash (`EQ`) | F&O-enabled | **Yes (`15:30–15:40 IST`)** | `₹250–₹1,000` → `₹0.05` tick (or `< ₹250` → `₹0.01`, `> ₹1,000` → `₹0.10`) |

> [!IMPORTANT]
> **Every single symbol in [`app/config.py`](../app/config.py#L15-L28) is an F&O-eligible stock.** Consequently, all 10 default symbols fall under NSE's revised **Closing Auction Session (CAS)** rules and NSE's **monthly price-tiered `tick_size` schedule**, and historical replay from August 3 to December 4, 2026 requires special session handling (see [Section 4.1](#41-complete-2026-nse--zerodha-session-state-machine)).

---

## 2. Zerodha Kite Connect v3 — Verified Late-2026 Specifications

### 2.1 API Tiers, Pricing & Brokerage-Based Developer Credits

Zerodha revised Kite Connect pricing and entitlements across 2025–2026:

| Plan Tier | Monthly Cost | Order Placement, Margins, GTT, Positions | Real-Time WebSocket & Historical Candles | Late-2026 Renewal / Credit Rules |
|---|---|---|---|---|
| **Kite Connect Personal** *(launched Mar 2025)* | `₹0 / month` | **Yes** (place/modify/cancel, GTT, alerts, holdings, positions, margins) | **No** (zero live quotes, zero `KiteTicker` WS, zero historical API) | Free permanently for order execution only; unsuitable alone for automated market-data ingestion |
| **Kite Connect (Paid)** *(cut ₹2,000 → ₹500 on May 6, 2025)* | **`₹500 / month`** per API key | **Yes** | **Yes** — bundles real-time `KiteTicker` WebSocket streaming + historical OHLCV API *(separate ₹2,000 historical add-on eliminated Feb 2025)* | **Developer Credits (eff. Nov 2026):** Paid accounts generating **`>= ₹500 / month`** in brokerage automatically earn **500 Developer Credits (worth ₹500)** to renew the next month free *(lowered from the Oct 2026 initial ₹2,000 threshold)* |

### 2.2 Official Kite Sandbox (`sandbox.kite.trade`)

Contrary to older Zerodha Support FAQ pages that still read "No", the official Kite Connect v3 documentation documents a live developer sandbox environment:

- **Base Endpoints**: REST `https://sandbox.kite.trade` · WebSocket `wss://ws-sandbox.kite.trade`
- **Shared Credentials**: `api_key="sandboxdemo"`, `api_secret="sandboxdemo-secret"`
- **Mandatory Sandbox Protocol Quirks**:
  1. **Route Prefix**: Prefix all REST SDK routes with **`/oms`** (except `/instruments`).
  2. **WebSocket Socket URL**: Append `&user_id=<user_id>` to `KiteTicker.socket_url`.
  3. **Order & Feature Restrictions**: Only **`LIMIT` orders** are permitted; **no GTT**, **no margins / virtual contract-note APIs**, and historical candle endpoints may be disabled.
  4. **Production Rate Limits Still Apply**: Sandbox enforces standard Kite REST rate caps.
- **Architectural Boundary**: Use `sandbox.kite.trade` **strictly** for API wire-contract, serialization, and integration testing — **never** for strategy backtesting or evolutionary arena selection (which run on our deterministic L2 `SimulatedBroker` documented in [04-trading-harness-simulator.md](./04-trading-harness-simulator.md)).
- **Current Codebase Gap**: [`KiteMarketDataAdapter.__init__`](../app/adapters.py#L27-L69) forwards a single `root` string to both `KiteConnect(..., root=root)` and `KiteTicker(..., root=root)`, even though REST expects `https://...` and WebSocket expects `wss://...` (with `/oms` and `&user_id=...` for sandbox). See [06-codebase-audit-and-roadmap.md](./06-codebase-audit-and-roadmap.md) for the split-URL fix.

### 2.3 `KiteTicker` WebSocket Limits & Snapshot Data Physics

| Parameter | Verified Late-2026 Specification | Engineering & Modeling Implication |
|---|---|---|
| **Max Tokens / Connection** | **`3,000` instrument tokens** | Requires shard-safe subscription routing above 3,000 tokens |
| **Max Concurrent Connections** | **`3` connections / API key** (soft-enforced officially → **`9,000` tokens max**) | Single fast process should own the WS connection(s) and fan out via Redis/in-memory bus |
| **Binary Packet Sizes** | `MODE_LTP` (**`8 bytes`**) · `MODE_QUOTE` (**`44 bytes`**) · `MODE_FULL` (**`184 bytes`**) · Idle heartbeat (**`1 byte`**) | Only `MODE_FULL` delivers 5-level bid/ask depth needed for L2 OBI, micro-price, and realistic fill simulation |
| **`MODE_FULL` Fields** | 5-level `buy` + 5-level `sell` depth (`quantity`, `price`, `orders`), cumulative **`volume_traded`**, `average_traded_price`, `oi`, `exchange_timestamp`, `last_trade_time`, `ohlc` | Existing [`Tick`](../app/models.py#L9-L18) drops `orders` counts, VWAP, `ohlc`, and circuit bounds; existing [`normalize_tick`](../app/adapters.py#L103-L130) checks `total_volume_traded` before `volume_traded` |
| **Text-Frame Stream** | Real-time **Order Postbacks** (`{"type":"order","data":{...}}` via `on_order_update`) + errors/alerts on the same WebSocket | Must implement `on_order_update` in [`KiteMarketDataAdapter`](../app/adapters.py#L26-L90) alongside REST reconciliation |
| **Tick Cadence Physics** | **~1 Hz NSE snapshot broadcast** (~1 tick/sec per liquid stock, rarely 2/sec) | **Not** NSE colocation Tick-by-Tick (TBT) multicast. Intermediate trades between snapshots are unseen except as cumulative jumps in `volume_traded` |

> [!CAUTION]
> **Critical Existing Data Bug (`volume_traded` vs. Delta Volume)**: Because Kite's `volume_traded` is cumulative day volume, [`CandleAggregator.apply_tick`](../app/candle_engine.py#L72) (`candle.volume += tick.volume`) currently adds cumulative daily volume on every ~1 Hz tick, inflating 1m/5m/15m volumes by **60×–10,000×**. Live adapters must compute per-tick volume deltas (`max(0, V_t - V_{t-1})`, reset on session rollover) before feeding harness aggregators. Similarly, [`_on_connect`](../app/adapters.py#L74-L78) passes string symbols instead of integer `instrument_token`s to `ws.subscribe(...)`, which fails against live `KiteTicker`.

### 2.4 REST Rate Limits, Order Quotas & Historical Lookbacks

| Endpoint / Control | Verified Late-2026 Limit | Client-Side Safety Cap (D1/D2) | Notes & Operational Traps |
|---|---|---|---|
| `POST /orders/:variety` | **`10 OPS`** (per Zerodha client ID) | **`<= 5 OPS`** (hard client throttle) | Enforced per client ID, **not** per API key; excess raises HTTP `429` |
| Order Rate / Minute | **`400 OPM`** (`200` RT/min max) | `<= 300 OPM` (burst) / `5–15 RT/day` | Verified higher than legacy 2023 blogs citing `200 OPM` |
| Daily Order Cap | **`5,000 orders / day`** | `<= 4,000 orders / day` (actual D1: `10–30/day`) | Across all segments/varieties; **counts invalid & rejected API calls** |
| Order Modifications | **`25 modifications / order`** | `<= 20` per order | Must cancel and replace before 25 modifications (client-side cap enforced at `20` in `RiskGovernor` Layer 10) |
| Auto-Slice (`autoslice=true`) | **Max `10 slices / order`** | Rarely needed for `<= ₹5L` large-cap MIS | Capped to keep single parent orders within SEBI's `10 OPS` rule |
| `GET /quote`, `/quote/ohlc`, `/quote/ltp` | **`1 req / sec`** | `<= 0.5 req / sec` (prefer WS) | Batch up to `500` instruments (`/quote`) or `1,000` (`/quote/ohlc`, `/quote/ltp`) |
| `GET /instruments/historical/...` | **`3 req / sec`** | `<= 2.5 req / sec` token bucket | Max lookback **per request**: `1m`/`2m`: **`60d`**; `3m`/`5m`/`10m`: **`100d`**; `15m`/`30m`: **`200d`**; `60m`: **`400d`**; `day`: **`2,000d`**. Equity intraday begins ~2015; **no expired option intraday** (expired futures = `day` only via `continuous=1`). *(Note: Kite ToS restricts permanent historical DB archival; see [08](./08-historical-data-licensing-and-tco.md#2-data-licensing-archival--third-party-usage-assessment-deliverable-3).)* |
| All Other REST Endpoints | **`10 req / sec`** | `<= 5 req / sec` | `GET /instruments` gzip CSV fetched **once daily ~`08:30 IST`** |

### 2.5 Daily Session Token Flush (`06:00 IST`) & `pykiteconnect` SDK Floor

- **Token Lifecycle**:
  - `request_token` is single-use and expires within minutes.
  - `access_token` is valid for **one trading day** and is **flushed daily around `06:00 IST`** (observed window `05:00–07:30 IST`) or immediately upon Kite Web master logout, raising `TokenException` (HTTP `403`).
  - Per SEBI/exchange authentication rules, daily **OAuth + 2FA/TOTP interactive login** is mandatory; **`refresh_token` is empty (`""`) for retail users** (reserved for SEBI-approved partner platforms).
  - Existing bugs in [`KiteAuthClient`](../app/kite_auth.py#L11-L75) and [`auth_callback`](../app/main.py#L44-L59) include passing unused `redirect_uri`, silently downgrading live auth exceptions to `"demo_access_token"`, reading nonexistent `data.get("user")`, leaking `access_token` in HTTP JSON, and storing session state only in volatile process RAM.
- **SDK Version Requirement**:
  - [`requirements.txt`](../requirements.txt#L8) and [`pyproject.toml`](../pyproject.toml#L15) currently pin **`kiteconnect==5.0.0`** (Oct 2023).
  - Production compliance requires **`kiteconnect >= 5.2.2`** (`zerodha/pykiteconnect` Sep 14, 2026):
    - **`v5.1.0`**: Added mandatory **`market_protection`** parameter (required since April 1, 2026).
    - **`v5.2.0`**: Added **`place_autoslice_order`**.
    - **`v5.2.1`**: Added **`algo_id`** support for SEBI algo tagging.
    - **`v5.2.2`**: Latest verified stable release.
  - Note for any future `CNC` swing sleeve: automated `CNC` sell orders via Zerodha require **DDPI (Demat Debit and Pledge Instruction)** active on the account (otherwise daily manual CDSL eDIS + TPIN authorization is mandatory), and overnight `CNC` holdings appear under `kite.holdings()` on Day 2 rather than `kite.positions()`.

---

## 3. SEBI Retail Algorithmic Trading Regulations (2025–2026)

### 3.1 Regulatory Timeline & Active Circulars

| Effective / Issue Date | Circular / Reference | Mandate & Impact on This System |
|---|---|---|
| **Feb 4, 2025** | `SEBI/HO/MIRSD/MIRSD-PoD/P/CIR/2025/0000013` | Core framework: *Safer participation of retail investors in Algorithmic trading* (API order tagging, static IP, OPS threshold, white-box vs black-box rules) |
| **May 5 & Jul 22, 2025** | `NSE/INVG/67858`, `NSE/INVG/69255` | NSE technical specifications and operational modalities for retail API static IPs and Algo IDs |
| **Sep 30, 2025** | SEBI Glide-Path Circular | Fixed **April 1, 2026** as the hard compliance deadline across all Indian brokers |
| **Feb 4, 2026** | `HO/47/11/16(2)2025-MRD-POD2/I/4113/2026` | Revised exchange **Order-to-Trade Ratio (OTR)** framework penalizing excessive unexecuted order/modify/cancel churn |
| **Apr 1, 2026** | **Hard Enforcement Go-Live** + `NSE/MSD/67753` | Mandatory static IP on order APIs, Algo ID tagging, and hard ban on unprotected `MARKET` / `SL-M` orders |
| **Nov 20, 2026** | **`NSE/INSP/77559`** | Immediate-effect tightening of the **Tech-Savvy Retail Client** route: mandatory written undertaking confirming self-programmed algos + **waiver of Exchange Investor Grievance recourse** for losses caused by own algo logic |

### 3.2 Five Hard Compliance Pillars & Decision Flow

```mermaid
flowchart TD
    START["API Order Intent\n(App in AWS Mumbai ap-south-1)"] --> P1{"1. Egress IP Whitelisted?\n(Max 2 Static IPs, 1 Change/Wk)"}
    P1 -- "No / IP Family Mismatch" --> REJ1["Broker Reject\n(Order Endpoint Blocked)"]
    P1 -- "Yes" --> P2{"2. Order Rate <= 10 OPS?\n(Bot Hard Cap: <= 5 OPS)"}
    P2 -- "Exceeds 10 OPS" --> REJ2["HTTP 429 / Requires\nExchange Algo Registration"]
    P2 -- "Yes (Tech-Savvy Retail)" --> P3{"3. Order Type Compliant?\n(LIMIT or market_protection != 0)"}
    P3 -- "Naked MARKET / SL-M" --> REJ3["Rejected (NSE/MSD/67753)\nRequires kiteconnect >= 5.2.2"]
    P3 -- "Yes" --> P4{"4. Undertaking & Scope?\n(NSE/INSP/77559 + Own/Family Only)"}
    P4 -- "Third-Party / Commercial Signals" --> REJ4["Illegal on Personal Key\n(Requires Black-Box Empanelment + SEBI RA)"]
    P4 -- "Yes" --> P5["Exchange Tagged w/ Generic Algo ID\n+ OTR Monitored"]
```

1. **Mandatory Static IPv4/IPv6 Whitelisting (Order Endpoints Only)**:
   - Enforced since **1 April 2026** on all `POST/PUT/DELETE` order placement, modification, and cancellation endpoints. Market data, `KiteTicker` WebSocket, holdings, positions, and order-book reads continue to work from any IP.
   - Configured at the **Kite Developer account level** with a **maximum of 2 static IPs** (primary + optional secondary failover) and a **maximum of 1 IP change per calendar week**.
   - **Exact IP Family Match**: Egress traffic from `ap-south-1` MUST match the registered IP family (IPv4 vs. IPv6) with zero fallback to unwhitelisted NAT/IPv6 gateways.
   - **Immediate-Family-Only Sharing**: A personal static IP / developer account may be shared **only** with immediate family members (spouse, dependent children, dependent parents). External sharing risks immediate API suspension.
2. **10 OPS Threshold & Generic vs. Unique Algo ID**:
   - Every order arriving via Kite API is legally classified as an algorithmic order and tagged with an exchange Algo ID.
   - Personal/family self-authored algos remaining strictly at **`<= 10 orders/sec (OPS)` per exchange** are exempt from formal exchange strategy registration and carry a generic Algo ID.
   - Exceeding `10 OPS` requires formal exchange registration (strategy write-up, segment fees, system audit, unique Algo ID). Zerodha hard-blocks retail API keys above `10 OPS` (`429`), and our `RiskGovernor` enforces an even tighter client cap of **`<= 5 OPS`**.
3. **Mandatory `market_protection` (`NSE/MSD/67753`, Enforced 1 Apr 2026)**:
   - Naked `MARKET` and `SL-M` orders (`market_protection=0` or omitted) are **rejected** by Kite Connect.
   - Every order must either be a collared **`LIMIT` / `SL`** order (this bot's strict default under D2) or explicitly specify `market_protection=-1` (Zerodha auto protection) or `market_protection` in `(0, 100]` (custom percentage converted to an exchange Limit Price Protection order). Requires `kiteconnect >= 5.1.0` (`>= 5.2.2` recommended).
4. **`NSE/INSP/77559` (Nov 20, 2026) Tech-Savvy Retail Client Undertaking**:
   - Before live API execution is enabled, the account holder must execute the broker's written undertaking confirming: (a) they possess the programming knowledge to build and maintain their own algo, and (b) they **waive access to the Exchange Investor Grievance / Arbitration mechanism** for losses arising from defects or behavior of their own algorithmic logic.
5. **White-Box vs. Black-Box AI/LLM Boundary & OTR Discipline**:
   - **Own-Account / Immediate-Family Use (`<= 10 OPS`)**: Permitted under the *Tech-Savvy Retail Client* route with **no SEBI Research Analyst (RA) registration or exchange empanelment**, even when using frontier LLMs (Tier-1 PRISM-QD mutator) or System-One models (Tier-2 regime gating) internally.
   - **Commercialization / Signal Sharing / Copy-Trading**: Strictly prohibited on a personal API key. Any non-transparent or ML/LLM-driven strategy offered to external clients is classified as a **Black-Box Algo**, requiring **both** exchange empanelment (hosted on broker infrastructure) **and** **SEBI RA registration**, a filed research report per algo, and fresh re-registration upon **any** logic modification.
   - **Order-to-Trade Ratio (OTR)**: Under `HO/47/11/16(2)2025-MRD-POD2/I/4113/2026` (4 Feb 2026), excessive unexecuted order submissions/modifications/cancellations risk exchange OTR penalties passed through by the broker. D1's `5–15 RT/day` cadence and passive-limit TTL discipline keep OTR benign.

---

## 4. NSE Microstructure: 2026 Sessions, Closing Auction (CAS), Circuit Breakers & Tick Sizes

### 4.1 Complete 2026 NSE + Zerodha Session State Machine

Incorporating the **September 7, 2026 NSE Pre-Open split**, the **December 7, 2026 revised Closing Auction Session (CAS)**, and **Zerodha's 15:25 IST MIS auto-square-off** (modeled in `app/sim/session_fsm.py` and published to Redis `session:nse:state`):

```mermaid
flowchart TD
    HOL["HOLIDAY_WEEKEND\n(NSE Holiday / Weekend)"] --> PRE_CLOSED["CLOSED_PRE\n(00:00-09:00 IST)"]
    PRE_CLOSED -- "09:00 IST" --> PRE1["PRE_OPEN_ALL\n(09:00-09:05: MKT + LMT)"]
    PRE1 -- "09:05 IST" --> PRE2["PRE_OPEN_LIMIT\n(09:05-09:10: LMT-Only, Random Close 09:08-10)"]
    PRE2 -- "09:10 IST" --> PRE3["PRE_OPEN_MATCH_BUF\n(09:10-09:15: Eq Match + Buffer, No Orders)"]
    PRE3 -- "09:15 IST" --> CONT["CONTINUOUS_ACTIVE\n(09:15-15:05 IST: Normal 1x MIS / CNC)"]
    CONT -- "MWCB / Feed Stale" --> HALT["HALTED_FROZEN\n(Entries Blocked)"]
    HALT -- "Reopen Auction / Fresh" --> CONT
    HALT -- "Rest-of-Day Halt" --> CLOSED["CLOSED_POST\n(15:45-24:00 IST: EOD Recon & Cleanup)"]
    CONT -- "15:05 IST" --> NOMIS["NO_NEW_MIS\n(15:05-15:15: Exits & CNC Only)"]
    NOMIS -- "15:15 IST" --> FLATTEN["MIS_FORCE_SQUAREOFF\n(15:15-15:25: Cancel SL -> Flatten + 15:20 Alarm)"]
    FLATTEN -- "15:25 IST" --> CNC_ONLY["CONTINUOUS_CNC_ONLY\n(15:25-15:30: Zerodha MIS RMS SqOff ₹59)"]
    CNC_ONLY -- "15:30 IST" --> CAS["CLOSING_AUCTION_CAS\n(15:30-15:40: F&O Stocks Observe Only)"]
    CAS -- "15:45 IST" --> CLOSED
```

| Session Phase (`session:nse:state`) | IST Window | Exchange & Zerodha Mechanics | Bot & Simulator Policy |
|---|---|---|---|
| `HOLIDAY_WEEKEND` / `CLOSED_PRE` | `00:00–09:00` | Driven by `market_holidays` table (supports Diwali Muhurat overrides) | **Zero orders**; token refresh (`06:00`), holiday/CA check (`08:15`), `/instruments` sync (`08:30`) |
| `PRE_OPEN_ALL` *(Sep 7, 2026)* | `09:00–09:05` | `MKT` + `LMT` order entry, modification & cancellation allowed | **Observe only** (warm opening imbalance telemetry) |
| `PRE_OPEN_LIMIT` *(Sep 7, 2026)* | `09:05–09:10` | **`LMT`-only** (`MKT` rejected/locked); random close between `09:08–09:10` | **Observe only** |
| `PRE_OPEN_MATCH_BUF` | `09:10–09:15` | `09:10–09:12` equilibrium open matching; `09:12–09:15` pre-open buffer | **No orders accepted** |
| `CONTINUOUS_ACTIVE` | `09:15–15:05` | Continuous order matching across all equities *(optional `09:15–09:20` open-volatility entry guard)* | **Normal trading** (1× long-only `MIS` + optional `CNC`, `<= 5 OPS`) |
| `NO_NEW_MIS` | `15:05–15:15` | Continuous trading open at NSE; bot enters pre-close safety window | **Reject new `MIS` entries**; `MIS` exits, trailing stops & `CNC` allowed |
| `MIS_FORCE_SQUAREOFF` | `15:15–15:25` | Bot cancels resting `MIS` `SL_LMT` orders (OCO barrier) & flattens open `MIS` qty via collared limits | **`15:15 IST` hard flatten**; **operator pager alarm at `15:20 IST`** (5 min ahead of Zerodha RMS) |
| `CONTINUOUS_CNC_ONLY` | `15:25–15:30` | **Zerodha Equity `MIS` auto-square-off at `15:25 IST`** (`15:26 IST` F&O) with **`₹59` (`₹50 + 18% GST`)** penalty/order | Confirm zero `MIS` positions; `CNC` only |
| `CLOSING_AUCTION_CAS` *(Dec 7, 2026)* | `15:30–15:40` *(match `15:40–15:45`)* | Applies to **all F&O cash stocks** (all 10 symbols in `app/config.py`): `15:30–15:31` ref price = `15:15–15:30` VWAP (`±3%` band); `15:31–15:36` `MKT`+`LMT`; `15:36–15:38/40` `LMT`-only (random close, SL banned); `15:40–15:45` match. Equity F&O continuous `09:15–15:45` (expiring index `15:30`) | **Observe only (`NO ORDERS`)** by default; record closing print for EOD mark-to-market |
| `CLOSED_POST` | `15:45–24:00` | Market closed; EOD settlement & clearing | Reconcile `daily_pnl` & contract notes; purge raw ephemeral Kite buffers |

> [!WARNING]
> **Historical Replay Caveat (August 3 – December 4, 2026)**: When NSE initially rolled out the Closing Auction Session for F&O stocks on **August 3, 2026**, continuous trading for those F&O equities ended early at **`15:15 IST`** (`15:15–15:35` CAS) until SEBI's October 15, 2026 circular revised CAS to `15:30–15:40 IST` effective **December 7, 2026**. Any Mode 1/2 backtest replaying bars or ticks between **2026-08-03 and 2026-12-04** MUST configure `app/sim/session_fsm.py` to terminate continuous F&O-stock trading at `15:15 IST` (requiring MIS flatten by `15:05 IST` for that date range).

### 4.2 Market-Wide Circuit Breakers (MWCB) & Stock Price Bands

- **Index Market-Wide Circuit Breakers (Nifty 50 / Sensex vs. previous close)**:

| Index Move Trigger | Before `13:00 IST` | `13:00 – 14:30 IST` | `14:30 IST` or Later | Reopen Mechanism |
|---|---|---|---|---|
| **`10%`** | `45 min` halt | `15 min` halt | **No halt** | `15 min` pre-open call auction |
| **`15%`** | `105 min` halt | `45 min` halt (`13:00–14:00`); **rest-of-day** (`>= 14:00`) | **Rest-of-day halt** | `15 min` call auction if reopened |
| **`20%`** | **Rest-of-day halt** | **Rest-of-day halt** | **Rest-of-day halt** | Market closed for remainder of day |

- **Individual Stock Price Bands & Circuit-Lock Realism**:
  - Non-F&O equities carry static `2% / 5% / 10% / 20%` price bands; **F&O stocks** (all 10 symbols in [`app/config.py`](../app/config.py#L15-L28)) operate with a **`10%` dynamic cooling-off operating range** that flexes after a cooling-off period.
  - **Upper Circuit Lock** (`asks == []` or `ltp >= upper_circuit`): `BUY` orders cannot fill; `SELL` orders fill at UC.
  - **Lower Circuit Lock** (`bids == []` or `ltp <= lower_circuit`): **`SELL` orders cannot fill.** The `SimulatedBroker` explicitly refuses to fill stop-losses at Lower Circuit so backtests penalize gap/circuit-prone exposures rather than assuming unavailable liquidity. (Note: [`MarketStateManager.apply_tick`](../app/state_manager.py#L32-L33) currently uses `tick.bid or state.bid`, which masks `0.0` bids during circuit locks — flagged for fix.)

### 4.3 Monthly Price-Tiered NSE `tick_size` & Expiry Schedule

Effective **April 15, 2025** (and reviewed **monthly** by NSE based on closing price bands), equity `tick_size` is **NOT** a constant `₹0.05`:

| Previous Month Reference Price Tier | Mandatory NSE `tick_size` | Impact on Default Universe (`app/config.py`) |
|---|---|---|
| `< ₹250` | **`₹0.01`** | Applies to sub-₹250 stocks *(cheaper passive spread steps)* |
| `₹250 – ₹1,000` | **`₹0.05`** | Typically applies to `SBIN` / `ITC` depending on monthly price band |
| `> ₹1,000 – ₹5,000` | **`₹0.10`** | **Applies to 8 of 10 default symbols** (`RELIANCE`, `HDFCBANK`, `ICICIBANK`, `INFY`, `TCS`, `LT`, `AXISBANK`, `BHARTIARTL`) |
| `> ₹5,000 – ₹10,000` | **`₹0.50`** | Mid-high priced equities |
| `> ₹10,000 – ₹20,000` | **`₹1.00`** | High-priced large-caps |
| `> ₹20,000` | **`₹5.00`** | Ultra-high priced stocks |

- **Additional Microstructure Rules**:
  - Index options retain `₹0.05` tick size.
  - NSE weekly index derivatives expire on **Tuesdays** (effective September 1, 2025), driving intraday expiry-day gamma/volatility spikes and Kite RTT latency tails (`80–120 ms` vs. `45–55 ms` normal).
  - **Engineering Rule**: **Never hardcode `0.05`.** `app/sim/tick_size.py` must read each instrument's active `tick_size` from Postgres `instruments` synced daily at `08:30 IST` via `GET /instruments` (note current [`instruments`](../storage/postgres/schema.sql#L1-L7) lacks `tick_size`, `segment`, `expiry`, and `(exchange, tradingsymbol)` composite uniqueness — tracked in [06 — Codebase Audit & Backlog](./06-codebase-audit-and-roadmap.md) and [09 — Database Schema & ADRs](./09-database-schema-and-adr.md)).

---

## 5. Post-Budget April 1, 2026 Transaction Costs & Mathematical HFT Ruin Proof

### 5.1 Exact Zerodha / NSE Fee & Statutory Tax Schedule (Effective 1 April 2026)

Union Budget 2026–27 hiked F&O Securities Transaction Tax (STT) effective **1 April 2026** (Futures sell `0.02% → 0.05%`, Options sell `0.10% → 0.15%`, Options exercise `0.125% → 0.15%`). NSE Investor Protection Fund Trust (IPFT) is bundled inside Zerodha's published NSE exchange transaction rate:

| Charge Component | Equity Intraday (`MIS`) | Equity Delivery (`CNC`) | NSE Futures *(Post-Apr 2026)* | NSE Options *(on Premium, Post-Apr 2026)* |
|---|---|---|---|---|
| **Brokerage** | `min(0.03%, ₹20)` / order *(cap hits @ ₹66,667)* | **`₹0`** | `min(0.03%, ₹20)` / order | **Flat `₹20`** / order (`₹40` RT) |
| **STT** *(rounded to ₹1)* | **`0.025%`** Sell side only | **`0.10%`** **Buy & Sell** | **`0.05%`** Sell side *(↑2.5× Apr 2026)* | **`0.15%`** Sell *(0.15% intrinsic on exercise)* |
| **NSE Exchange Tx (incl. IPFT)** | **`0.00307%`** Buy & Sell | **`0.00307%`** Buy & Sell | **`0.00183%`** Buy & Sell | **`0.03553%`** Buy & Sell |
| **SEBI Turnover Fee** | `0.0001%` (`₹10 / crore`) B&S | `0.0001%` (`₹10 / crore`) B&S | `0.0001%` (`₹10 / crore`) B&S | `0.0001%` (`₹10 / crore`) B&S |
| **Stamp Duty** | **`0.003%`** Buy side only | **`0.015%`** Buy side only | **`0.002%`** Buy side only | **`0.003%`** Buy side only |
| **GST** | `18%` on `(Brok + Exch + SEBI)` | `18%` on `(Exch + SEBI)` | `18%` on `(Brok + Exch + SEBI)` | `18%` on `(Brok + Exch + SEBI)` |
| **DP Charge (CDSL Sell)** | `₹0` | **`₹15.34`** / scrip / sell day *(male primary incl. GST; `₹15.05` female primary)* | `₹0` | `₹0` |
| **RMS Auto-Square-Off** | **`₹59`** (`₹50 + 18% GST`) / order | N/A | `₹59` / order | `₹59` / order |
| **Asymptotic Floor (`N → ∞`)** | **`3.55 bps`** *(Lowest statutory floor)* | **`22.25 bps` + `₹15.34` DP** | **`5.66 bps`** *(exceeds MIS post-Apr 2026)* | **`23.71+ bps`** *(+ ₹47.20 flat brok)* |

**Exact Round-Trip Explicit Cost Equation** (for equal buy and sell notional $N$, total turnover $2N$; contract-note mode rounds STT to nearest integer `₹1`):

$$\text{Total\_RT} = \text{Brok}_{\text{RT}} + \text{round}_{\text{₹1}}(\text{STT}) + 2 r_{\text{exch}} N + 2 \times 10^{-6} N + r_{\text{stamp}} N + 0.18 \cdot \big(\text{Brok}_{\text{RT}} + 2 r_{\text{exch}} N + 2 \times 10^{-6} N\big) + \text{DP}$$

> [!NOTE]
> **Subtle NSE Tax Rule (`CNC` Same-Day Round-Trip)**: Buying and selling the same stock on the same trading day under `CNC` is classified by NSE/Zerodha as **intraday** for statutory tax purposes (`0.025%` sell STT, `0.003%` buy stamp duty, `₹0` DP charge, and `₹0` delivery brokerage). `ZerodhaNSECostModel` (`app/sim/costs.py`) classifies transactions by `(product, is_same_day_roundtrip)` and supports `effective_date` versioning plus `1.5×–2.0×` validation stress multipliers.

### 5.2 Exact Round-Trip Breakeven Tables (Explicit Fees vs. All-In Friction)

| Segment | `₹25,000` Order | `₹1,00,000` Order | `₹5,00,000` Order | `₹15,00,000` (~1 F&O Lot) | All-In Hurdle w/ `4–10 bps` Large-Cap Spread & Slippage (`@ ₹1L`) |
|---|---|---|---|---|---|
| **Equity Intraday (`MIS`)** | **`₹26.57`** (`10.63 bps`) | **`₹82.68`** (`8.27 bps`) | **`₹224.61`** (`4.49 bps`) | — | **`~12–18 bps` all-in** (`15–21 bps` @ `₹25k`) |
| **Equity Delivery (`CNC`, w/ DP)** | **`₹70.96`** (`28.38 bps`) | **`₹237.82`** (`23.78 bps`) | **`₹1,127.75`** (`22.55 bps`) | — | **`~28–34 bps` all-in** (`32–38 bps` @ `₹25k`) |
| **NSE Futures *(Post-Apr 2026)*** | `₹31.84` (`12.74 bps`)* | `₹103.75` (`10.38 bps`)* | **`₹329.97`** (`6.60 bps`) | **`₹895.52`** (`5.97 bps`) | **`~10–14 bps` all-in** (`5.66 bps` floor exceeds `3.55 bps` MIS) |
| **NSE Options *(on Premium)*** | **`₹106.47`** (`42.59 bps`) | **`₹284.29`** (`28.43 bps`) | **`₹1,232.63`** (`24.65 bps`) | — | **`~60–180+ bps` all-in** *(wide option spreads)* |

*\*Illustrative notional; actual NSE F&O 1-lot contract values are typically ₹5L–₹15L+. Note that after the April 1, 2026 STT hike, **1× cash-backed Equity Intraday (`MIS`, `3.55 bps` floor) has a lower statutory cost floor than Equity Futures (`5.66 bps` floor)**, though Futures are taxed as non-speculative business income rather than `MIS` speculative income (see [08](./08-historical-data-licensing-and-tco.md#3-indian-income-tax--regulatory-accounting-rules)).*

**Line-by-Line Verification for Canonical `MIS` Benchmarks (`exact` vs. `contract_note` STT Rounding)**:
- **`MIS @ ₹25,000`**: Brokerage `2 × (0.0003 × 25,000) = ₹15.00` + raw STT `0.00025 × 25,000 = ₹6.25` + NSE Tx `2 × 0.0000307 × 25,000 = ₹1.535` + SEBI `2 × 10^-6 × 25,000 = ₹0.05` + Stamp `0.00003 × 25,000 = ₹0.75` + GST `0.18 × (15.00 + 1.535 + 0.05) = ₹2.9853` = **`₹26.57` (`10.63 bps`, `exact` unrounded mode)**. With Zerodha contract-note integer-rupee STT rounding (`round_₹1(6.25) = ₹6.00`), the net total is **`₹26.32`** (`₹26.33` if each line item rounds to `0.01`). `ZerodhaNSECostModel` exposes both `rounding_mode="exact"` and `rounding_mode="contract_note"`.
- **`MIS @ ₹1,00,000`**: Brokerage capped at `₹20 + ₹20 = ₹40.00` + STT `₹25.00` + NSE Tx `₹6.14` + SEBI `₹0.20` + Stamp `₹3.00` + GST `0.18 × (40.00 + 6.14 + 0.20) = ₹8.3412` = **`₹82.68` (`8.27 bps`, identical in both modes)**.
- **`MIS @ ₹5,00,000`**: Brokerage `₹40.00` + STT `₹125.00` + NSE Tx `₹30.70` + SEBI `₹1.00` + Stamp `₹15.00` + GST `0.18 × (40.00 + 30.70 + 1.00) = ₹12.906` = **`₹224.61` (`4.49 bps`, identical in both modes)**.
- **`CNC @ ₹25,000` (overnight, male `₹15.34` DP)**: Unrounded `exact` total = **`₹70.96`** (`28.38 bps`); per-line `0.01` `contract_note` rounding (`1.54` NSE Tx + `0.29` GST) = **`₹70.97`**. **`CNC @ ₹1,00,000`**: **`₹237.82`** (`23.78 bps`).

### 5.3 Mathematical Proof: Why "Hundreds of Trades/Minute" Is Blocked & Ruins Capital vs. `5–15 RT/Day` (D1)

Assume an NSE continuous session of $T_{\text{sess}} = 375\text{ minutes}$ (`09:15–15:30 IST`), `MIS` equity order size $N$ (`₹1,00,000`), explicit round-trip fee $c_{\text{fee}}$ (`₹82.68`, `8.27 bps`), and minimum realistic bid-ask spread/slippage of **$+2.0\text{ bps}$** (`₹20.00` per RT — note that even 1 minimum `₹0.10` tick on a `₹1,500` large-cap is `0.67 bps/leg = 1.33 bps` minimum spread before impact), yielding $c_{\text{all-in}} = 10.27\text{ bps}$ (`₹102.68/RT`, or `12.63 bps` / `₹31.57/RT` at `₹25,000` notional).

#### Proof Part 1 — Hard API & Regulatory Walls
1. **Rate & Daily Quota Wall**: At `200 trades/min` (`100 RT/min = 200 orders/min`), Zerodha's hard daily cap of **`5,000 orders/day`** is exhausted in $5{,}000 / 200 = \mathbf{25\text{ minutes}}$ (by `09:40 IST`). At Kite's burst limit of `400 orders/min` (`200 RT/min`), the daily quota is exhausted in **12.5 minutes** (`09:27:30 IST`), and any burst exceeding `10 OPS` triggers immediate HTTP `429` rejections (which **still count** toward the `5,000/day` cap) and breaches SEBI's un-registered retail threshold.

#### Proof Part 2 — Deterministic Capital Ruin Time
Even ignoring rate blocks, expected capital remaining after $K$ round-trips per minute with zero-mean micro-alpha is:

$$E_t = E_0 - K \cdot t \cdot c_{\text{RT}} \implies t_{\text{ruin}} = \frac{E_0}{K \cdot c_{\text{RT}}}$$

For initial capital $E_0 = N$ (`₹1,00,000`) at $K = 100\text{ RT/min}$ (`200 trades/min`):
- **Fee-only ruin time**: $t_{\text{ruin}} = \frac{100{,}000}{100 \times 82.68} = \mathbf{12.10\text{ minutes}}$.
- **Realistic (`+2 bps` spread) ruin time**: $t_{\text{ruin}} = \frac{100{,}000}{100 \times 102.68} = \mathbf{9.74\text{ minutes}}$.

| Trading Cadence (`375 min/day`) | Round-Trips / Day (`Orders`) | Order Notional | Fee-Only Drag / Day | All-In Drag / Day (`+2 bps` Spread) | Feasibility & Capital Impact |
|---|---|---|---|---|---|
| **`200 trades/min` (`100 RT/min`)** | `37,500 RT` (`75,000 ord`) | `₹1,00,000` | `₹31,00,545 / day` | `₹38,50,545 / day` | **ILLEGAL / BLOCKED:** Hits `5,000/day` wall in `25 min`; **wipes `₹1L` in `9.7–12.1 min`** |
| **Kite Max `400 ord/min` (`200 RT/min`)** | `75,000 RT` (`1,50,000 ord`) | `₹1,00,000` | `₹62,01,090 / day` | `₹77,01,090 / day` | Hits `5,000/day` wall in `12.5 min`; **wipes `₹1L` in `4.9–6.1 min`** |
| **Kite Daily Cap (`5,000 ord/day`)** | `2,500 RT` (`5,000 ord`) | `₹25,000` | `₹66,426 / day` (`266%`) | `₹78,926 / day` (`316%`) | **Destroys `2.66×–3.16×` entire capital in 1 session** |
| **Kite Daily Cap (`5,000 ord/day`)** | `2,500 RT` (`5,000 ord`) | `₹1,00,000` | `₹2,06,703 / day` (`207%`) | `₹2,56,703 / day` (`257%`) | **Destroys `2.07×–2.57×` entire capital in 1 session** |
| **High-Churn Intraday (`20 RT/day`)** | `20 RT` (`40 ord`) | `₹1,00,000` | `₹1,654 / day` (`1.65%`) | `₹2,054 / day` (`2.05%`) | Heavy hurdle; requires sustained multi-signal edge |
| **D1 Target (`5–15 RT/day`)** | **`5–15 RT` (`10–30 ord`)** | **`₹1,00,000`** | **`₹413–₹1,240 / day`** (`0.41%–1.24%`) | **`₹513–₹1,540 / day`** (`0.51%–1.54%`) | **Viable Sweet Spot** on `5m–30m` bars (`40–150 bps` moves = `4×–15×` friction) |
| **Scaled Position (`5 RT/day`)** | `5 RT` (`10 ord`) | `₹5,00,000` | `₹1,123 / day` (`0.22%`) | `₹1,623 / day` (`0.32%`) | Optimal fee amortization (`4.49 bps` fees + `2 bps` spread = `6.49 bps`) |

#### Proof Part 3 — Volatility Scaling Trap ($\sigma_t \propto \sqrt{t}$) & Infrastructure Asymmetry
1. **Signal-to-Cost Collapse at Sub-Minute Horizons**: By Brownian scaling, if a NIFTY 50 large-cap exhibits typical intraday 1-minute volatility $\sigma_{1\text{m}} \approx 5\text{-}10\text{ bps}$, then:
   - $\sigma_{10\text{s}} = \sigma_{1\text{m}} / \sqrt{6} \approx \mathbf{2.0\text{-}4.1\text{ bps}}$
   - $\sigma_{1\text{s}} = \sigma_{1\text{m}} / \sqrt{60} \approx \mathbf{0.65\text{-}1.29\text{ bps}}$
   Because unavoidable friction (`10.3–12.6 bps`) is **`8×–15×` larger than 1-second price movement**, even an oracle with high short-horizon directional accuracy generates negative expected return after costs.
2. **Retail Feed & Execution Asymmetry**: Retail Kite API clients receive ~1 Hz snapshots (`50–800 ms` relay jitter) over public internet (`45–55 ms` REST RTT from AWS Mumbai `ap-south-1`), competing against exchange-colocated market makers running raw TBT multicast (`<100 µs`) without `market_protection` latency penalties.
3. **Why D1 + D2 Target Selective Horizons**: Extending holding horizons to **`5m–30m`** raises typical realized move magnitude to $\sigma_{15\text{m}-30\text{m}} \approx 20\text{-}60\text{ bps}$ (targeting `40–150 bps` selective setups), while **D2's `>= 3.0×` Fee-Aware Edge Gate** (requiring expected move $\ge 3.0 \times c_{\text{all-in}}$, i.e., `>= 36–54 bps` against `12–18 bps` all-in @ `₹1L` MIS, or `>= 45–63 bps` @ `₹25k` MIS) mathematically blocks negative-EV churning before orders leave the client.

---

## 6. Verified Sources & Regulatory Citations (December 2026)

- **Zerodha Kite Connect v3 & Sandbox**:
  - [Kite Connect API Pricing](https://zerodha.com/products/api/) & [What Are the Charges for Kite APIs](https://support.zerodha.com/category/trading-and-markets/general-kite/kite-api/articles/what-are-the-charges-for-kite-apis)
  - [Kite WebSocket (`KiteTicker`) Documentation](https://kite.trade/docs/connect/v3/websocket/)
  - [Kite Exceptions & Rate Limits](https://kite.trade/docs/connect/v3/exceptions/) · [Kite Market Quotes Limits](https://kite.trade/docs/connect/v3/market-quotes/#limits) · [Kite Historical Candle API](https://kite.trade/docs/connect/v3/historical/) · [Kite Orders API](https://kite.trade/docs/connect/v3/orders/)
  - [Kite User Auth & Daily Expiry](https://kite.trade/docs/connect/v3/user/) · [Kite Official Sandbox Docs](https://kite.trade/docs/connect/v3/sandbox/) · [`pykiteconnect` GitHub Releases (`v5.2.2`)](https://github.com/zerodha/pykiteconnect/releases)
- **SEBI & NSE Retail Algo Compliance**:
  - [Zerodha April 2026 SEBI Retail Algo Compliance Notice (Static IP, Rate Limits, Order Types)](https://kite.trade/forum/discussion/15912/preparing-to-comply-with-sebis-retail-algo-rules-static-ip-ratelimits-order-types)
  - [Zerodha Static IP Registration Guide](https://support.zerodha.com/category/trading-and-markets/general-kite/kite-api/articles/static-ip)
  - [NSE Circular `NSE/INSP/77559` (Nov 20, 2026 — Tech-Savvy Retail Undertaking PDF)](https://nsearchives.nseindia.com/content/circulars/INSP77559.pdf)
- **NSE Sessions, Closing Auction & Tick Sizes**:
  - [Zerodha Intraday Auto-Square-Off Timings (`15:25 IST`)](https://support.zerodha.com/category/trading-and-markets/trading-faqs/market-sessions/articles/intraday-auto-square-off-timings)
  - [NSE Closing Auction Session (CAS) — SEBI Circular `HO/47/11/11(3)2025-MRD-POD2/I/23843/2026` (Oct 15, 2026, eff. Dec 7, 2026)](https://www.sebi.gov.in/) · [Zerodha Market Session Timings](https://zerodha.com/marketintel/bulletin/)
  - [NSE Price-Linked Tick Size Revision (Apr 15, 2025 Onwards)](https://zerodha.com/marketintel/bulletin/408151/revision-in-tick-size-for-nse-derivatives-and-cash-segment-from-april-15-2025)
- **2026 Transaction Costs & Statutory Taxes**:
  - [Zerodha Official Brokerage & Statutory Charges](https://zerodha.com/charges/)
  - [Zerodha STT Schedule (Post-Budget Apr 1, 2026)](https://support.zerodha.com/category/account-opening/resident-individual/ri-charges/articles/how-is-the-securities-transaction-tax-stt-calculated)
  - [Zerodha Exchange Transaction Charges](https://support.zerodha.com/category/account-opening/resident-individual/ri-charges/articles/exchange-transaction-charges)
