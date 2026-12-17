# 05 — Zero-Debt Risk Engine & Strict Capital Preservation

> **Scope & Status**: Specification for the non-bypassable 10-layer deterministic `RiskGovernor` (`` `app/risk/governor.py` ``), immutable `HardRiskLimits` (`` `app/risk/limits.py` ``), global kill-switch (`` `app/risk/kill_switch.py` ``), and Mode 4 Live Promotion & Reconciliation Guard (`` `app/harness/promotion.py` ``, `` `app/sim/broker_kite.py` ``). Links to `../app/*`, `../storage/*`, and `../tests/*` point to verified Day-1 baseline files.
>
> **Companion Documents**: [01 — Market Microstructure, Kite & SEBI](./01-market-microstructure-kite-sebi.md) · [02 — PRISM-QD Training & Validation](./02-training-algorithm-prism-qd.md) · [03 — Multi-Model Architecture](./03-multi-model-architecture.md) · [04 — Trading Harness & Simulator](./04-trading-harness-simulator.md) · [07 — Operations Runbook](./07-operations-runbook.md)

---

## 1. Risk Posture (D2) & Mathematical Honesty: Zero Debt vs. Zero Loss

Under **Decision D2 (Strict Capital Preservation)**, the architecture draws an explicit mathematical boundary between what can be **100% guaranteed by construction** (`Zero Debt`) and what is **mathematically impossible on directional markets** (`Zero Loss on every trade`).

### 1.1 Zero Debt (`Cash >= 0`, `Equity >= 0`, Zero Margin Calls): 100% Enforceable

In Indian retail equities and derivatives, account debt or broker debit balances arise from only three mechanisms:
1. **Leverage / Margin Borrowing**: Margin Trading Facility (MTF), leveraged `>1×` intraday positions, or futures mark-to-market (MTM) margin shortfalls.
2. **Unbounded Short Liabilities**: Writing uncovered options or **shorting intraday equity (`MIS` SELL first)**—if an intraday short locks at Upper Circuit and fails delivery at `15:30 IST`, NSE's T+1 auction settlement can penalize up to **~20% above closing price**, pushing a cash account negative overnight.
3. **Unreserved Charges & Penalties**: Brokerage, STT, exchange fees, CDSL DP charges (`₹15.34`), or Zerodha RMS auto-square-off penalties (`₹59`) exceeding residual free cash, triggering Zerodha's `₹20`/order debit-balance penalty and `18% p.a.` interest.

This system eliminates all three debt pathways permanently through **four enforceable invariants**:

| Enforcement Layer | Concrete Mathematical / Code Invariant |
|---|---|
| **1. Long-Only 1× Cash Equity** | Trade **only** `CNC` (100% cash-paid) or **1.0× unleveraged long-only `MIS`** (with mandatory `15:15 IST` self-flatten). **Zero** intraday short equity, zero futures, zero short options, zero MTF, zero collateral pledging. |
| **2. Atomic Pre-Trade Cash + Fee + Buffer Lock** | Before any `BUY` order leaves `PortfolioLedger`, atomically lock `reserved_cash = qty * limit_price_collar + max_RT_cost_and_DP + ₹500_buffer`. Because a 1× fully paid share has price bounded below by `₹0`, maximum loss $\le \text{paid principal}$, guaranteeing `cash >= ₹500` and `equity >= 0` by construction. |
| **3. PostgreSQL DB-Level Constraints** | `virtual_portfolios` in [`storage/postgres/schema.sql`](../storage/postgres/schema.sql) enforces `CHECK (cash >= 0)`, `CHECK (reserved_cash >= 0)`, and `CHECK (equity >= 0)`—any bug attempting negative balance fails at commit time. |
| **4. Collared `LIMIT` Orders Only** | Zero naked `MARKET` or `SL-M` orders (banned via Kite API effective 1 April 2026 under `NSE/MSD/67753`; requires `pykiteconnect >= 5.2.2` `market_protection`). Prevents fat-finger or spike fills above reserved cash. |

### 1.2 Why "Zero Loss on Every Trade" Is Mathematically Impossible

