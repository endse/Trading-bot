---
name: nse-sim-risk-guardrails
description: >-
  Enforces NSE microstructure, exact Decimal cost/tick math, 12-phase SessionFSM,
  10-layer RiskGovernor, zero-debt ledger invariants, OCO flatten rules, and 4-lock
  KiteLiveBroker safety checks. Use when modifying or reviewing app/sim/, app/risk/,
  app/harness/ledger.py, or app/execution/broker_kite.py.
---

# NSE Simulator, Risk Governor & Live-Gate Guardrails

Always follow this invariant checklist before and after touching `app/sim/`, `app/risk/`, `app/harness/ledger.py`, or `app/execution/broker_kite.py`.

## 1. Exact Monetary & Tick Precision (`app/sim/tick_size.py`, `app/sim/costs.py`)
- Convert all prices, fees, STT, stamp duty, GST, and balances via `to_decimal()`. Never use binary `float` for money arithmetic.
- Preserve Apr-2025/2026 price-tiered tick quantization (`< ₹250`: `0.01` ... `> ₹20k`: `5.00`).
- Maintain `ZerodhaNSECostModel` parity for **both** `"exact"` and `"contract_note"` rounding modes and `reconcile_same_day_cnc` (`MIS` `₹25k`: `₹26.57`/`₹26.32`; `MIS` `₹1L`: `₹82.68`; `CNC` `₹25k`: `₹70.96`/`₹70.97`).

## 2. 12-Phase NSE Session FSM (`app/sim/session_fsm.py`)
- Keep all 12 `SessionPhase` states intact (`HOLIDAY_WEEKEND`, `CLOSED_PRE`, `PRE_OPEN_ALL`, `PRE_OPEN_LIMIT`, `PRE_OPEN_MATCH_BUF`, `CONTINUOUS_ACTIVE`, `NO_NEW_MIS`, `MIS_FORCE_SQUAREOFF`, `CONTINUOUS_CNC_ONLY`, `CLOSING_AUCTION_CAS`, `HALTED_FROZEN`, `CLOSED_POST`).
- Preserve Aug 3–Dec 4, 2026 F&O CAS pilot replay (`14:55` no-new-MIS, `15:05` flatten, `15:15–15:35` CAS) vs late-2026/Dec 7 schedule (`15:05` no-new-MIS, `15:15` flatten, `15:30–15:45` CAS).
- Preserve `mwcb_halt_duration_minutes()` index circuit breaker thresholds (`10%`, `15%`, `20%`).
- Always interpret naive exchange timestamps as `ZoneInfo("Asia/Kolkata")` and normalize to UTC via `ensure_utc()`.

## 3. Zero-Debt & 10-Layer `RiskGovernor` (`app/risk/limits.py`, `app/risk/governor.py`, `app/harness/ledger.py`)
- `HardRiskLimits` is frozen and server-owned; `effective_for_genome()` may **only tighten** limits, never widen them.
- Verify core invariants remain unbroken:
  - `Cash >= ₹500.00` (`min_cash_reserve_inr`), `Equity >= 0`, `max_leverage <= 1.0`.
  - Allowed products: `MIS`, `CNC` only (block `MTF`, `NRML`, margin borrowing).
  - Allowed order types: `LIMIT`, `SL_LMT`, `MARKET_COLLAR` (SEBI Apr 2026 `market_protection` compliance).
  - `max_orders_per_sec <= 5` (bot throttle, hard cap `<= 10`; SEBI CAS `<= 20` mods/s).
  - `15:15 IST` OCO **Cancel-Before-Flatten** prevents short-flip double exits.
  - Circuit-lock protection: never mask `0.0` bid/ask or compute `spread = LTP`.

## 4. 4-Lock `KiteLiveBroker` Gate (`app/execution/broker_kite.py`)
Verify `evaluate_four_locks()` enforces **all 4 locks simultaneously** with `LIVE_TRADING_ENABLED=false` default:
1. `ENV_LIVE_TRADING_ENABLED` (`settings.live_trading_enabled is True`)
2. `ENV_CAPITAL_CAP` (`settings.live_capital_cap_inr > 0`; HTTP can only clamp lower)
3. `REDIS_LIVE_UNLOCK_LEASE` (`harness:live:unlock` TTL `0 < ttl <= 28800s`, matches `proof_id` & `genome_id`)
4. `MODE_AND_PROMOTION_PROOF` (`mode == "LIVE"`, `proof.passed is True`, non-expired)

Note: Editing `broker_kite.py`, `limits.py`, `governor.py`, or `kill_switch.py` triggers a `force_ask` confirmation hook.

## 5. Required Verification
```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_sim_costs.py tests/test_simulator.py tests/test_risk_governor.py tests/test_live_gate.py -v
```
Confirm zero-debt `Hypothesis` fuzz tests pass and `ruff check app/sim app/risk app/execution app/harness/ledger.py` exits 0.
