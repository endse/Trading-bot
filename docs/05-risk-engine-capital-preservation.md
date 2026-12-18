# 05 — Zero-Debt Risk Engine & Strict Capital Preservation

> **Document Suite**: [Documentation Hub](./README.md) · **Related**: [01 — Market Microstructure & SEBI](./01-market-microstructure-kite-sebi.md) · [02 — Forecasting, Strategy-Training & Validation](./02-training-algorithm-prism-qd.md) · [03 — Multi-Model Architecture (Future)](./03-multi-model-architecture.md) · [04 — Trading Harness & Simulator](./04-trading-harness-simulator.md) · [06 — Codebase Audit & Backlog](./06-codebase-audit-and-roadmap.md) · [07 — Operations Runbook](./07-operations-runbook.md) · [08 — Historical Data, Licensing & TCO](./08-historical-data-licensing-and-tco.md) · [09 — Database Schema & ADRs](./09-database-schema-and-adr.md)
>
> **Scope & Status**: Specification for the non-bypassable 10-layer deterministic `RiskGovernor` (`app/risk/governor.py`), immutable `HardRiskLimits` (`app/risk/limits.py`), global kill-switch (`app/risk/kill_switch.py`), and Mode 4 Live Promotion & Reconciliation Guard (`app/harness/promotion.py`, `app/execution/broker_kite.py`). Links to `../app/*`, `../storage/*`, and `../tests/*` point to verified Day-1 baseline files.

---

## 1. Risk Posture (D5) & Mathematical Honesty: Zero Debt vs. Zero Loss

Under **Decision D5 (Strict Capital Preservation & Two-Bucket Floor)**, the architecture draws an explicit mathematical boundary between what can be **100% guaranteed by construction** (`Zero Debt`) and what is **mathematically impossible on directional markets** (`Zero Loss on every trade`).

### 1.1 Zero Debt (`Cash >= 0`, `Equity >= 0`, Zero Margin Calls): 100% Enforceable

In Indian retail equities and derivatives, account debt or broker debit balances arise from only three mechanisms:
1. **Leverage / Margin Borrowing**: Margin Trading Facility (MTF), leveraged `>1×` intraday positions, or futures mark-to-market (MTM) margin shortfalls.
2. **Unbounded Short Liabilities**: Writing uncovered options or **shorting intraday equity (`MIS` SELL first)**—if an intraday short locks at Upper Circuit and fails delivery at `15:30 IST`, NSE's T+1 auction settlement can penalize up to **~20% above closing price**, pushing a cash account negative overnight.
3. **Unreserved Charges & Penalties**: Brokerage, STT, exchange fees, CDSL DP charges (`₹15.34`), or Zerodha RMS auto-square-off penalties (`₹59`) exceeding residual free cash, triggering Zerodha's `₹20`/order debit-balance penalty and `18% p.a.` interest.

This system eliminates all three debt pathways permanently through **four enforceable invariants**:

| Enforcement Layer | Concrete Mathematical / Code Invariant |
|---|---|
| **1. Long-Only 1× Cash Equity (`MIS` Live MVP)** | Trade **only** **1.0× unleveraged long-only `MIS`** in live/shadow MVP (with mandatory `15:15 IST` self-flatten). **Zero** intraday short equity, zero futures, zero short options, zero MTF, zero collateral pledging. `CNC` swing is benchmarked offline and unlocked for live execution only after DDPI, `kite.holdings()`, broker-side GTT stops, and `T-1` ex-date flatten rules are verified (`ADR-002`). |
| **2. Atomic Pre-Trade Cash + Fee + Buffer Lock** | Before any `BUY` order leaves `PortfolioLedger`, atomically lock `reserved_cash = qty * limit_price_collar + max_RT_cost_and_DP` while maintaining an **account-wide minimum free cash reserve of `₹500.00`** (`cash >= ₹500.00` portfolio-wide, not `₹500` multiplied per concurrent order). Because a 1× fully paid share has price bounded below by `₹0`, maximum loss $\le \text{paid principal}$, guaranteeing `cash >= ₹500` and `equity >= 0` by construction. |
| **3. PostgreSQL DB-Level Constraints** | `virtual_portfolios` in [`storage/postgres/schema.sql`](../storage/postgres/schema.sql) enforces `CHECK (cash >= 0)`, `CHECK (reserved_cash >= 0)`, and `CHECK (equity >= 0)`—any bug attempting negative balance fails at commit time. |
| **4. Collared `LIMIT` Orders Only** | Zero naked `MARKET` or `SL-M` orders (banned via Kite API effective 1 April 2026 under `NSE/MSD/67753`; requires `kiteconnect >= 5.2.2` `market_protection`). Prevents spike fills above reserved cash. |

### 1.2 Why "Zero Loss on Every Trade" Is Mathematically Impossible