- **No-Arbitrage Law**: For any directional asset position with positive expected excess return $\mathbb{E}[r] > r_f$, variance must satisfy $\sigma > 0$ and downside probability $P(r < 0) > 0$; otherwise an unbounded riskless arbitrage machine would exist and vanish instantly.
- **Immediate Negative Mark-to-Market**: Every NSE trade enters at an immediate mark-to-market deficit equal to `-(spread + entry_fees + exit_fees)`: **`-12 to -18 bps`** all-in on a `₹1,00,000` `MIS` trade (`8.27 bps` explicit charges + `4–10 bps` spread/slippage), **`-15 to -21 bps`** on a `₹25,000` `MIS` trade (`10.63 bps` explicit), and **`-28 to -34 bps`** on a `₹1,00,000` overnight `CNC` trade (`23.78 bps` explicit including `₹15.34` DP).
- **Gap & Lower-Circuit (`LC`) Slippage**: A protective stop-loss is a trigger, not a fill guarantee. Overnight gaps (in the optional `CNC` sleeve) or sudden intraday Lower Circuit freezes where `bids == []` can leave sell orders unfilled below the stop level (explicitly modeled by [`SimulatedBroker`](./04-trading-harness-simulator.md#57-market-wide-circuit-breakers-mwcb-price-bands--feed-freeze)).

### 1.3 Closest Mathematically Rigorous Capital Preservation Architectures

To reconcile active trading with strict principal protection, the design offers two complementary mechanisms—one inside the bot (`Option A`) and one at total-wealth allocation level (`Option B`):

#### Option A — Inside the Bot: `95%` Ratcheting CPPI Floor (`HWM` Lock `0.97`)
Using Constant Proportion Portfolio Insurance (CPPI) over total bot equity $E_t$ with initial capital $C_0$ and High-Water Mark $\text{HWM}_t = \max_{s \le t} E_s$:

- **Initial Floor**: $F_0 = 0.95 \cdot C_0$ (`95%` principal floor, providing `5%` initial risk cushion $K_0 = 0.05 \cdot C_0$, aligned directly with Layer 9's `-5.0%` hard drawdown halt).
- **Ratcheting HWM Lock (`0.97`)**: Once cumulative profits push $\text{HWM}_t$ above the ratchet activation point ($\text{HWM}_t \ge C_0 / 0.97 \approx 1.0309 \cdot C_0$, or equivalently protecting `97%` of gains once in profit above `+2%–3%`), the floor ratchets monotonically upward and never moves down:
  $$F_t = \max\!\Big(F_{t-1},\; 0.95 \cdot C_0,\; \mathbb{I}(\text{HWM}_t > 1.02 \cdot C_0) \cdot 0.97 \cdot \text{HWM}_t\Big)$$
- **Dynamic Cushion & Exposure Cap**:
  $$K_t = \max(0,\; E_t - F_t), \qquad X_t = \min\!\big(E_t,\; m \cdot K_t\big) \quad (m \in [1.5, 3.0])$$
  Because $X_t \le E_t$, leverage never exceeds `1.0×`. As equity approaches the floor, $K_t \to 0$ and allowed active deployment $X_t$ smoothly contracts to `0` (`100% CASH`).

> [!IMPORTANT]
> **Avoiding the Day-1 "Cash-Lock Trap"**: Setting an aggressive `99.5%` CPPI floor on Day 1 gives only `50 bps` of cushion—three normal `15 bps` stop-outs permanently hit $K_t = 0$ and lock the bot in cash forever. Starting with a `95%` floor inside the trading sleeve gives realistic breathing room while bounding worst-case principal drawdown at `-5%` (barring extreme LC gap risk).

#### Option B — True Horizon Principal Guarantee: Two-Bucket Yield-Funded Sleeve
For absolute, zero-principal-loss horizon protection over a 12-month period:
- **Bucket 1 (`95%` of total wealth)**: Held **outside the trading bot** in sovereign Indian Treasury Bills (T-Bills) or an RBI/G-Sec Liquid ETF yielding `~6.0%–6.8%` p.a.
- **Bucket 2 (`5%` of total wealth)**: Allocated as the bot's entire active trading capital $C_0$, governed inside the bot by the 10-layer `RiskGovernor` (e.g., an internal `90%–95%` CPPI floor inside Bucket 2).
- **Worked `₹20,00,000` Example**: `₹19,00,000` sits in T-Bills/Liquid ETF (earning `~₹1,14,000–₹1,29,200/year`) while `₹1,00,000` runs the active bot. Even in a hypothetical total loss of Bucket 2, year-end net worth stays $\ge$ `₹20,00,000`. This **Yield-Funded Sleeve** is the only mathematically rigorous way to enforce zero principal loss across an investment horizon while pursuing active intraday alpha.

---

## 2. Non-Bypassable 10-Layer Deterministic `RiskGovernor`

**Hard Architectural Rule**: `RiskGovernor` (`` `app/risk/governor.py` ``) is pure, synchronous, deterministic `Decimal` code placed **strictly below** Tier-1 Frontier Reasoning LLMs, Tier-2 Decision/Fast-LLM overlays, and evolved `StrategyGenome`s, and **strictly above** `PortfolioLedger` and `ExecutionBroker`.

Immutable `HardRiskLimits` (`` `app/risk/limits.py` ``) are loaded exclusively from verified server environment/configuration—**never** from genome JSON or LLM responses. Any `StrategyGenome.risk_overrides` field can only *tighten* a ceiling:

$$\text{effective\_limit} = \min(\text{genome\_override},\; \text{HARD\_LIMITS.value})$$

### 2.1 Sequential Gate Pipeline

```mermaid
flowchart TD
    INT["OrderIntent from Policy (Zero LLM on Tick)"] --> L1["L1: Zero-Debt Gate (BUY open, 1x MIS/CNC, Collar LIMIT, Cash+Fee+₹500 Lock)"]
    L1 -->|"Fail"| REJ["REJECTED -> log risk_events"]
    L1 -->|"Pass"| L2["L2: Session & Feed Health (CONTINUOUS_ACTIVE, FRESH, >1% from UC/LC, no MWCB)"]
    L2 -->|"Fail / Stale"| REJ
    L2 -->|"Pass"| L3["L3: Default-to-CASH Abstain (conf >= 0.65, vol_z <= 3.0, spread <= 2.5x med, no T2 veto)"]
    L3 -->|"Abstain"| REJ
    L3 -->|"Pass"| L4["L4: Fee-Aware Min Edge Gate (E[edge_bps] >= 3.0x RT_cost_bps)"]
    L4 -->|"Fail"| REJ
    L4 -->|"Pass"| L5["L5: 95% Ratcheting CPPI Floor (K_t > 0, gross_exp <= min(E_t, m*K_t))"]
    L5 -->|"K_t <= 0"| HALT["HALT_TO_CASH -> Cancel Open Orders"]
    L5 -->|"Pass / Clip"| L6["L6: 0.25x Kelly + Vol + Risk + Concentration Sizer (qty >= 1)"]
    L6 -->|"qty < 1"| REJ
    L6 -->|"Pass / Clip"| L7["L7: Mandatory SL + (+0.5R Breakeven Lock) + ATR Trail + Time-Stop"]
    L7 --> L8["L8: -1.0% Daily Loss Kill-Switch"]
    L8 -->|"Breached"| FLATTEN["FLATTEN_ALL + DAILY_HALT"]
    L8 -->|"Pass"| L9["L9: -3.0% Half-Size Degrade / -5.0% Hard Drawdown Halt"]
    L9 -->|"<= -5.0%"| HARD["HARD_HALT (Manual Reset Required)"]
    L9 -->|"Pass"| L10["L10: 3-Loss 45m Cooldown + <= 5 OPS Throttle + <= 15-25 Trades/Day"]
    L10 -->|"Blocked"| REJ
    L10 -->|"APPROVED / CLIPPED"| LOCK["PortfolioLedger.reserve_for_order() -> ExecutionBroker"]
```

*(Note: Exit/flatten orders bypass entry-blocking gates L3/L4/L5/L6/L10-trade-cap when reducing or closing an existing long position, and `15:15 IST` `MIS_FORCE_SQUAREOFF` / Kill-Switch flatten commands always hold top priority inside Layer 10's reserved OPS headroom.)*

### 2.2 Master Summary of the 10 Deterministic Layers

| Layer | `rule_code` | Canonical Default / Formula | Hard Cap Behavior | Action on Trigger |
|---|---|---|---|---|
| **1. Zero-Debt Gate** | `DEBT_INVARIANT` | `side=="BUY"` to open; `product in {MIS, CNC}`; `lev <= 1.0`; `free_cash >= qty*collar + max_RT_cost + ₹500`; collared `LIMIT`/`SL_LMT`/`MARKET_COLLAR` only. | Immutable (`1.0×` max) | `REJECTED` |
| **2. Session & Feed Gate** | `SESSION_OR_STALE` | `CONTINUOUS_ACTIVE` for entries (exits ok in `NO_NEW_MIS`/`MIS_FORCE_SQUAREOFF`); `market_data_status == "FRESH"` (no 7-day hack); `>1%` inside UC/LC; no MWCB halt. | Immutable | `REJECTED` / `FREEZE` |
| **3. Default-to-CASH Abstain** | `LOW_CONFIDENCE` | Reject entry if `regime_conf < 0.65`, `vol_z > 3.0`, `spread_bps > 2.5 * median_spread_bps`, or Tier-2 veto / expired `180s` Redis TTL (`FAIL_SAFE_HOLD`). | Genome can raise `conf`, never `< 0.65` | `REJECTED` (sit in CASH) |
| **4. Fee-Aware Min Edge Gate** | `INSUFFICIENT_EDGE` | $\hat{E}[\Delta p_{\text{bps}}] \ge k_{\text{edge}} \cdot (\text{RT\_Fees}_{\text{bps}} + \text{Spread}_{\text{bps}} + \widehat{\text{Slip}}_{\text{bps}})$, canonical **`k_edge = 3.0`** (floor `2.5`). | Hard floor `2.5×`, canonical `3.0×` | `REJECTED` |
| **5. `95%` Ratcheting CPPI Floor** | `CPPI_FLOOR_CAP` | $F_0 = 0.95 C_0$; ratchet `0.97 * HWM_t` once in profit; $K_t = \max(0, E_t - F_t)$; max exposure $\le \min(E_t, m \cdot K_t)$. | Floor `>= 0.95 C_0`, `m <= 3.0` | `CLIPPED` or `HALT` |
| **6. `0.25×` Kelly + Vol + Risk Sizer** | `POSITION_SIZER` | `qty = floor(min(0.25*Kelly*E, vol_target_notional, min(max_trade_risk_inr, 0.20*K_t)/(entry - stop + slip), max_sym_pct*E) / entry)` + sector cap. | `Kelly <= 0.25×`, `risk <= 0.20 K_t` | `CLIPPED` or `REJECTED` |
| **7. Mandatory SL + `+0.5R` BE Lock** | `STOP_AND_LOCK` | Entry must include `SL <= 1.0%` (`0.4%–1.0%` MIS). At `+0.5R` (and `>= 2× RT_cost`), ratchet SL to **`entry + RT_cost + 1 tick`**; above `+1.0R` ATR trail / `65%` gain lock; time-stop `T_max`; `15:15 IST` MIS flatten. | `SL <= 1.0%`, BE lock `<= 1.0R` | Automated Exit / Modify |
| **8. `-1.0%` Daily Loss Kill-Switch** | `DAILY_LOSS_HALT` | `(realized_pnl_today + unrealized_pnl) <= -0.01 * day_start_equity` -> cancel all open orders, flatten MIS, lock session. | Hard ceiling `-1.0%` | `FLATTEN_ALL` + `HALT` |
| **9. `-3%` / `-5%` Drawdown Ladder** | `DRAWDOWN_HALT` | `-3.0%` from HWM -> `0.5×` size multiplier; `-5.0%` from HWM -> `HARD_HALT` (manual audit & reset required). | Hard ceiling `-5.0%` | `DEGRADE` / `HARD_HALT` |
| **10. Streak Cooldown & Rate Caps** | `STREAK_OR_RATE` | `3` consecutive losses -> `45m` cooldown + `0.5×` size; client throttle **`<= 5 OPS`** (below SEBI `10 OPS`), **`<= 15–25` daily trades** (default `20`), `<= 25` mods/order. | Hard max `5 OPS`, `25` trades/day | `REJECTED` / `COOLDOWN` |

---

## 3. Detailed Specification of Layers 1–10

### Layer 1: Zero-Debt Gate (`DEBT_INVARIANT`)
Validates structural compliance before any capital calculation:
1. Only `BUY` intents may open a position (`SELL` qty must satisfy `0 < sell_qty <= held_long_qty - open_sell_qty`, forbidding accidental net-short flips).
2. `product` must be `MIS` or `CNC` (no `NRML`, options, or futures).
3. `order_type` must be collared (`LIMIT`, `SL_LMT`, or `MARKET_COLLAR` with explicit `market_protection`).
4. Total portfolio gross market value + pending entry reservation cannot exceed `1.0 × equity` (`leverage <= 1.0`).
5. `PortfolioLedger` verifies free cash covers:
   $$\text{cash\_needed} = \text{qty} \times P_{\text{collar}} + \widehat{\text{Cost}}_{\text{RT}}(\text{qty}, P_{\text{collar}}, \text{product}) + \text{₹500.00}$$

### Layer 2: Session, Feed Freshness & Circuit Gate (`SESSION_OR_STALE`)
- **Session Phase Enforcement**: New entries allowed **only** in `CONTINUOUS_ACTIVE` (`09:15–15:05 IST` for `MIS`, or optional `09:20–15:05` open-volatility guard; `CNC` allowed until `15:25 IST`). At `15:05 IST` (`NO_NEW_MIS`), all new `MIS` entries reject immediately; at `15:15 IST` (`MIS_FORCE_SQUAREOFF`), `RiskGovernor` emits forced exit commands across all open `MIS` inventory—10 minutes ahead of Zerodha's `15:25 IST` `₹59` RMS auto-square-off.
- **Strict Freshness**: Requires `market.market_data_status == "FRESH"` (`tick_age <= stale_threshold_seconds`). **Crucial Day-1 Fix**: The dangerous `if dt < now - timedelta(days=7): return "FRESH"` bypass in [`app/state_manager.py`](../app/state_manager.py#L54-L55) is strictly disabled (`strict_freshness=True`) in all harness/live environments.
- **Circuit Proximity Guard**: Rejects new `BUY` entries if `ltp` is within `1.0%` of `upper_circuit_limit` (no upside before UC lock) or within `1.0%` of `lower_circuit_limit` (high risk of trapped unfillable SL sell at LC), or if an index MWCB halt is active.

### Layer 3: Default-to-CASH Abstain (`LOW_CONFIDENCE`)
Designed around the principle that **sitting in `CASH` is an active, zero-fee position**:
- Rejects entries if:
  - `regime.confidence < 0.65` (or genome's tightened `min_confidence`)
  - `vol_zscore > 3.0` (extreme volatility spike / news shock)
  - `spread_bps > 2.5 * median_spread_bps` (liquidity withdrawal / book thinning)
  - Tier-2 fast decision overlay (`harness:regime:latest`) has `veto_active == True` or its `180s` Redis TTL has expired (fail-safe to conservative CASH).

### Layer 4: `>= 3.0×` Fee-Aware Minimum Expected Edge Gate (`INSUFFICIENT_EDGE`)
Structurally prevents fee churn and "hundreds of trades/minute" mathematical ruin by requiring expected gross move to clear at least **`3.0×`** total estimated round-trip friction (configurable genome tighten `[3.0, 6.0]`; `HardRiskLimits` absolute floor `2.5×`):

$$\hat{E}[\Delta p_{\text{bps}}] \ge 3.0 \times \Big(\text{RT\_Fees}_{\text{bps}} + \text{Spread}_{\text{bps}} + \widehat{\text{Slip}}_{\text{bps}}\Big)$$

| Order Size & Product | Explicit 2026 Zerodha Fees (`bps`) | Est. Spread + Slippage (`bps`) | Total All-In RT Friction (`bps`) | Required `3.0×` Gross Edge Hurdle |
|---|---|---|---|---|
| **`MIS` `₹25,000`** | `10.63 bps` (`₹26.57`) | `4–10 bps` | `15–21 bps` | **`>= 45–63 bps`** (`+0.45%` to `+0.63%`) |
| **`MIS` `₹1,00,000`** | `8.27 bps` (`₹82.68`) | `4–10 bps` | `12–18 bps` | **`>= 36–54 bps`** (`+0.36%` to `+0.54%`) |
| **`CNC` `₹1,00,000`** *(overnight)* | `23.78 bps` (`₹237.82`) | `4–10 bps` | `28–34 bps` | **`>= 84–102 bps`** (`+0.84%` to `+1.02%`) |

*(Note: Expected edge $\hat{E}[\Delta p_{\text{bps}}]$ comes from the genome's calibrated target expectation or Loop-1 meta-labeler EV estimate `q_t * tp_bps - (1 - q_t) * sl_bps`; if `expected_edge_bps < hurdle`, `OrderIntent` is rejected with `INSUFFICIENT_EDGE`.)*

### Layer 5: `95%` Ratcheting CPPI Floor (`CPPI_FLOOR_CAP`)
Enforces the ratcheting principal floor $F_t$ and cushion $K_t = \max(0, E_t - F_t)$:
- If $K_t \le 0$: emit `HALT_TO_CASH`, cancel all open entry orders, and reject new entries.
- Otherwise, clip or reject any new `BUY` intent so post-trade gross open notional does not exceed $X_t = \min(E_t,\; m \cdot K_t)$ (with $m = 3.0$ default ceiling).

**Worked `₹1,00,000` Account Trace ($F_0 = ₹95,000$, $m = 3.0$)**:
1. **Start ($t=0$)**: $E_0 = ₹1,00,000$, $F_0 = ₹95,000$, $K_0 = ₹5,000 \implies$ Max Active Exposure $X_0 = \min(1,00,000,\; 3 \times 5,000) = ₹15,000$ (`85%` stays safely in cash cushion!).
2. **Gain to `+5%` ($E_1 = ₹1,05,000$)**: Profit ratchet activates (`0.97 × HWM` = `0.97 × 1,05,000 = ₹1,01,850` $> ₹95,000$). New Floor $F_1 = ₹1,01,850$ (above initial capital `₹1,00,000`!), Cushion $K_1 = ₹3,150 \implies X_1 = ₹9,450$.
3. **Drawback (`E_2 = ₹1,02,500`)**: Floor stays locked at $F_2 = ₹1,01,850$; Cushion shrinks to $K_2 = ₹650 \implies X_2 = ₹1,950$ (exposure throttles down automatically before initial principal is ever touched!).

### Layer 6: `0.25×` Fractional Kelly + Volatility + Risk & Concentration Sizer (`POSITION_SIZER`)
Computes `approved_qty` as the **minimum** of four independent sizing constraints, rounded down to whole NSE equity shares (`floor`):

$$\text{qty} = \left\lfloor \frac{\min\!\Big(\; 0.25 \cdot f_{\text{Kelly}} \cdot E_t,\;\; W_{\text{vol}},\;\; \dfrac{\min(R_{\text{trade\_cap}},\; 0.20 \cdot K_t) \cdot P_{\text{entry}}}{P_{\text{entry}} - P_{\text{stop}} + \text{slip}_{\text{share}}},\;\; w_{\text{sym\_max}} \cdot E_t \;\Big)}{P_{\text{entry}}} \right\rfloor$$

where:
- $0.25 \cdot f_{\text{Kelly}}$: Quarter-Kelly fraction derived from calibrated meta-labeler win probability $q_t$ and payoff ratio $b = \text{TP}/\text{SL}$ ($f_{\text{Kelly}} = \max(0, q_t - \frac{1 - q_t}{b})$), strictly capped at `0.25×`.
- $W_{\text{vol}} = \frac{\sigma_{\text{target}} \cdot E_t}{\sigma_{i, \text{ann}}}$: Volatility-parity notional cap.
- $\min(R_{\text{trade\_cap}}, 0.20 \cdot K_t)$: Single-trade risk budget (e.g., `<= 0.35%` of equity and `<= 20%` of remaining CPPI cushion $K_t$).
- $w_{\text{sym\_max}} \cdot E_t$: Single-stock concentration cap (default `20%` of equity) + **Sector Concentration Cap** (e.g., max `2` concurrent positions across correlated private/PSU banks `HDFCBANK`, `ICICIBANK`, `SBIN`, `AXISBANK` in [`app/config.py`](../app/config.py#L15-L28)).
- If `qty < 1` (e.g., `₹15,000` sleeve cap cannot afford 1 share of a `₹3,800` stock under tight risk stop, or fee distortion at small notional breaches Layer 4), reject with `POSITION_SIZER`.

### Layer 7: Mandatory Stop-Loss, `+0.5R` Breakeven Lock, ATR Trail & Time-Stop (`STOP_AND_LOCK`)
1. **Mandatory Initial Stop-Loss**: Every entry `OrderIntent` must carry `stop_loss_price` bounded by `max_trade_loss_bps` (`0.4%–1.0%` MIS; hard limit `<= 1.0%`). Initial per-share risk is $R_{\text{share}} = (P_{\text{entry}} - P_{\text{stop}}) + \widehat{\text{slip}}_{\text{share}}$.
2. **`+0.5R` Breakeven Lock (`entry + RT_cost + 1 tick`)**:
   - Once favorable excursion reaches **both** `unrealized_gross >= +0.5 * R_share * qty` **and** `unrealized_gross >= 2.0 * RT_cost_inr`, the deterministic Stop Manager immediately modifies the protective `SL_LMT` order upward to:
     $$P_{\text{BE}} = \text{quantize\_tick\_up}\!\left(P_{\text{entry}} + \frac{\widehat{\text{Cost}}_{\text{RT}}}{\text{qty}} + \text{tick\_size}\right)$$
   - On a `₹1,500` stock (`tick_size = ₹0.10`, `100` shares = `₹1,50,000`, `RT_cost ≈ ₹100` = `₹1.00/share`), the stop locks at **`entry + ₹1.00 + ₹0.10 = entry + ₹1.10`**—ensuring that barring an unfillable LC gap, a setup that hits `+0.5R` exits net green or flat after full Zerodha charges.
3. **ATR Trailing Stop / Peak Gain Lock**: Once unrealized profit exceeds `+1.0R`, the stop trails at $\max(P_{\text{stop}},\, P_{\text{peak}} - k_{\text{atr}} \cdot \text{ATR}_{14})$ or locks `65%` of peak net unrealized profit.
4. **Vertical Time-Stop & `15:15 IST` MIS Flatten**: Stagnant trades exceeding `max_hold_bars` (`T_max`, e.g., `12` bars on `5m` = `60 min`) exit at market collar, and all `MIS` inventory flattens unconditionally at `15:15 IST`.

### Layer 8: `-1.0%` Daily Loss Kill-Switch (`DAILY_LOSS_HALT`)
Continuously checks `(realized_pnl_today + unrealized_pnl) <= -0.01 * day_start_equity`. On breach:
- Immediately cancels all working `BUY` orders, submits collared marketable-limit exits for all `MIS` positions (and blocks new `CNC` entries), sets portfolio `risk_state = "DAILY_HALT"` in Postgres & Redis until the next NSE session, and logs a `CRITICAL_HALT` row in `risk_events`.

### Layer 9: `-3.0%` Half-Size Degrade / `-5.0%` Hard Drawdown Halt (`DRAWDOWN_HALT`)
Evaluated continuously against Peak Equity ($\text{HWM}_t$):
- **At `-3.0%` Drawdown** ($E_t \le 0.97 \cdot \text{HWM}_t$): Automatically scales sizing multiplier to **`0.5×`**, cuts `max_trades_per_day` in half, and triggers a high-priority warning in `risk_events` (also triggers automatic Mode 4 Canary demotion per Section 5.3).
- **At `-5.0%` Drawdown** ($E_t \le 0.95 \cdot \text{HWM}_t$): Triggers **`HARD_HALT`**, flattens intraday exposure, revokes `harness:live:unlock` if in Mode 4, and blocks all future trading until a human operator completes root-cause triage and re-validates the active genome.

### Layer 10: Loss-Streak Cooldown, Trade-Count Cap & `<= 5 OPS` Rate Limiter (`STREAK_OR_RATE`)
- **Consecutive Loss Cooldown**: `3` consecutive closed losing trades immediately put the portfolio into `COOLDOWN` for **`45 minutes`** (`cooldown_until = now + 45m`) and apply a **`0.5×`** size scalar upon resumption.
- **Daily Trade Budget**: Hard cap of **`<= 15–25` daily round-trips** (default `20`, hard ceiling `25`, canonical target `5–15`), aligned with post-Budget Apr 2026 MIS fee amortization.
- **Client-Side Order Rate Throttle (`<= 5 OPS`)**:
  - Enforces a strict token-bucket ceiling of **`<= 5 orders/sec`** across all live submissions (strictly half of SEBI's `10 OPS` exchange-registration ceiling and Zerodha's `10 OPS` HTTP `429` threshold, `400 orders/min`, and `5,000 orders/day` limits—preserving `5 OPS` of emergency headroom exclusively for `MIS_FORCE_SQUAREOFF` and Kill-Switch flatten bursts).
  - Enforces **`<= 20` modifications per order** (below Kite's hard `25 mods/order` cap, automatically cancelling and replacing if trailing stop updates approach the limit).

---

## 4. Global Kill-Switch & Emergency Override

Independent of per-bot `RiskGovernor` instances, `KillSwitchController` (`` `app/risk/kill_switch.py` ``) maintains an atomic Redis sentinel:
- **Redis Key**: `harness:killswitch:global` (`"0"` normal | `"1"` active + metadata hash `{reason, triggered_by, ts}`).
- **Pre-Dispatch Sync Check**: `KiteLiveBroker.submit()` and `modify()` verify `killswitch == "0"` synchronously immediately prior to HTTP dispatch.
- **Activation Channels**:
  1. Operator REST API: `POST /harness/risk/kill-switch` with `{"action": "ACTIVATE", "reason": "..."}` or `POST /harness/live/disarm`.
  2. Automatic safety triggers: `-1.0%` daily loss, `-5.0%` HWM drawdown, `15:20 IST` unsquared MIS alarm, daily `06:00 IST` Kite `TokenException`, Redis/Postgres connectivity loss in Mode 4, or Broker Reconciliation Divergence (`qty != 0` or `cash > ₹10`).
  3. Manual fallback: Direct Zerodha Kite Web / Mobile login square-off if host network or VPS fails ([07 — Operations Runbook](./07-operations-runbook.md)).

---

## 5. Mode 4 Live Execution Gate, Promotion Proof, Canary Ramp & Reconciliation

`KiteLiveBroker` (`` `app/sim/broker_kite.py` ``) is **hard-disabled by default** and follows a four-stage progression before touching real NSE capital.

### 5.1 4-Lock Live Execution Unlock

`KiteLiveBroker.__init__()` raises `LiveExecutionLockedError` unless **all four independent locks** evaluate `True` simultaneously:

1. **Environment Lock**: `LIVE_TRADING_ENABLED=true` (explicitly `false` by default in `.env.example` and server config).
2. **Capital Cap Lock**: Non-empty positive `LIVE_CAPITAL_CAP_INR` (`Decimal > 0`) configured in server environment, capping maximum deployed real INR regardless of Kite account cash balance.
3. **Time-Bounded Redis Lease (`LIVE_UNLOCK_TOKEN`)**: Operator-signed token stored at `harness:live:unlock` with strict Redis TTL (`EX 28800`, max 8-hour single trading-day lease, auto-expiring after close).
4. **Explicit Mode & Valid Proof**: CLI/API launch flag explicitly passes `mode == "live"` AND references a valid, non-expired `promotion_proofs.proof_id` (`passed == True` and `expires_at > now`).

### 5.2 Automated Promotion Proof Gate (`promotion_proofs`)

To generate a passing `promotion_proofs` row via `POST /harness/genomes/{genome_id}/evaluate-promotion`, the candidate `StrategyGenome` must prove **every** criterion deterministically from Postgres telemetry:

| Criterion Category | Required Passing Threshold | Verification Source |
|---|---|---|
| **Offline Statistical Validation** | `CPCV` (`N=10, k=2`, `9` OOS paths) median net Sharpe **`>= 1.2`** (under `1.5×–2.0×` fee/slippage stress); per-period **`DSR >= 0.95`**; **`PBO < 0.20`**; Hansen SPA **`p < 0.05`**; `WFE >= 0.50` + untouched Holdout Vault pass. | `runs` (`BACKTEST`), `daily_pnl`, `generation_lineage` |
| **Live-Tick Shadow Duration** | **`>= 15` live shadow NSE sessions** for `MIS` (**`>= 20` sessions** for `CNC` swing; `15–20` minimum). *(Synthetic runs excluded.)* | `runs` (`PAPER_LIVE`), `daily_pnl` |
| **Minimum Sample & Regime Diversity** | **`>= 50` completed round-trip shadow trades** spanning **`>= 2` distinct volatility regimes**. | `trades`, `llm_decisions` / `RegimeSnapshot` |
| **Zero Hard Risk Breaches** | **`0` violations** (`ZERO_DEBT_BREACH`, `UNSQUARED_MIS`, `MARGIN_NEGATIVE`). | `risk_events`, `virtual_portfolios` |
| **Shadow Profitability & Drawdown** | Net realized shadow PnL **`> 0`** after full Dec-2026 NSE costs; max shadow drawdown **`<= 50%`** of live halt limit (`<= 2.5%`). | `daily_pnl` |
| **Execution Fidelity (Slippage Drift)** | Ratio $\phi_{\text{slip}} = \text{Shadow Realized Slippage} / \text{Backtest Modeled Slippage}$ **`<= 1.35×`** (strict entry gate; `<= 1.50×` upper drift ceiling). | `trades`, `simulated_orders` |

### 5.3 Canary Capital Ramp (`10% -> 25% -> 50% -> 100%`) & Automatic Demotion

Even after passing the Promotion Proof Gate, live allocation ramps automatically in gated stages rather than deploying 100% of `LIVE_CAPITAL_CAP_INR` on Day 1:

```mermaid
stateDiagram-v2
    state "Stage 1 - 10% of Cap (Max ₹25,000)" as STAGE_1_CANARY
    state "Stage 2 - 25% of Cap" as STAGE_2_RAMP
    state "Stage 3 - 50% of Cap" as STAGE_3_SCALE
    state "Stage 4 - 100% of Cap" as STAGE_4_FULL
    state "DEMOTED - Mode 3 Shadow Paper + CASH" as DEMOTED_SHADOW

    [*] --> STAGE_1_CANARY : 4-Lock + Promotion Proof Passed
    STAGE_1_CANARY --> STAGE_2_RAMP : >= 5 profitable sessions & >= 20 live trades
    STAGE_2_RAMP --> STAGE_3_SCALE : >= 5 profitable sessions & >= 20 live trades
    STAGE_3_SCALE --> STAGE_4_FULL : >= 5 profitable sessions & >= 20 live trades

    STAGE_1_CANARY --> DEMOTED_SHADOW : DD >= 3% or Slip > 2x or Recon Fail or CUSUM
    STAGE_2_RAMP --> DEMOTED_SHADOW : DD >= 3% or Slip > 2x or Recon Fail or CUSUM
    STAGE_3_SCALE --> DEMOTED_SHADOW : DD >= 3% or Slip > 2x or Recon Fail or CUSUM
    STAGE_4_FULL --> DEMOTED_SHADOW : DD >= 3% or Slip > 2x or Recon Fail or CUSUM
```

- **Automatic Demotion Rules (Instant Revert to Mode 3 Shadow Paper)**:
  1. Live drawdown reaches **`-3.0%`** from HWM (Layer 9 trigger), OR **Page-Hinkley / one-sided CUSUM** flags negative expectancy drift.
  2. Realized live slippage exceeds **`2.0×`** Mode 3 shadow paper estimate over any rolling window of `10` live trades.
  3. Any Broker Reconciliation Divergence occurs.
  4. Demoted genomes are locked out of Mode 4 and automatically queued for nightly Tier-1 Post-Mortem analysis in [02 — PRISM-QD](./02-training-algorithm-prism-qd.md).

### 5.4 Continuous Broker Reconciliation Divergence Halt (Every `15s` + Postbacks)

To ensure silent fill drops, duplicate retries, manual mobile-app interference, or partial RMS actions never corrupt `PortfolioLedger`, `KiteLiveBroker` runs an independent reconciliation loop every **`15 seconds`** AND immediately on every Kite WebSocket `on_order_update` postback:

```mermaid
sequenceDiagram
    participant Loop as "Reconciler Loop (15s + WS Postback)"
    participant Ledger as "PortfolioLedger (Local DB/RAM)"
    participant Kite as "Zerodha Kite REST (positions/orders/margins)"
    participant Kill as "KillSwitchController & Operator Alert"

    Loop->>Ledger: Read expected positions, open_orders, cash
    Loop->>Kite: GET /portfolio/positions, /orders, /user/margins
    Kite-->>Loop: Authoritative broker positions, orders, available_cash
    Loop->>Loop: Check abs(qty_ledger - qty_broker) != 0 OR abs(cash_ledger - cash_broker) > ₹10
    alt Zero Mismatch (qty == 0 delta AND cash delta <= ₹10)
        Loop-->>Ledger: Reconciliation OK (log heartbeat)
    else Divergence Detected (qty != 0 OR cash > ₹10)
        Loop->>Kill: Trigger HALT + Activate harness:killswitch:global
        Kill->>Kite: Cancel working entry orders + alert operator immediately
        Kill-->>Ledger: Set risk_state = HARD_HALT (manual audit required)
    end
```

- **Strict Tolerance**:
  - **Position Quantity Tolerance**: **`0` shares** (`qty_ledger != qty_broker` for any symbol triggers instant `HALT`).
  - **Unexplained Cash Tolerance**: **`₹10.00`** (`abs(cash_ledger - cash_broker) > ₹10` unexplained after accounting for unsettled T+1 CNC proceeds or pending intraday tax variance triggers instant `HALT`).

---

## 6. Risk Audit Trail, APIs & Verification Matrix

- **PostgreSQL Audit Persistence**: Every rejection, quantity clip, `+0.5R` breakeven lock ratchet, `-1.0%` daily halt, `-3%`/`-5%` drawdown transition, and reconciliation fault emits a structured row in `risk_events` (`rule_code`, `severity`, `decision`, `detail`, `event_ts`) linked to `virtual_portfolios` and `promotion_proofs` ([`storage/postgres/schema.sql`](../storage/postgres/schema.sql)).
- **Risk & Live REST Endpoints**:
  - `GET /harness/risk/status` (current `SessionFSM` phase, global kill-switch state, active halts)
  - `GET /harness/risk/events?run_id=...&severity=...`
  - `POST /harness/risk/kill-switch` (`{"action": "ACTIVATE" | "RESET", "reason": "..."}`)
  - `GET /harness/live/status`, `POST /harness/live/arm`, `POST /harness/live/disarm`
- **Mandatory Risk Property & Unit Verification Suite (Phases 1–5)**:
  1. **Zero-Debt Fuzzing**: Under randomized crash/gap sequences across `1,000` simulated paths, assert `cash >= ₹500`, `equity >= 0`, and `0` negative-cash DB constraint errors.
  2. **Immutable Ceiling Test**: Pass a `StrategyGenome` attempting `min_edge_to_cost_ratio=0.5`, `max_trades_per_day=500`, or `sl_atr_mult=10.0`; assert `RiskGovernor` clamps strictly to `HardRiskLimits`.
  3. **`+0.5R` Breakeven Lock Test**: Verify stop moves to `quantize_tick_up(entry + per_share_RT_cost + tick_size)` only when both `+0.5R` and `2.0 * RT_cost` thresholds clear.
  4. **Stale-Feed Rejection Test**: Inject ticks older than `stale_threshold_seconds` (including `2024-01-02` timestamps >7 days old under `strict_freshness=True`) and assert `SESSION_OR_STALE` rejection.
  5. **Rate-Throttle Burst Test**: Fire `20` rapid intents in `100 ms`; assert client token bucket caps dispatch at `<= 5 OPS` while still permitting emergency `FLATTEN_ALL` exits.
  6. **4-Lock & Divergence Halt Tests**: Assert `KiteLiveBroker` refuses instantiation if any of the 4 locks is missing/expired, and assert immediate `HARD_HALT` on a `1`-share position mismatch or `₹11.00` cash divergence during reconciliation.