- **No-Arbitrage Law**: For any directional asset position with positive expected excess return $\mathbb{E}[r] > r_f$, variance must satisfy $\sigma > 0$ and downside probability $P(r < 0) > 0$; otherwise an unbounded riskless arbitrage machine would exist and vanish instantly.
- **Immediate Negative Mark-to-Market**: Every NSE trade enters at an immediate mark-to-market deficit equal to `-(spread + entry_fees + exit_fees)`: **`-12 to -18 bps`** all-in on a `₹1,00,000` `MIS` trade (`8.27 bps` explicit charges + `4–10 bps` spread/slippage), **`-15 to -21 bps`** on a `₹25,000` `MIS` trade (`10.63 bps` explicit), and **`-28 to -34 bps`** on a `₹1,00,000` overnight `CNC` trade (`23.78 bps` explicit including `₹15.34` DP).
- **Gap & Lower-Circuit (`LC`) Slippage**: A protective stop-loss is a trigger, not a fill guarantee. Overnight gaps (in the optional `CNC` sleeve) or sudden intraday Lower Circuit freezes where `bids == []` can leave sell orders unfilled below the stop level (explicitly modeled by [`SimulatedBroker`](./04-trading-harness-simulator.md#57-market-wide-circuit-breakers-mwcb-price-bands--feed-freeze)).

### 1.3 Capital Preservation Architecture: Two-Bucket Wealth Floor + Optional Continuous CPPI (`ADR-004`)

Stacking an internal `95%` CPPI choke (`m = 3.0` -> `15%` max exposure) inside a `₹1L–₹5L` retail sleeve creates a tradeability deadlock (`15% × ₹25k Canary = ₹3,750`, which cannot buy 1 share of `TCS`/`LT`), while an abrupt `0.97 * HWM` ratchet above `1.02 * C_0` causes a discontinuous `56%` exposure collapse when profitable. **Decision `ADR-004`** resolves this cleanly by separating total-wealth principal protection from active-sleeve sizing:

#### Primary Architecture (`₹1L–₹5L` MVP Sleeve) — Two-Bucket Yield-Funded Sleeve
- **Bucket 1 (`90%–95%` of total wealth)**: Held **outside the trading bot** in sovereign Indian Treasury Bills (T-Bills) or an RBI/G-Sec Liquid ETF yielding `~6.0%–6.8%` pre-tax (**`~4.13%–4.68%` post-tax** at a `31.2%` marginal tax slab; see [08 — Tax Rules](./08-historical-data-licensing-and-tco.md#3-indian-income-tax--regulatory-accounting-rules)).
- **Bucket 2 (`5%–10%` of total wealth = `₹1L–₹5L` active bot capital $C_0$)**: Fully deployable up to **`100%` `1×` cash-backed** (`0` leverage) governed by the 10-layer `RiskGovernor` (`-1.0%` daily kill-switch, `-3.0%` half-size degrade, `-5.0%` hard drawdown halt, per-trade SL `<= 1.0%`). Because Bucket 2 is never artificially throttled to `15%`, a `₹1L` sleeve can execute `₹25k–₹50k` orders (`8.27–10.63 bps` fee amortization, `10–40` shares per trade).
- **Post-Tax Wealth Sizing Example (`₹25,00,000` Total Wealth)**: `₹23,75,000` (`95%`) sits in T-Bills/Liquid ETF earning `~₹1,42,500–₹1,61,500/yr` pre-tax (**`~₹98,080–₹1,11,150/yr` post-tax** at `31.2%`), covering the `₹1,00,000` active Bucket 2 sleeve plus `~₹16k–₹22.7k/yr` Lean MVP fixed infrastructure burn (`08` §4.2).

#### Optional Inside-Bot CPPI (`>= ₹10,00,000` Active Sleeve Only)
For scaled active sleeves (`>= ₹10L`) enabling internal CPPI alongside Two-Bucket wealth protection, use a **continuous, kink-free cushion-preserving ratchet** (never `0.97 * HWM` with a `1.02` step cliff):
$$F_t = \max\!\big(F_{t-1},\; 0.95 \cdot C_0,\; 0.95 \cdot \text{HWM}_t\big), \qquad K_t = \max(0,\; E_t - F_t), \qquad X_t = \min\!\big(E_t,\; m \cdot K_t\big) \quad (m \in [1.5, 3.0])$$
This preserves a continuous `5%` cushion from HWM (no profit-ratchet cliff) and aligns `K_t = 0` cleanly with Layer 9's `-5.0%` `HARD_HALT`, while Layer 9's `-3.0%` half-size degrade operates inside the remaining `2%` cushion. For `₹1L–₹5L` MVP accounts, internal CPPI defaults to disabled (`cppi_enabled=False`, `X_t = E_t`), leaving `-5.0%` Layer 9 `HARD_HALT` as the sleeve capital floor.

---

## 2. Non-Bypassable 10-Layer Deterministic `RiskGovernor`

**Hard Architectural Rule**: `RiskGovernor` (`app/risk/governor.py`) is pure, synchronous, deterministic `Decimal` code placed **strictly below** any evolved `StrategyGenome` or future Tier-1/Tier-2 overlays, and **strictly above** `PortfolioLedger` and `ExecutionBroker`.

Immutable `HardRiskLimits` (`app/risk/limits.py`) are loaded exclusively from verified server environment/configuration—**never** from genome JSON or LLM responses. Any `StrategyGenome.risk_overrides` field can only *tighten* a ceiling:

$$\text{effective\_limit} = \min(\text{genome\_override},\; \text{HARD\_LIMITS.value})$$

### 2.1 Sequential Pre-Trade Gate vs. Autonomous Tick Stop/Halt Lifecycle

```mermaid
flowchart TD
    INT["Pre-Trade: OrderIntent from Policy (Zero LLM on Tick)"] --> L1["L1: Zero-Debt Gate (BUY open, 1x MIS/CNC, Collar LIMIT, Cash+Fee+₹500 Reserve)"]
    L1 -->|"Fail"| REJ["REJECTED -> log risk_events"]
    L1 -->|"Pass"| L2["L2: Session & Feed Health (CONTINUOUS_ACTIVE, FRESH, >1% from UC/LC, no MWCB)"]
    L2 -->|"Fail / Stale"| REJ
    L2 -->|"Pass"| L3["L3: Default-to-CASH Abstain (conf >= 0.65, vol_z <= 3.0, spread <= 2.5x med, no T2 veto)"]
    L3 -->|"Abstain"| REJ
    L3 -->|"Pass"| L4["L4: Fee-Aware Min Edge Gate (E[edge_bps] >= 3.0x RT_cost_bps)"]
    L4 -->|"Fail"| REJ
    L4 -->|"Pass"| L5["L5: Sleeve Exposure Cap (1x E_t in MVP; optional 0.95 CPPI if >=₹10L)"]
    L5 -->|"K_t <= 0"| HALT["HALT_TO_CASH -> Cancel Open Orders"]
    L5 -->|"Pass / Clip"| L6["L6: 0.25x Kelly + Vol + Risk + Concentration Sizer (qty >= 1)"]
    L6 -->|"qty < 1"| REJ
    L6 -->|"Pass / Clip"| L8["L8/L9 Pre-Check: Verify not in DAILY_HALT (-1%) or HARD_HALT (-5%)"]
    L8 -->|"Halted"| REJ
    L8 -->|"Pass"| L10["L10: 3-Loss 45m Cooldown + <= 5 OPS + <= 20 Trades/Day + Reject CB"]
    L10 -->|"Blocked"| REJ
    L10 -->|"APPROVED / CLIPPED"| LOCK["PortfolioLedger.reserve_for_order() -> ExecutionBroker"]

    TICK["Tick/Bar Hook: RiskGovernor.on_market_event()"] --> L7["L7: Mandatory SL + (+0.5R BE Lock) + ATR Trail + Time-Stop + 15:15 Flatten"]
    TICK --> L8B["L8/L9 Continuous: -1.0% Daily Loss -> FLATTEN_ALL; -3% Degrade / -5% HARD_HALT"]
```

*(Note: Pre-trade `evaluate()` checks entry/exit intents through L1–L6, L8/L9 state, and L10; autonomous tick/bar `on_market_event()` continuously enforces Layer 7 position management, Layer 8 `-1.0%` daily kill-switch, Layer 9 `-3%`/`-5%` drawdown triggers, and `15:15 IST` `MIS_FORCE_SQUAREOFF`. Exit/flatten orders bypass entry-blocking gates L3/L4/L5/L6/L10-trade-cap and always hold priority inside Layer 10's reserved `<= 5 OPS` headroom.)*

### 2.2 Master Summary of the 10 Deterministic Layers

| Layer | `rule_code` | Canonical Default / Formula | Hard Cap Behavior | Action on Trigger |
|---|---|---|---|---|
| **1. Zero-Debt Gate** | `DEBT_INVARIANT` | `side=="BUY"` to open; `product in {MIS, CNC}`; `lev <= 1.0`; `free_cash >= qty*collar + max_RT_cost` & account reserve `>= ₹500`; collared `LIMIT`/`SL_LMT`/`MARKET_COLLAR` only. | Immutable (`1.0×` max) | `REJECTED` |
| **2. Session & Feed Gate** | `SESSION_OR_STALE` | `CONTINUOUS_ACTIVE` for entries (exits ok in `NO_NEW_MIS`/`MIS_FORCE_SQUAREOFF`); `market_data_status == "FRESH"`; `>1%` inside UC/LC; no MWCB halt. | Immutable | `REJECTED` / `FREEZE` |
| **3. Default-to-CASH Abstain** | `LOW_CONFIDENCE` | Reject entry if `regime_conf < 0.65`, `vol_z > 3.0`, `spread_bps > 2.5 * median_spread_bps`, or optional Tier-2 `veto_active == True` (fail-open to local quant guards if Tier-2 absent/expired). | Genome can raise `conf`, never `< 0.65` | `REJECTED` (sit in CASH) |
| **4. Fee-Aware Min Edge Gate** | `INSUFFICIENT_EDGE` | $\hat{E}[\Delta p_{\text{bps}}] \ge k_{\text{edge}} \cdot (\text{RT\_Fees}_{\text{bps}} + \text{Spread}_{\text{bps}} + \widehat{\text{Slip}}_{\text{bps}})$, canonical **`k_edge = 3.0`** (floor `2.5`). | Hard floor `2.5×`, canonical `3.0×` | `REJECTED` |
| **5. Sleeve Exposure / CPPI Cap** | `CPPI_FLOOR_CAP` | MVP (`₹1L–₹5L`): `gross_exp <= 1.0 * E_t` (Two-Bucket outer floor). Optional (`>= ₹10L`): $F_t = \max(F_{t-1}, 0.95 C_0, 0.95 \text{HWM}_t)$, $K_t = \max(0, E_t - F_t)$, `gross_exp <= min(E_t, m*K_t)`. | Leverage `<= 1.0×`, `m <= 3.0` | `CLIPPED` or `HALT` |
| **6. `0.25×` Kelly + Vol + Risk Sizer** | `POSITION_SIZER` | `qty = floor(min(0.25*Kelly*E, vol_target_notional, (risk_budget_inr * entry)/(entry - stop + slip), max_sym_pct*E) / entry)` + sector cap (`max 2` banks). | `Kelly <= 0.25×` (`0.25` fallback if `q_t=None`), `risk <= 0.35% E_t` | `CLIPPED` or `REJECTED` |
| **7. Mandatory SL + `+0.5R` BE Lock** | `STOP_AND_LOCK` | Entry must include `SL <= 1.0%` (`0.4%–1.0%` MIS). At `+0.5R` (and `>= 2× RT_cost`), ratchet SL to **`entry + RT_cost + 1 tick`**; above `+1.0R` ATR trail / `65%` gain lock; time-stop `T_max`; `15:15 IST` Cancel-Before-Flatten. | `SL <= 1.0%`, BE lock `<= 1.0R` | Automated Exit / Modify |
| **8. `-1.0%` Daily Loss Kill-Switch** | `DAILY_LOSS_HALT` | `(realized_pnl_today + unrealized_pnl) <= -0.01 * day_start_equity` (or `-₹500/day` in Canary Stage 1) -> OCO cancel SL, flatten MIS, lock session. | Hard ceiling `-1.0%` | `FLATTEN_ALL` + `DAILY_HALT` |
| **9. `-3%` / `-5%` Drawdown Ladder** | `DRAWDOWN_HALT` | `-3.0%` from HWM -> `0.5×` size multiplier; `-5.0%` from HWM -> `HARD_HALT` (manual audit & reset required). | Hard ceiling `-5.0%` | `DEGRADE` / `HARD_HALT` |
| **10. Streak, Rate & Reject Caps** | `STREAK_OR_RATE` | `3` consecutive losses -> `45m` cooldown + `0.5×` size; client throttle **`<= 5 OPS`**, **`<= 20` trades/day** (hard max `25`), **`<= 20` mods/order**; `3` symbol rejects -> disable symbol; `5` rejects/`60s` -> `HALT`. | Hard max `5 OPS`, `25` trades/day, `20` mods | `REJECTED` / `COOLDOWN` / `HALT` |

---

## 3. Detailed Specification of Layers 1–10

### Layer 1: Zero-Debt Gate (`DEBT_INVARIANT`)
Validates structural compliance before any capital calculation:
1. Only `BUY` intents may open a position (`SELL` qty must satisfy `0 < sell_qty <= held_long_qty - open_sell_qty`, forbidding accidental net-short flips).
2. `product` must be `MIS` or `CNC` (no `NRML`, options, or futures).
3. `order_type` must be collared (`LIMIT`, `SL_LMT`, or `MARKET_COLLAR` with explicit `market_protection`).
4. Total portfolio gross market value + pending entry reservation cannot exceed `1.0 × equity` (`leverage <= 1.0`).
5. `PortfolioLedger` verifies free cash covers the order plus the account-wide `₹500.00` free-cash reserve:
   $$\text{cash\_needed} = \text{qty} \times P_{\text{collar}} + \widehat{\text{Cost}}_{\text{RT}}(\text{qty}, P_{\text{collar}}, \text{product}), \qquad (\text{free\_cash} - \text{cash\_needed}) \ge \text{₹500.00}$$

### Layer 2: Session, Feed Freshness & Circuit Gate (`SESSION_OR_STALE`)
- **Session Phase Enforcement**: New entries allowed **only** in `CONTINUOUS_ACTIVE` (`09:15–15:05 IST` for `MIS`, or optional `09:20–15:05` open-volatility guard; `CNC` offline/future mode allowed until `15:25 IST` and **must flatten `T-1` ahead of corporate-action ex-dates** once enabled). At `15:05 IST` (`NO_NEW_MIS`), all new `MIS` entries reject immediately; at `15:15 IST` (`MIS_FORCE_SQUAREOFF`), `RiskGovernor.on_market_event()` executes the **Cancel-Before-Flatten OCO barrier** (cancel resting `SL_LMT`, await `CANCELLED` ack, then flatten `MIS` inventory).
- **Strict Freshness**: Requires `market.market_data_status == "FRESH"` (`tick_age <= stale_threshold_seconds`). The legacy `> 7 days = FRESH` bypass in [`app/state_manager.py`](../app/state_manager.py#L54-L55) is **removed completely** in PR-1 (`test_market_state_manager_tracks_latest_tick` injects `clock=lambda: ts`).
- **Circuit Proximity Guard**: Rejects new `BUY` entries if `ltp` is within `1.0%` of `upper_circuit_limit` or within `1.0%` of `lower_circuit_limit`, or if an index MWCB halt is active.

### Layer 3: Default-to-CASH Abstain (`LOW_CONFIDENCE`)
Designed around the principle that **sitting in `CASH` is an active, zero-fee position**:
- Rejects entries if:
  - `regime_conf < 0.65` (from deterministic Loop-1 regime model or `StrategyGenome.regime_filter.min_confidence`, never `< 0.65`)
  - `features.vol_zscore > 3.0` (extreme volatility spike / news shock)
  - `features.spread_bps > 2.5 * features.median_spread_bps` (liquidity withdrawal / book thinning)
  - Optional Stage-2 Tier-2 overlay (`harness:regime:latest` / `harness:overlay:{symbol}`) explicitly has `veto_active == True` while its `TTL = max(2.5 × trigger_interval, 180s)` is valid. If Tier-2 is disabled (MVP) or its TTL expires, Layer 3 **fails open to the three local quantitative guards above** rather than blocking trading.

### Layer 4: `>= 3.0×` Fee-Aware Minimum Expected Edge Gate (`INSUFFICIENT_EDGE`)
Structurally prevents fee churn and "hundreds of trades/minute" mathematical ruin by requiring expected gross move to clear at least **`3.0×`** total estimated round-trip friction (`HardRiskLimits` floor `2.5×`, canonical default `3.0×`):

$$\hat{E}[\Delta p_{\text{bps}}] \ge 3.0 \times \Big(\text{RT\_Fees}_{\text{bps}} + \text{Spread}_{\text{bps}} + \widehat{\text{Slip}}_{\text{bps}}\Big)$$

| Order Size & Product | Explicit 2026 Zerodha Fees (`bps`) | Est. Spread + Slippage (`bps`) | Total All-In RT Friction (`bps`) | Required `3.0×` Gross Edge Hurdle |
|---|---|---|---|---|
| **`MIS` `₹25,000`** | `10.63 bps` (`₹26.57` exact / `₹26.32` CN) | `4–10 bps` | `15–21 bps` | **`>= 45–63 bps`** (`+0.45%` to `+0.63%`) |
| **`MIS` `₹1,00,000`** | `8.27 bps` (`₹82.68`) | `4–10 bps` | `12–18 bps` | **`>= 36–54 bps`** (`+0.36%` to `+0.54%`) |
| **`CNC` `₹1,00,000`** *(overnight)* | `23.78 bps` (`₹237.82`) | `4–10 bps` | `28–34 bps` | **`>= 84–102 bps`** (`+0.84%` to `+1.02%`) |

*(Note: Expected edge $\hat{E}[\Delta p_{\text{bps}}]$ comes from the deterministic rule target `tp_atr_mult * atr_14` in MVP, or Loop-1 meta-labeler EV `q_t * tp_bps - (1 - q_t) * sl_bps` once enabled; if `expected_edge_bps < hurdle`, `OrderIntent` is rejected with `INSUFFICIENT_EDGE`.)*

### Layer 5: Sleeve Exposure Limit & Optional Continuous CPPI (`CPPI_FLOOR_CAP`)
- **MVP Lean Mode (`cppi_enabled=False`, `₹1L–₹5L` sleeve inside Two-Bucket wealth architecture)**: Gross open notional + pending reservation is capped at `1.0 × E_t` (`0` leverage), allowing full `₹25k–₹50k` tradable lots without `15%` cash-lock strangulation while `-5.0%` Layer 9 protects the sleeve floor.
- **Optional Internal CPPI (`>= ₹10L` active sleeve)**: Enforces the continuous cushion-preserving floor $F_t = \max(F_{t-1}, 0.95\,C_0, 0.95\,\text{HWM}_t)$ and $K_t = \max(0, E_t - F_t)$. If $K_t \le 0$, emit `HALT_TO_CASH`; otherwise cap gross exposure at $X_t = \min(E_t, m \cdot K_t)$ with $m \le 3.0$.

### Layer 6: `0.25×` Fractional Kelly + Volatility + Risk & Concentration Sizer (`POSITION_SIZER`)
Computes `approved_qty` as the **minimum** of four independent sizing constraints, rounded down to whole NSE equity shares (`floor`):

$$\text{qty} = \left\lfloor \frac{\min\!\Big(\; 0.25 \cdot f_{\text{Kelly}} \cdot E_t,\;\; W_{\text{vol}},\;\; \dfrac{R_{\text{budget}} \cdot P_{\text{entry}}}{P_{\text{entry}} - P_{\text{stop}} + \text{slip}_{\text{share}}},\;\; w_{\text{sym\_max}} \cdot E_t \;\Big)}{P_{\text{entry}}} \right\rfloor$$

where concrete MVP defaults in `HardRiskLimits` are:
- $0.25 \cdot f_{\text{Kelly}}$: Quarter-Kelly fraction ($f_{\text{Kelly}} = \max(0, q_t - \frac{1 - q_t}{b})$), capped at `0.25×`. **MVP Fallback (`q_t=None`):** use conservative fixed `0.25 × 1.0 = 0.25` notional cap (`25%` equity per trade, further bounded by risk & symbol caps below).
- $W_{\text{vol}} = \frac{\sigma_{\text{target}} \cdot E_t}{\max(\sigma_{i, \text{ann}}, 0.05)}$ with default $\sigma_{\text{target}} = 0.15$ (`15%` annualized vol target).
- $R_{\text{budget}} = 0.0035 \cdot E_t$ (`0.35%` of equity max loss per trade; or $\min(0.0035 \cdot E_t, 0.20 \cdot K_t)$ when internal CPPI is enabled).
- $w_{\text{sym\_max}} = 0.25$ (`25%` single-stock cap on `₹1L–₹5L` sleeves, `20%` on `>= ₹5L`; overridden to `₹50,000` max single-position notional in Canary Stage 1) + **Sector Concentration Cap (`max_sector_positions = 2`)** across [`app/config.py`](../app/config.py#L15-L28):
  - `BANKS`: `{HDFCBANK, ICICIBANK, SBIN, AXISBANK}`
  - `IT`: `{INFY, TCS}`
  - `ENERGY_TELECOM_INFRA_FMCG`: `{RELIANCE}`, `{BHARTIARTL}`, `{LT}`, `{ITC}`
- If `qty < 1`, reject with `POSITION_SIZER`.

### Layer 7: Mandatory Stop-Loss, `+0.5R` Breakeven Lock, ATR Trail & Time-Stop (`STOP_AND_LOCK`)
Executed autonomously by `RiskGovernor.on_market_event()` on every tick/bar:
1. **Mandatory Initial Stop-Loss**: Every entry `OrderIntent` must carry `stop_loss_price` bounded by `max_trade_loss_bps` (`0.4%–1.0%` MIS; hard limit `<= 1.0%`). Initial per-share risk is $R_{\text{share}} = (P_{\text{entry}} - P_{\text{stop}}) + \widehat{\text{slip}}_{\text{share}}$.
2. **`+0.5R` Breakeven Lock (`entry + RT_cost + 1 tick`)**:
   - Once favorable excursion reaches **both** `unrealized_gross >= +0.5 * R_share * qty` **and** `unrealized_gross >= 2.0 * RT_cost_inr`, the Stop Manager modifies the protective `SL_LMT` order upward to:
     $$P_{\text{BE}} = \text{quantize\_tick\_up}\!\left(P_{\text{entry}} + \frac{\widehat{\text{Cost}}_{\text{RT}}}{\text{qty}} + \text{tick\_size}\right)$$
   - On a `₹1,500` stock (`tick_size = ₹0.10`, `100` shares = `₹1,50,000`, `RT_cost ≈ ₹100` = `₹1.00/share`), the stop locks at **`entry + ₹1.10`**—ensuring that barring an unfillable LC gap, a setup hitting `+0.5R` exits net green or flat after full Zerodha charges.
3. **ATR Trailing Stop / Peak Gain Lock**: Above `+1.0R`, the stop trails at $\max(P_{\text{stop}},\, P_{\text{peak}} - k_{\text{atr}} \cdot \text{ATR}_{14})$ or locks `65%` of peak net unrealized profit.
4. **Vertical Time-Stop & `15:15 IST` Cancel-Before-Flatten OCO**: Stagnant trades exceeding `max_hold_bars` (`T_max`) or `15:15 IST` trigger the OCO barrier: cancel resting `SL_LMT`, await `CANCELLED` ack, then submit collared marketable exit.

### Layer 8: `-1.0%` Daily Loss Kill-Switch (`DAILY_LOSS_HALT`)
Continuously checks `(realized_pnl_today + unrealized_pnl) <= -0.01 * day_start_equity` (or `<= -₹500.00` during Canary Stage 1). On breach:
- Immediately cancels all working `BUY` orders, executes Cancel-Before-Flatten OCO exits for all `MIS` positions, sets `risk_state = "DAILY_HALT"` until next trading day `09:00 IST` reset (`day_start_equity` resets at `08:45 IST` pre-flight), and logs `severity = "CRITICAL_HALT"`, `rule_code = "DAILY_LOSS_HALT"` in `risk_events`. *(Note: Live MVP is `MIS`-only; if `CNC` is ever enabled later, daily loss kill-switch must account for unrealized overnight `CNC` gaps and place/preserve broker GTT stops.)*

### Layer 9: `-3.0%` Half-Size Degrade / `-5.0%` Hard Drawdown Halt (`DRAWDOWN_HALT`)
Evaluated continuously against Peak Equity ($\text{HWM}_t$):
- **At `-3.0%` Drawdown** ($E_t \le 0.97 \cdot \text{HWM}_t$): Sets `size_multiplier = 0.5`, cuts `max_trades_per_day` in half, logs `WARN` in `risk_events`, and triggers automatic Mode 4 Canary demotion (Section 5.3).
- **At `-5.0%` Drawdown** ($E_t \le 0.95 \cdot \text{HWM}_t$): Triggers **`HARD_HALT`**, flattens intraday exposure, revokes `harness:live:unlock` if in Mode 4, and blocks all future trading until manual triage and re-validation.

### Layer 10: Cooldown, Trade Cap, `<= 5 OPS` Throttle & Rejection Circuit Breaker (`STREAK_OR_RATE`)
- **Consecutive Loss Cooldown**: `3` consecutive closed losing trades set `risk_state = "COOLDOWN"` for **`45 minutes`** (`cooldown_until = now + 45m`), resetting `size_multiplier = 0.5` upon expiry (`size_multiplier` restores to `1.0` after `2` consecutive profitable days or next-session reset if no `-3%` DD active; `consecutive_losses` resets at daily session start).
- **Daily Trade Budget**: Default **`20`** daily round-trips (hard ceiling `25`, canonical target `5–15`).
- **Client-Side Order Rate & Mod Throttle**: Hard ceiling **`<= 5 orders/sec`** (half of SEBI/Zerodha `10 OPS`), `<= 300 OPM`, `<= 4,000 orders/day`, and **`<= 20` modifications per order** (below Kite's `25 mods/order`, cancel-and-replace beyond 20).
- **Broker Rejection Circuit Breaker**: Because invalid/rejected orders count toward Kite's `5,000 orders/day` limit, `3` consecutive broker rejections on a symbol disable that symbol for the session, and `5` total rejections within `60s` trigger `KillSwitchController` `HARD_HALT`.

---

## 4. Global Kill-Switch & Emergency Override

Independent of per-bot `RiskGovernor` instances, `KillSwitchController` (`app/risk/kill_switch.py`) maintains an atomic Redis sentinel:
- **Redis Key**: `harness:killswitch:global` (`"0"` normal | `"1"` active + metadata hash `{reason, triggered_by, ts}`).
- **Pre-Dispatch Sync Check**: `KiteLiveBroker.submit()` and `modify()` verify `killswitch == "0"` synchronously immediately prior to HTTP dispatch.
- **Activation Channels**:
  1. Operator REST API: `POST /harness/risk/kill-switch` with `{"action": "ACTIVATE", "reason": "..."}` or `POST /harness/live/disarm`.
  2. Automatic safety triggers: `-1.0%` daily loss, `-5.0%` HWM drawdown, `15:20 IST` unsquared MIS alarm, daily `06:00 IST` Kite `TokenException`, `5` broker rejects in `60s`, Redis/Postgres connectivity loss in Mode 4, or confirmed post-grace Broker Reconciliation Divergence.
  3. Manual fallback: Direct Zerodha Kite Web / Mobile login square-off if host network or VPS fails ([07 — Operations Runbook](./07-operations-runbook.md)).

---

## 5. Mode 4 Live Execution Gate, Promotion Proof, Canary Ramp & Reconciliation

`KiteLiveBroker` (`app/execution/broker_kite.py`) is **hard-disabled by default** and follows a four-stage progression before touching real NSE capital.

### 5.1 4-Lock Live Execution Unlock

`KiteLiveBroker.__init__()` raises `LiveExecutionLockedError` unless **all four independent locks** evaluate `True` simultaneously:

1. **Environment Lock**: `LIVE_TRADING_ENABLED=true` (explicitly `false` by default in `.env.example` and server config).
2. **Capital Cap Lock**: Non-empty positive `LIVE_CAPITAL_CAP_INR` (`Decimal > 0`) configured in server environment; any API arming request `capital_cap_inr` is clamped to `min(req.capital_cap_inr, LIVE_CAPITAL_CAP_INR)` so HTTP payloads can never raise the env ceiling.
3. **Time-Bounded Redis Lease (`LIVE_UNLOCK_TOKEN`)**: Operator-signed token stored at `harness:live:unlock` with strict Redis TTL (`EX 28800`, max 8-hour single trading-day lease, auto-expiring after close).
4. **Explicit Mode & Valid Proof**: CLI/API launch flag explicitly passes `mode == "LIVE"` AND references a valid, non-expired `promotion_proofs.proof_id` (`passed == True` and `expires_at > now`).

### 5.2 Automated Promotion Proof Gate (`promotion_proofs`)

To generate a passing `promotion_proofs` row via `POST /harness/genomes/{genome_id}/evaluate-promotion`, the candidate `StrategyGenome` must prove **every** criterion deterministically from Postgres telemetry:

| Criterion Category | Required Passing Threshold | Verification Source |
|---|---|---|
| **Offline Statistical Validation** | `CPCV` (`N=10, k=2`, `9` OOS paths) median net Sharpe **`>= 1.2`** under `1.5×` stress (`>= 1.0` at `2.0×`), `0` losing paths; per-period **`DSR >= 0.95`** (`MinTRL` passed); **`PBO < 0.20`**; Hansen SPA **`p < 0.05`**; `WFE >= 0.50` + Holdout Vault pass. | `runs` (`BACKTEST`, `data_source='VENDOR'`), `daily_pnl` |
| **Live-Tick Shadow Duration** | **`>= 20` live shadow NSE sessions** (`15` min `MIS` / `20` min `CNC` floor; canonical `>= 20` sessions). *(Synthetic runs excluded.)* | `runs` (`PAPER_LIVE`, `data_source != 'SYNTHETIC'`), `daily_pnl` |
| **Minimum Sample & Regime Diversity** | **`>= 50` completed round-trip shadow trades** spanning **`>= 2` distinct volatility regimes**. | `roundtrip_trades`, `daily_pnl.regime_counts` |
| **Zero Hard Risk Breaches** | **`0` violations** (`DEBT_INVARIANT`, `DAILY_LOSS_HALT`, `UNSQUARED_MIS`, `MARGIN_NEGATIVE`). | `risk_events`, `virtual_portfolios` |
| **Shadow Non-Inferiority & Drawdown** | Net realized shadow PnL **`> 0`** after full Dec-2026 NSE costs; max shadow drawdown **`<= 2.5%`** (`<= 50%` of live halt limit); non-inferiority `t-stat` check against backtest distribution. | `daily_pnl`, `roundtrip_trades` |
| **Execution Fidelity (Slippage Drift)** | Ratio $\phi_{\text{slip}} = \text{Shadow Realized Slippage} / \text{Backtest Modeled Slippage}$ **`<= 1.35×`**. | `fills`, `simulated_orders` |

### 5.3 Canary Capital Ramp (`10% -> 25% -> 50% -> 100%`) & Automatic Demotion

Even after passing the Promotion Proof Gate, live allocation ramps in gated stages. Because Stage 1 on small retail capital cannot operate under a `15%` CPPI choke, **Stage 1 Canary is sized by concurrency and daily INR risk**: `1` max concurrent position, `₹25,000–₹50,000` max single-position notional (subject to `LIVE_CAPITAL_CAP_INR`), and a hard **`₹500/day` Stage-1 daily loss halt**:

```mermaid
stateDiagram-v2
    state "Stage 1 - 10% of Cap (1 pos, <=₹50k notional, ₹500/d loss cap)" as STAGE_1_CANARY
    state "Stage 2 - 25% of Cap" as STAGE_2_RAMP
    state "Stage 3 - 50% of Cap" as STAGE_3_SCALE
    state "Stage 4 - 100% of Cap" as STAGE_4_FULL
    state "DEMOTED - Mode 3 Shadow + CASH" as DEMOTED_SHADOW

    [*] --> STAGE_1_CANARY : 4-Lock + Promotion Proof Passed
    STAGE_1_CANARY --> STAGE_2_RAMP : >= 5 profitable sessions AND >= 20 live trades
    STAGE_2_RAMP --> STAGE_3_SCALE : >= 5 profitable sessions AND >= 20 live trades
    STAGE_3_SCALE --> STAGE_4_FULL : >= 5 profitable sessions AND >= 20 live trades

    STAGE_1_CANARY --> DEMOTED_SHADOW : DD >= 3% or Slip > 1.75x or Recon Fail or CUSUM
    STAGE_2_RAMP --> DEMOTED_SHADOW : DD >= 3% or Slip > 1.75x or Recon Fail or CUSUM
    STAGE_3_SCALE --> DEMOTED_SHADOW : DD >= 3% or Slip > 1.75x or Recon Fail or CUSUM
    STAGE_4_FULL --> DEMOTED_SHADOW : DD >= 3% or Slip > 1.75x or Recon Fail or CUSUM
```

- **Automatic Demotion Rules (Instant Revert to Mode 3 Shadow)**:
  1. Live drawdown reaches **`-3.0%`** from HWM (Layer 9 trigger), OR **Page-Hinkley / one-sided CUSUM** flags negative expectancy drift.
  2. Realized live slippage exceeds **`> 1.75×`** Mode 3 shadow/modeled estimate over any rolling window of `10` live trades.
  3. Any confirmed post-grace Broker Reconciliation Divergence occurs.
  4. Demoted genomes are locked out of Mode 4 and queued for post-mortem analysis (`canary_state`).

### 5.4 Dual-View Continuous Broker Reconciliation (Every `15s` + Postbacks)

To avoid false-positive `HARD_HALT` on Trade #1 (because Zerodha blocks only `~20%` `MIS` intraday margin rather than `100%` cash, settles statutory brokerage/STT/GST in EOD back-office clearing rather than deducting them intraday from `live_balance`, and places overnight `CNC` shares in `kite.holdings()` on Day 2), `KiteLiveBroker` separates **`BrokerMarginMirror`** from the `1×` `CapitalPreservationLedger` (`PortfolioLedger`):

```mermaid
sequenceDiagram
    participant Loop as Reconciler Loop (15s + WS Postback)
    participant Mirror as BrokerMarginMirror & Ledger
    participant Kite as Zerodha Kite REST (positions/holdings/orders/margins)
    participant Kill as KillSwitchController & Operator Alert

    Loop->>Mirror: Read expected net_qty, open_orders, expected_kite_margin_balance
    Loop->>Kite: GET /portfolio/positions, /portfolio/holdings, /orders, /user/margins
    Kite-->>Loop: Authoritative positions, holdings, orders, utilised.debits & available_cash
    Loop->>Loop: If in-flight order < 5s -> grace wait + self-heal via kite.trades()
    Loop->>Loop: Check settled qty_delta != 0 OR abs(expected_kite_balance - kite_balance) > ₹50
    alt Zero Unexplained Mismatch
        Loop-->>Mirror: Reconciliation OK (full statutory fee parity verified at EOD contract note)
    else Confirmed Post-Grace Divergence
        Loop->>Kill: Trigger HARD_HALT + Activate harness:killswitch:global
        Kill->>Kite: OCO cancel resting SL -> flatten MIS + alert operator immediately
        Kill-->>Mirror: Set risk_state = HARD_HALT (manual audit required)
    end
```

- **Strict Dual-View Tolerances & Grace Window**:
  - **Position + Holdings Quantity Tolerance**: **`0` shares** after a `3–5s` (`2`-poll) grace window for active in-flight/cancelling orders and automatic `kite.trades()` fill replay; **`kite.holdings()`** (including `t1_quantity`) is always merged whenever `CNC` is enabled.
  - **Intraday Broker Cash/Margin Drift Tolerance**: **`₹50.00`** evaluated against `BrokerMarginMirror` (using Zerodha's `~20%` `MIS` margin utilization + realized MTM, **excluding** unbilled EOD statutory charges), rather than comparing `1×` ledger post-fee cash against broker `live_balance` (which caused an immediate `~₹80,583` false mismatch on a `₹1L` `MIS` trade). Exact statutory fee reconciliation runs against the EOD Zerodha contract note at `15:45+ IST`.

---

## 6. Risk Audit Trail, APIs & Verification Matrix

- **PostgreSQL Audit Persistence**: Every rejection, quantity clip, `+0.5R` breakeven lock ratchet, `-1.0%` daily halt, `-3%`/`-5%` drawdown transition, and reconciliation fault emits a structured row in `risk_events` (`rule_code`, `severity`, `decision`, `detail`, `event_ts`) linked to `virtual_portfolios` and `promotion_proofs` ([09 — Database Schema & ADRs](./09-database-schema-and-adr.md)).
- **Risk & Live REST Endpoints**:
  - `GET /harness/risk/status` (current `SessionFSM` phase, global kill-switch state, active halts)
  - `GET /harness/risk/events?run_id=...&severity=...`
  - `POST /harness/risk/kill-switch` (`{"action": "ACTIVATE" | "RESET", "reason": "..."}`)
  - `GET /harness/live/status`, `POST /harness/live/arm`, `POST /harness/live/disarm`
- **Mandatory Risk Property & Unit Verification Suite (Phases 2–5)**:
  1. **Zero-Debt Fuzzing**: Under randomized crash/gap sequences across `1,000` simulated paths, assert `cash >= ₹500`, `equity >= 0`, and `0` negative-cash DB constraint errors.
  2. **Immutable Ceiling Test**: Pass a `StrategyGenome` attempting `min_edge_to_cost_ratio=0.5`, `max_trades_per_day=500`, or `sl_atr_mult=10.0`; assert `RiskGovernor` clamps strictly to `HardRiskLimits`.
  3. **`+0.5R` Breakeven Lock Test**: Verify stop moves to `quantize_tick_up(entry + per_share_RT_cost + tick_size)` only when both `+0.5R` and `2.0 * RT_cost` thresholds clear.
  4. **Stale-Feed Rejection Test**: Inject ticks older than `stale_threshold_seconds` (including `2024-01-02` timestamps >7 days old) and assert `SESSION_OR_STALE` rejection.
  5. **Rate-Throttle & Reject-CB Burst Tests**: Fire `20` rapid intents in `100 ms` -> cap at `<= 5 OPS` while permitting `FLATTEN_ALL`; inject `5` broker rejects in `60s` -> trigger `HARD_HALT`.
  6. **OCO Barrier, 4-Lock & Dual-View Reconciliation Tests**: Assert flatten waits for `SL_LMT` `CANCELLED` ack; assert `KiteLiveBroker` refuses instantiation if any of the 4 locks is missing/expired; assert `BrokerMarginMirror` passes normal `MIS` trade #1 without false halt while triggering `HARD_HALT` on a post-grace `1`-share mismatch or `> ₹50` unexplained margin divergence.
