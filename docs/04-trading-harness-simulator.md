# 04 — Unified Trading Harness & Late-2026 NSE Execution Simulator

> **Scope & Status**: Architectural and engineering specification for the unified event-driven trading harness (`` `app/harness/` ``) and realistic late-2026 NSE/Zerodha execution simulator (`` `app/sim/` ``). All target modules shown in backticks are Phase 1–5 blueprint deliverables; links to `../app/*`, `../scripts/*`, `../storage/*`, and `../tests/*` reference verified files in the current Day-1 baseline.
>
> **Companion Documents**: [01 — Market Microstructure, Kite & SEBI](./01-market-microstructure-kite-sebi.md) · [02 — PRISM-QD Training & Validation](./02-training-algorithm-prism-qd.md) · [03 — Multi-Model Architecture](./03-multi-model-architecture.md) · [05 — Risk Engine & Capital Preservation](./05-risk-engine-capital-preservation.md) · [06 — Codebase Audit & Roadmap](./06-codebase-audit-and-roadmap.md)

---

## 1. Design Goal: One Deterministic Engine Across Research, Arena, Shadow, and Live

Most algorithmic trading failures originate in **train/serve skew**: a vectorized Pandas backtest assumes frictionless fills at bar close, while a live loop reads a different WebSocket schema, uses IEEE-754 floats for tick-size rounding, ignores exchange session phases, or bypasses risk checks during order modification.

To eliminate train/serve skew under **Decision D1** (1× cash-backed long-only NSE Equity Intraday `MIS` targeting `5–15` selective round-trips/day on `5m–30m` horizons across the liquid large-caps in [`app/config.py`](../app/config.py#L15-L28), plus an optional `CNC` swing sleeve) and **Decision D5** (Unified Harness + 2026 NSE Simulator), the harness enforces four structural invariants:

1. **Single `Policy` Contract Across Modes 1–4**: Every trading bot implements the exact same pure, zero-I/O `Policy.on_event(...)` interface whether running in Mode 1 (Historical Backtest), Mode 2 (50–500 Bot Evolutionary Arena), Mode 3 (Live-Tick Shadow Paper), or Mode 4 (4-Lock Gated `KiteLiveBroker`).
2. **Non-Bypassable Deterministic Gatekeeping**: Every `OrderIntent` emitted by a `Policy` must pass through the deterministic 10-layer [`RiskGovernor`](./05-risk-engine-capital-preservation.md) and atomic `PortfolioLedger.reserve_for_order()` **before** reaching any `ExecutionBroker`.
3. **Exact `Decimal` / Integer-Paise Monetary Arithmetic**: All prices, tick increments, ledger balances, reservations, fees, taxes, and PnL calculations use `decimal.Decimal` (quantized to `0.0001` INR or integer paise `1 INR = 100 paise`), never IEEE-754 binary `float`. On NSE, a ₹0.10 tick on a ₹2,685.50 share cannot be represented cleanly in binary float (`2685.5 % 0.10 == 0.09999999999990905`), which silently breaks tick validation and ledger reconciliation unless converted at ingestion via `Decimal(str(x))`.
4. **Zero-LLM-on-Tick Determinism**: Neither frontier reasoning models (Tier 1) nor fast intraday models (Tier 2) sit synchronously on the tick path. Semantic overlays arrive asynchronously via TTL-bounded `REGIME_UPDATE` events; replay runs are bit-exact given `(run_id, seed, data_range)`.

---

## 2. Bridging the Day-1 Baseline Without Breaking Existing Tests

The Day-1 codebase passes all 10 unit tests in [`tests/test_market_data.py`](../tests/test_market_data.py) and [`tests/test_storage.py`](../tests/test_storage.py), yet contains several critical couplings that would corrupt backtests or crash live trading if wired naively. The harness resolves every baseline gap additively while preserving 100% backward compatibility with the existing Day-1 API and tests:

| Day-1 Module & Lines | Observed Baseline Coupling / Defect | Non-Breaking Harness Integration Fix |
|---|---|---|
| [`app/state_manager.py`](../app/state_manager.py#L48-L60) | `_status_for_tick()` calls `datetime.now(timezone.utc)` directly, fails with `TypeError` on timezone-naive `KiteTicker` timestamps, and contains a `if dt < now - timedelta(days=7): return "FRESH"` workaround for `2024-01-02` test ticks ([`test_market_data.py`](../tests/test_market_data.py#L20-L43)). | Inject optional `clock: Callable[[], datetime] \| None = None` on `MarketStateManager.__init__`; normalize naive timestamps to UTC/IST at ingestion; keep default fallback only when explicit harness `SimClock` is absent during legacy test compatibility, and strictly forbid the 7-day bypass whenever `strict_freshness=True` (all harness modes). |
| [`app/candle_engine.py`](../app/candle_engine.py#L45-L75) | Line 72 executes `candle.volume += tick.volume`, which assumes per-tick volume deltas (asserted by [`test_candle_aggregator_rolls_up_minute_candles`](../tests/test_market_data.py#L46-L73)). Live Kite `volume_traded` is **cumulative daily volume**, inflating 1m–15m volumes by `60×–10,000×`. | Preserve `CandleAggregator` default behavior for existing callers/tests; add optional `volume_delta: int \| None = None` on [`Tick`](../app/models.py#L9-L18) and compute per-session `delta = max(0, cum_vol - prev_cum_vol)` (resetting on trading-day rollover) inside the feed normalizer before passing `volume_mode="delta"` to harness candle builders. |
| [`app/adapters.py`](../app/adapters.py#L74-L130) | `_on_connect()` (`L74-L78`) calls `ws.subscribe(list(self.symbol_names))` passing string symbols instead of integer `instrument_token`s; `normalize_tick()` (`L103-L130`) keeps only `(price, qty)` in `depth`, discarding `orders` counts, `average_traded_price`, `ohlc`, `buy_quantity`/`sell_quantity`, and circuit limits. | Fix `_on_connect()` to resolve integer tokens and invoke `ws.set_mode(ws.MODE_FULL, tokens)`; extend [`Tick`](../app/models.py#L9-L18) and [`MarketState`](../app/models.py#L21-L31) with optional defaulted fields (`depth_orders`, `vwap`, `ohlc`, `upper_circuit_limit`, `lower_circuit_limit`, `total_buy_qty`, `total_sell_qty`, `volume_delta`) so existing positional/keyword tests stay green. |
| [`app/service.py`](../app/service.py#L13-L37) & [`app/main.py`](../app/main.py#L15-L109) | `MarketDataService` exists in `app/service.py` but is unused in `app/main.py`; `POST /tick` runs synchronous `PostgresCandleStore.save_candle()` per tick. | Wire `MarketDataService` as the shared ingress pipeline for live/shadow ticks, decoupling WebSocket ingestion from async/batched DB sinks and routing ticks cleanly into `FeatureEngine`. |
| [`app/storage.py`](../app/storage.py#L56-L142) | `PostgresCandleStore` opens and closes a brand-new TCP + auth Postgres connection per `save_candle()` call, and [`test_storage.py`](../tests/test_storage.py#L59-L85) monkeypatches `app.storage.psycopg.connect`. | Keep `PostgresCandleStore` intact so monkeypatched tests never break; introduce pooled `PostgresHarnessStore` (`psycopg_pool.ConnectionPool` + `COPY` / `executemany`) under `` `app/harness/` `` for all harness telemetry. |
| [`scripts/backfill.py`](../scripts/backfill.py#L11-L34) | Generates 10 synthetic `2024-01-02` ticks in memory and prints to stdout. | Retain or wrap `build_sample_history()` for smoke checks; implement chunked Kite Historical REST backfill (`<= 3 req/s`) and daily `08:30 IST` `/instruments` sync (Section 6). |

---

## 3. Core Python Protocol Contracts (`app/harness/`)

Every harness component communicates through strict typed contracts using `Decimal` for monetary figures and timezone-aware `datetime` (UTC internally, converted to `Asia/Kolkata` IST at session boundaries).

### 3.1 Value Types & Event Contracts

```python
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from typing import Iterator, Literal, Protocol, Sequence
from pydantic import BaseModel, Field

from app.models import Candle, MarketState, Tick

SessionPhase = Literal[
    "HOLIDAY_WEEKEND",
    "CLOSED_PRE",
    "PRE_OPEN_ALL",        # 09:00–09:05 IST (MKT + LMT; bot observes only)
    "PRE_OPEN_LIMIT",      # 09:05–09:10 IST (LMT only; random close 09:08–09:10)
    "PRE_OPEN_MATCH_BUF",  # 09:10–09:15 IST (equilibrium match + buffer; no orders)
    "CONTINUOUS_ACTIVE",   # 09:15–15:05 IST (entries + exits allowed)
    "NO_NEW_MIS",          # 15:05–15:15 IST (block new MIS; exits & CNC allowed)
    "MIS_FORCE_SQUAREOFF", # 15:15–15:25 IST (bot cancels MIS & flattens before 15:25 RMS)
    "CONTINUOUS_CNC_ONLY", # 15:25–15:30 IST (Zerodha MIS auto-squareoff at 15:25)
    "CLOSING_AUCTION_CAS", # 15:30–15:40 IST (F&O cash stocks effective Dec 7, 2026)
    "HALTED_FROZEN",       # MWCB / exchange halt / stale feed freeze
    "CLOSED_POST",         # 15:45–24:00 IST (settlement, fitness eval, post-mortem)
]

@dataclass(frozen=True)
class SessionState:
    phase: SessionPhase
    trading_date_ist: str
    is_holiday: bool
    mis_entry_allowed: bool
    cnc_entry_allowed: bool
    exits_allowed: bool
    next_transition_ts: datetime
    cas_window_end_ist: str = "15:40:00"  # "15:35:00" for Aug 3–Dec 4, 2026 replay

@dataclass(frozen=True)
class CircuitUpdate:
    symbol: str
    instrument_token: int
    lower_circuit_limit: Decimal
    upper_circuit_limit: Decimal
    mwcb_halt_pct: int | None = None      # 10, 15, or 20 if index MWCB triggered
    ts: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

@dataclass(frozen=True)
class FeedHealth:
    status: Literal["FRESH", "STALE", "DISCONNECTED"]
    tick_age_seconds: float
    dropped_packets: int
    ts: datetime

@dataclass(frozen=True)
class RegimeSnapshot:
    regime: Literal[
        "TREND_LOWVOL", "TREND_HIGHVOL",
        "MEANREV_LOWVOL", "MEANREV_HIGHVOL",
        "CHOP_FLAT", "SHOCK_EVENT",
    ]
    confidence: float
    vol_zscore: float
    veto_active: bool
    risk_scale: float                     # [0.0, 1.0]; defaults to 0.0 on TTL expiry
    valid_until: datetime

@dataclass(frozen=True)
class MarketEvent:
    kind: Literal[
        "TICK", "BAR_CLOSE", "SESSION_PHASE",
        "CIRCUIT", "FEED_HEALTH", "REGIME_UPDATE",
    ]
    ts: datetime                          # Timezone-aware UTC timestamp
    symbol: str | None
    payload: (
        Tick | Candle | SessionState | CircuitUpdate | FeedHealth | RegimeSnapshot
    )
```

### 3.2 Shared Feature, Genome, Order & Ledger Contracts

```python
@dataclass(frozen=True)
class FeatureSnapshot:
    """Immutable point-in-time feature vector computed ONCE per event for N bots."""
    ts: datetime
    symbol: str
    ltp: Decimal
    bid: Decimal
    ask: Decimal
    spread_bps: Decimal
    tick_size: Decimal
    bars_ready: dict[str, Candle]         # Latest closed 1m / 5m / 15m bars
    atr_14: dict[str, Decimal]            # Rolling ATR per timeframe
    realized_vol_30m: float
    vwap_intraday: Decimal
    vwap_zscore: float
    obi_1: float                          # Level-1 Order Book Imbalance
    obi_5: float                          # 5-level weighted OBI
    ofi_delta: float                      # Cont-Kukanov-Stoikov Order Flow Imbalance
    micro_price: Decimal                  # Volume-weighted BBO micro-price
    depth_liq_5bps_inr: Decimal           # Opposite-book liquidity within 5 bps
    depth_liq_10bps_inr: Decimal          # Opposite-book liquidity within 10 bps
    depth_liq_25bps_inr: Decimal          # Opposite-book liquidity within 25 bps
    meta_prob_up: float | None = None     # Optional Loop-1 ONNX calibrated q_t

class ExecutionParams(BaseModel, frozen=True):
    order_style: Literal["PASSIVE_LIMIT_MICRO", "JOIN_BBO", "IOC_MARKETABLE"] = "JOIN_BBO"
    limit_offset_ticks: int = Field(default=0, ge=-3, le=5)
    ttl_ms: int = Field(default=30_000, ge=1_000, le=300_000)
    marketable_collar_bps: int = Field(default=25, ge=5, le=100)

class RegimeFilter(BaseModel, frozen=True):
    allowed_regimes: tuple[str, ...] = ("TREND_LOWVOL", "MEANREV_LOWVOL")
    min_confidence: float = Field(default=0.65, ge=0.50, le=0.99)

class SoftRiskParams(BaseModel, frozen=True):
    """Genomes can ONLY tighten HardRiskLimits, never loosen them."""
    min_edge_to_cost_ratio: float = Field(default=3.0, ge=2.5, le=6.0)
    sl_atr_mult: float = Field(default=1.5, ge=0.75, le=2.5)
    tp_atr_mult: float = Field(default=2.5, ge=1.25, le=4.5)
    breakeven_lock_r: float = Field(default=0.5, ge=0.5, le=1.5)
    max_hold_bars: int = Field(default=12, ge=3, le=45)
    max_trades_per_day: int = Field(default=15, ge=1, le=25)
    cooldown_bars: int = Field(default=3, ge=1, le=20)

class StrategyGenome(BaseModel, frozen=True):
    genome_id: str
    generation: int
    parent_ids: tuple[str, ...]
    product: Literal["MIS", "CNC"] = "MIS"
    symbols: tuple[str, ...]
    signal_params: dict[str, float | int | str]  # <= 10 free numeric genes, AST depth <= 3
    execution_params: ExecutionParams
    regime_filter: RegimeFilter
    risk_overrides: SoftRiskParams
    compiled_policy_version: str

@dataclass(frozen=True)
class OrderIntent:
    bot_id: str
    genome_id: str
    symbol: str
    instrument_token: int
    product: Literal["MIS", "CNC"]
    side: Literal["BUY", "SELL"]
    order_type: Literal["LIMIT", "SL_LMT", "MARKET_COLLAR"]
    qty: int
    limit_price: Decimal | None
    stop_loss_price: Decimal | None       # Mandatory on all entry intents
    take_profit_price: Decimal | None
    expected_edge_bps: Decimal            # Forecasted gross return used in Layer-4 Edge Gate
    reason: str
    ts: datetime

@dataclass(frozen=True)
class RoundTripCostEstimate:
    entry_cost: Decimal
    exit_cost: Decimal
    dp_charge: Decimal
    total_explicit_cost: Decimal
    est_spread_plus_slip: Decimal
    total_friction_inr: Decimal
    total_friction_bps: Decimal
    is_same_day_cnc: bool = False

@dataclass(frozen=True)
class ApprovedOrder:
    order_id: str
    intent: OrderIntent
    approved_qty: int
    collared_limit_price: Decimal
    stop_loss_price: Decimal | None
    reserved_cash: Decimal
    market_protection_pct: int | None     # -1 (auto) or 1..100 for Kite v5.1+
    algo_id: str

@dataclass(frozen=True)
class RiskDecision:
    status: Literal["APPROVED", "CLIPPED", "REJECTED", "FLATTEN_ALL", "HALT"]
    rule_code: str
    reason: str
    approved_order: ApprovedOrder | None = None
    detail: dict[str, str | float | int] = field(default_factory=dict)

@dataclass(frozen=True)
class BrokerAck:
    broker_order_id: str
    order_id: str
    accepted: bool
    status: Literal["PENDING_LATENCY", "OPEN", "REJECTED", "CANCELLED"]
    ack_ts: datetime
    reject_reason: str | None = None

@dataclass(frozen=True)
class OrderUpdate:
    broker_order_id: str
    order_id: str
    status: Literal["OPEN", "PARTIAL", "FILLED", "CANCELLED", "REJECTED"]
    filled_qty: int
    remaining_qty: int
    avg_price: Decimal
    ts: datetime
    reject_reason: str | None = None

@dataclass(frozen=True)
class FillEvent:
    fill_id: str
    order_id: str
    broker_order_id: str
    bot_id: str
    symbol: str
    product: Literal["MIS", "CNC"]
    side: Literal["BUY", "SELL"]
    qty: int
    fill_price: Decimal
    ref_mid_price: Decimal
    slippage_bps: Decimal
    fees_breakdown: dict[str, Decimal]    # brokerage, stt, exchange_tx, sebi, stamp, gst, dp
    total_fee: Decimal
    ts: datetime

@dataclass(frozen=True)
class EquitySnapshot:
    ts: datetime
    cash: Decimal
    reserved_cash: Decimal
    market_value: Decimal
    equity: Decimal
    hwm: Decimal
    cppi_floor: Decimal
    cushion: Decimal
    realized_pnl_today: Decimal
    unrealized_pnl: Decimal

@dataclass(frozen=True)
class PortfolioView:
    """Read-only point-in-time snapshot passed to Policy and RiskGovernor."""
    bot_id: str
    cash: Decimal
    reserved_cash: Decimal
    equity: Decimal
    day_start_equity: Decimal
    hwm: Decimal
    cppi_floor: Decimal
    positions: dict[str, tuple[int, Decimal]]   # symbol -> (qty, avg_entry_price)
    open_order_ids: tuple[str, ...]
    trades_today: int
    consecutive_losses: int
    realized_pnl_today: Decimal
    unrealized_pnl: Decimal
    risk_state: Literal["ACTIVE", "COOLDOWN", "DAILY_HALT", "HARD_HALT"]
    cooldown_until: datetime | None

@dataclass(frozen=True)
class TradeRecord:
    trade_id: str
    symbol: str
    product: Literal["MIS", "CNC"]
    qty: int
    entry_price: Decimal
    exit_price: Decimal
    gross_pnl: Decimal
    total_cost: Decimal
    net_pnl: Decimal
    exit_reason: str
    opened_ts: datetime
    closed_ts: datetime

@dataclass(frozen=True)
class BrokerAccountSnapshot:
    ts: datetime
    available_cash: Decimal
    positions: dict[str, int]             # symbol -> net qty
    open_order_ids: tuple[str, ...]
```

### 3.3 Core Service Protocols

```python
class Clock(Protocol):
    def now(self) -> datetime: ...        # UTC; SimClock advances per MarketEvent; WallClock = UTC now

class DataFeed(Protocol):
    def iter_events(self) -> Iterator[MarketEvent]: ...

class FeatureEngine(Protocol):
    """Single shared stateful ring-buffer computer per run. Computes ONCE per event, read-only fan-out."""
    def update(self, event: MarketEvent) -> FeatureSnapshot | None: ...

class Policy(Protocol):
    """PURE, DETERMINISTIC, ZERO-I/O, ZERO-LLM-ON-TICK. Identical across Modes 1–4."""
    genome: StrategyGenome
    def on_event(
        self,
        event: MarketEvent,
        features: FeatureSnapshot,
        portfolio: PortfolioView,
        regime: RegimeSnapshot | None,
    ) -> list[OrderIntent]: ...

class RiskGovernor(Protocol):
    """DETERMINISTIC NON-BYPASSABLE GATE below all strategies/LLMs and above ExecutionBroker."""
    def evaluate(
        self,
        intent: OrderIntent,
        market: MarketState,
        session: SessionState,
        portfolio: PortfolioView,
        cost_est: RoundTripCostEstimate,
    ) -> RiskDecision: ...

class PortfolioLedger(Protocol):
    """Strict double-entry cash + reserved_cash + positions + fees + HWM + CPPI floor. Isolated per bot_id."""
    def reserve_for_order(self, order_id: str, cash_needed: Decimal) -> bool: ...
    def release_reservation(self, order_id: str) -> None: ...
    def apply_fill(self, fill: FillEvent) -> TradeRecord | None: ...
    def mark_to_market(self, prices: dict[str, Decimal], ts: datetime) -> EquitySnapshot: ...

class ExecutionBroker(Protocol):
    """Implemented identically by SimulatedBroker (Modes 1–3) and KiteLiveBroker (Mode 4)."""
    def submit(self, order: ApprovedOrder) -> BrokerAck: ...
    def cancel(self, broker_order_id: str) -> BrokerAck: ...
    def modify(self, broker_order_id: str, new_price: Decimal, new_qty: int) -> BrokerAck: ...
    def on_market_event(self, event: MarketEvent) -> list[OrderUpdate | FillEvent]: ...
    def reconcile(self) -> BrokerAccountSnapshot: ...

class TelemetryStore(Protocol):
    """Buffered batch sink -> Postgres (durable) + Redis (hot state) + optional Parquet (Arena)."""
    def record_order(self, order: ApprovedOrder | OrderUpdate) -> None: ...
    def record_trade(self, trade: TradeRecord) -> None: ...
    def record_risk_event(self, decision: RiskDecision, ts: datetime) -> None: ...
    def record_daily_pnl(self, snapshot: EquitySnapshot, session_date: str) -> None: ...
    def flush(self) -> None: ...
```

### 3.4 Single-Code-Path Event Pipeline

```mermaid
flowchart TB
    FEED["DataFeed (Parquet / Postgres / KiteTicker MODE_FULL)"] --> FSM["SessionFSM & FeedHealth"]
    FSM --> FEAT["Shared FeatureEngine (Compute ONCE per Event -> FeatureSnapshot)"]
    FEAT -->|"Read-Only Fan-Out (1..500 Bots)"| POL["Bot i: Policy(StrategyGenome_i) -> OrderIntent"]
    POL --> GOV["10-Layer RiskGovernor (Immutable HardRiskLimits, Zero LLM)"]
    GOV -->|"REJECTED / HALT"| RLOG["TelemetryStore.record_risk_event() -> risk_events"]
    GOV -->|"APPROVED / CLIPPED"| LEDGER["PortfolioLedger.reserve_for_order() (Atomic Cash + Fee + ₹500 Lock)"]
    LEDGER -->|"Zero-Debt Invariant Passed"| BROKER["ExecutionBroker (SimulatedBroker Modes 1-3 | KiteLiveBroker Mode 4)"]
    BROKER -->|"FillEvent / OrderUpdate"| APPLY["PortfolioLedger.apply_fill() -> Double-Entry Update"]
    APPLY --> TELEM["TelemetryStore (Postgres COPY + Redis + L2 Parquet)"]
```

---

## 4. Operating Modes (Modes 1–4) & Concurrency Architecture

| Mode | Feed Source | ExecutionBroker | Concurrency & Compute Pattern | Determinism & Persistence Strategy |
|---|---|---|---|---|
| **1. Historical Replay Backtest** | Historical Parquet L2 ticks or Postgres `candles_1m/5m/15m` | `SimulatedBroker` (seeded RNG) | **2-Stage Funnel**: (a) Fast NumPy/Polars vectorized coarse filter (`1,000–10,000` configs); (b) Exact event-driven bar/tick replay for top survivors. | Deterministic `SimClock`; `seed = sha256(run_id, genome_id, date)`. Full audit rows flushed via Postgres `COPY`. |
| **2. Multi-Bot Evolutionary Arena** | Single shared `ArenaBusFeed` (historical stream or live ticks) | `50–500` isolated `SimulatedBroker` + `PortfolioLedger` + `RiskGovernor` instances | **Shared-Feature Fan-Out**: 1 `FeatureEngine` computes indicators once per tick/bar -> read-only broadcast (`~1–4 ms/tick` for 500 bots). Offline multi-year epochs shard `N` bots across `K` processes via `ProcessPoolExecutor` over read-only memory-mapped (`mmap`) NumPy/Arrow feature arrays. | **Zero Postgres writes on tick path**: ring buffers hold transient orders/fills; only `daily_pnl`, `generation_lineage`, and top-K/sampled full trade logs flush to Postgres; Redis ZSET `harness:arena:{run_id}:leaderboard` updates every `5s`. |
| **3. Live-Tick Shadow Paper** | Live `KiteTicker` (`MODE_FULL`, 184B) via [`MarketDataService`](../app/service.py) | `SimulatedBroker` (live 5-level depth sweep + latency heap + exact 2026 NSE fees) | Runs `5–20` Champion + Challenger genomes + `CASH_ONLY` sentinel concurrently on real-time NSE ticks, plus an EOD **Replay-vs-Shadow Drift Monitor**. | Persists `simulated_orders`, `trades`, `risk_events`, `daily_pnl` to Postgres + Redis; records raw live `MODE_FULL` ticks to daily partitioned Parquet archives for future Mode 1/2 replay. |
| **4. Live Capital Execution** | Live `KiteTicker` (`MODE_FULL`) + Kite WS Order Postbacks | `KiteLiveBroker` (**HARD-DISABLED BY DEFAULT**) | Single promoted champion (or capped multi-sleeve ensemble). Continuous **Broker Reconciliation Loop** every `15s` + on every order postback. | **4-Lock Gate** + **Divergence Halt** (`qty != 0` or unexplained `cash > ₹10` -> immediate `HALT` + flatten MIS + operator alert). |

### 4.1 Why the 2-Stage Funnel + Shared `mmap` Arena Avoids Bottlenecks

- **Pure Vectorized Alone Is Unsafe**: Vectorized NumPy cannot accurately simulate FIFO passive queue positions, cancel races during `180 ms` REST RTT, intra-bar SL-before-TP path dependency, ratcheting CPPI exposure caps, or `+0.5R` breakeven locks.
- **Pure Event-Driven Over 10,000 Genomes Is Too Slow**: Recomputing rolling VWAP/ATR/OBI 10,000 times inside Python loops wastes CPU.
- **Resolution**:
  1. Vectorized Stage 1 eliminates unviable parameter vectors in seconds while **recording every tested config into Postgres `generation_lineage`** so multiple-testing trial counts (`N_eff` for DSR and CSCV `PBO` in [02 — PRISM-QD](./02-training-algorithm-prism-qd.md)) never hide failed trials.
  2. Event-driven Stage 2 (`Arena`) computes `FeatureSnapshot` **once** per timestamp into read-only shared `mmap` arrays (when running multi-year offline epochs across CPU cores via `ProcessPoolExecutor`) or in-process fan-out (when running live/single-day runs), giving exact microstructure realism for `50–500` competing bots simultaneously.

### 4.2 Mode 3 Live L2 Parquet Archival Schema

Because Kite Historical REST API (`GET /instruments/historical/...`) provides **OHLCV candles only** and **no historical L2 depth**, Mode 3 Shadow Paper acts as the system's high-fidelity data recorder. Every normalized `MODE_FULL` packet writes a daily zstd-compressed Parquet file (`data/l2_ticks/YYYY-MM-DD/{symbol}.parquet`) containing:
- `exchange_ts_utc`, `recv_ts_utc`, `instrument_token`, `symbol`
- `ltp`, `last_traded_quantity`, `cum_volume_traded`, `volume_delta`, `avg_traded_price`
- `total_buy_qty`, `total_sell_qty`, `lower_circuit_limit`, `upper_circuit_limit`
- `bid_px_1..5`, `bid_qty_1..5`, `bid_orders_1..5`, `ask_px_1..5`, `ask_qty_1..5`, `ask_orders_1..5`

---

## 5. Realistic Late-2026 NSE Execution Simulator (`app/sim/`)

`SimulatedBroker` models every structural friction verified against NSE and Zerodha specifications as of December 2026 ([01 — Market Microstructure, Kite & SEBI](./01-market-microstructure-kite-sebi.md)).

### 5.1 Apr-2025 / Apr-2026 NSE Price-Tiered Tick Quantization (`app/sim/tick_size.py`)

Effective 15 April 2025 (reviewed monthly by NSE and active throughout 2026), NSE equity cash tick sizes depend on the stock's price band—**never hardcode ₹0.05**:

| NSE Share Price Band | Tick Size (`₹`) | Affected Symbols in [`app/config.py`](../app/config.py#L15-L28) (Illustrative 2026 Prices) |
|---|---|---|
| `< ₹250.00` | **₹0.01** | — *(any sub-₹250 additions dynamically synced)* |
| `₹250.00 – ₹1,000.00` | **₹0.05** | `ITC`, `SBIN` *(if `<= ₹1,000` at monthly review)* |
| `> ₹1,000.00 – ₹5,000.00` | **₹0.10** | `RELIANCE`, `HDFCBANK`, `ICICIBANK`, `INFY`, `TCS`, `LT`, `AXISBANK`, `BHARTIARTL` *(8 of 10 defaults!)* |
| `> ₹5,000.00 – ₹10,000.00` | **₹0.50** | High-price large-caps *(dynamic sync)* |
| `> ₹10,000.00 – ₹20,000.00` | **₹1.00** | High-price scrips *(dynamic sync)* |
| `> ₹20,000.00` | **₹5.00** | Ultra-high-price scrips *(dynamic sync)* |

**Quantization Rule**:
- `SimulatedBroker` reads the authoritative `tick_size` from the daily `08:30 IST` `/instruments` snapshot (falling back to the price-band lookup only for synthetic tests).
- All order prices quantize in `Decimal`: passive `BUY` orders round **down** (`ROUND_FLOOR`) to the nearest valid tick; passive `SELL` orders round **up** (`ROUND_CEILING`); stop-triggers and marketable collars snap strictly onto the tick grid before submission, rejecting any unquantizable or non-positive price.

### 5.2 Deterministic Latency Injection & Cancel-Race Engine (`PendingActionQueue`)

Retail algorithms hosted in AWS Mumbai (`ap-south-1`) experience ~45–55 ms median Kite order RTT on calm days and 80–350+ ms spikes during expiry/open bursts, plus WebSocket tick relay variance.

```text
Tick T_k arrives at t_k ─► Policy emits OrderIntent ─► RiskGovernor approves at t_submit = t_k
                                                               │
                                                               ▼
                       PendingActionQueue (min-heap keyed by (t_effective, seq_id))
                       t_effective = t_submit + Δt,  Δt = base_ms + rng.lognormal(...)
                                                               │
     ┌─────────────────────────────────────────────────────────┴──────────────────────────┐
     ▼                                                                                    ▼
Tick T_k itself is NEVER eligible (Zero Lookahead)                        First event with ts >= t_effective pops
                                                                          & executes action (submit/modify/cancel)
```

- **Configurable Profiles (`50–500 ms`)**:
  - `RETAIL_MUMBAI_DEFAULT`: lognormal RTT with **180 ms median**, **80–350 ms** typical P10–P90 range.
  - `FAST_COLOCATED_PROXY`: `50 ms` deterministic floor.
  - `STRESS_VOLATILE`: `500 ms` tail stress profile (used in validation Stage 7).
- **Zero Same-Tick Lookahead**: An order generated on `Tick` $T_k$ is **never** matched against $T_k$; it becomes active only when the heap pops at `event.ts >= t_effective`.
- **Cancel-Race Realism**: If `cancel(broker_order_id)` is issued at $t_c$, the cancel enters `PendingActionQueue` with effective timestamp $t_c + \Delta t$. Any market tick arriving in $[t_c, t_c + \Delta t)$ **can still fill the resting limit order** before the cancel reaches the matching engine—eliminating phantom "free cancel" alpha.

### 5.3 L2 `MODE_FULL` 5-Level Depth Sweep & Synthetic Level-6 Impact

When a collared marketable limit (`IOC_MARKETABLE` or crossing `LIMIT`) becomes effective at `t_effective`:
1. **Walk Opposite Book**: For `BUY`, iterate visible `asks[0..4]` while `level.price <= order.collared_limit_price` (reverse for `SELL` against `bids[0..4]`).
2. **Participation Cap (`35%`)**: At each visible level, cap fillable quantity at `max_level_fill = floor(level.qty * 0.35)` (configurable `participation_cap`, default `0.35`). This prevents unrealistic consumption of stale top-of-book liquidity that institutional colocation bots race for during ~1 Hz Kite snapshot intervals.
3. **Remainder Beyond Visible 5 Levels**:
   - **Collared Limit (`LIMIT` / `IOC_MARKETABLE`)**: Any unfilled remainder either rests passively at `collared_limit_price` (`DAY` TIF) or cancels (`IOC`). It **never** fills above the collar.
   - **Market-Protected Order (`MARKET_COLLAR`)**: Any remainder exceeding all 5 visible levels sweeps a synthetic Level-6+ impact curve:
     $$P_{\text{L6+}} = P_{L5} \pm \max\!\left(\text{tick\_size},\; \text{tick\_size} \cdot k_{\text{imp}} \cdot \sqrt{\frac{Q_{\text{rem}}}{\bar{Q}_{L1\text{–}L5}}}\right)$$
     where $k_{\text{imp}} \ge 1.0$, quantized to a valid NSE tick and **strictly clamped** to `[lower_circuit_limit, upper_circuit_limit]` and the order's `market_protection` collar.

### 5.4 Passive Limit Order FIFO Queue & Partial-Fill Model

For a passive `LIMIT` order resting at `limit_price`:
- **Initial Queue Placement**:
  - If `limit_price` sits strictly inside the current spread (price improvement: `bid < limit < ask` for `BUY`), `queue_ahead = 0`.
  - If `limit_price` joins an existing displayed book level, `queue_ahead = displayed_qty_at_level * queue_conservatism` (default `queue_conservatism = 1.0`, placing the order at the back of the FIFO queue).
- **Per-Tick Matching on Subsequent `Tick` Events** (accounting for ~1 Hz `KiteTicker` snapshot physics where intermediate trades appear in `volume_delta`):
  - **Trade-Through (`ltp < limit` for BUY; `ltp > limit` for SELL)**: The market traded past our limit price; fill `min(rem_qty, max(1, volume_delta))` at `limit_price`.
  - **Touch (`ltp == limit`)**: Decrement `queue_ahead` by `traded_at_level + 0.25 * max(0, prev_level_qty - curr_level_qty - traded_at_level)` (crediting `25%` of observed book-size cancellations so partial cancel attrition is modeled conservatively). Once `queue_ahead <= 0`, fill `min(rem_qty, remaining_vol_delta)` at `limit_price`.
  - **Book-Crossed Without Trade (`ask <= limit` for BUY / `bid >= limit` for SELL)**: Immediate fill up to `floor(opposite_level_qty * participation_cap)` at `limit_price`.

### 5.5 Historical Bar-Mode Fallback (When L2 Depth Is Unavailable)

When replaying multi-year Kite Historical OHLCV candles (`1m`/`5m`/`15m`) prior to L2 Parquet capture:
1. **Next-Bar Execution Only**: A signal evaluated on bar $t$ close can fill **no earlier than bar $t+1$ Open**.
2. **Dynamic Spread + ATR Impact Slippage**:
   $$\text{slip}_{t+1} = \frac{\text{est\_spread}}{2} + c_{\text{vol}} \cdot \text{ATR}_{14,t} \cdot \sqrt{\frac{\text{qty}}{\max(1, \text{bar\_vol}_{t+1})}}$$
   with fillable volume per bar capped at `5%` of `bar_vol_{t+1}` (partial fills or rejections above cap).
3. **Pessimistic Intra-Bar Tie-Break**: Whenever both a protective Stop-Loss (`SL`) and Take-Profit (`TP`) fall inside bar $t+1$'s `[low, high]` range, `SimulatedBroker` **always assumes Stop-Loss triggered first**.

### 5.6 Late-2026 NSE Session State Machine (`SessionFSM`)

`SessionFSM` enforces the September 7, 2026 NSE Pre-Open split, Zerodha's `15:25 IST` Equity MIS auto-square-off (`₹59` penalty), and SEBI/NSE's revised **December 7, 2026 Closing Auction Session (CAS)** (which applies to all F&O-enabled cash equities—including **all 10 default symbols in [`app/config.py`](../app/config.py#L15-L28)**):

```mermaid
stateDiagram-v2
    [*] --> HOLIDAY_WEEKEND : NSE holiday or weekend
    HOLIDAY_WEEKEND --> CLOSED_PRE : Next trading day 00:00 IST
    CLOSED_PRE --> PRE_OPEN_ALL : 09:00 IST (MKT and LMT, observe only)
    PRE_OPEN_ALL --> PRE_OPEN_LIMIT : 09:05 IST (LMT only, random close 09:08-09:10)
    PRE_OPEN_LIMIT --> PRE_OPEN_MATCH_BUF : 09:10 IST (Eq open 09:10-12, buffer 09:12-15)
    PRE_OPEN_MATCH_BUF --> CONTINUOUS_ACTIVE : 09:15 IST (Normal trading)

    CONTINUOUS_ACTIVE --> HALTED_FROZEN : MWCB or Stock Circuit or Feed Stale
    HALTED_FROZEN --> CONTINUOUS_ACTIVE : Reopening auction cleared and FRESH
    HALTED_FROZEN --> CLOSED_POST : 15:45 IST (Rest-of-day halt)

    CONTINUOUS_ACTIVE --> NO_NEW_MIS : 15:05 IST (Block new MIS, exits and CNC ok)
    NO_NEW_MIS --> MIS_FORCE_SQUAREOFF : 15:15 IST (Cancel MIS and flatten, 15:20 alarm)
    MIS_FORCE_SQUAREOFF --> CONTINUOUS_CNC_ONLY : 15:25 IST (Zerodha RMS sq-off ₹59)
    CONTINUOUS_CNC_ONLY --> CLOSING_AUCTION_CAS : 15:30 IST (CAS Dec 7 2026 15:30-15:40)
    CLOSING_AUCTION_CAS --> CLOSED_POST : 15:45 IST (EOD settlement and evolution)
    CLOSED_POST --> [*]
```

**Critical Session & Historical Replay Rules**:
- **Pre-Open Split (Effective Sep 7, 2026)**:
  - `09:00–09:05 IST` (`PRE_OPEN_ALL`): Market and limit orders accepted/modified/cancelled by exchange; bot **observes only** (`0` orders).
  - `09:05–09:10 IST` (`PRE_OPEN_LIMIT`): Limit orders only (`MKT` rejected); random close occurs between `09:08` and `09:10 IST`.
  - `09:10–09:15 IST` (`PRE_OPEN_MATCH_BUF`): `09:10–09:12` equilibrium open price discovery + `09:12–09:15` buffer; **no orders**.
- **MIS Safety Buffers**:
  - `15:05 IST` (`NO_NEW_MIS`): Hard block on all new `MIS` entries; `MIS` exits and `CNC` trades allowed.
  - `15:15 IST` (`MIS_FORCE_SQUAREOFF`): Bot automatically cancels all open `MIS` orders and submits collared marketable-limit exits for all `MIS` positions (`10-minute` cushion before Zerodha's `15:25 IST` RMS auto-square-off that incurs `₹50 + 18% GST = ₹59` per order). Unsquared `MIS` remaining at `15:20 IST` fires a critical alarm and global kill-switch escalation.
- **Closing Auction Session (CAS, Effective Dec 7, 2026)**:
  - Applies to all F&O cash equities (`15:30–15:40 IST` order phases; reference price = `15:15–15:30` VWAP `±3%` band; `15:30–15:31` ref window; `15:31–15:36` MKT+LMT; `15:36–15:38/40` LMT-only with random close; `SL` orders banned; `15:40–15:45` matching/buffer). Bot default: **NO ORDERS** during CAS.
- **Historical Replay Date Guard (Aug 3 – Dec 4, 2026)**: Between August 3 and December 4, 2026, NSE initially piloted CAS at `15:15–15:35 IST`, meaning F&O cash continuous trading ended at `15:15 IST` rather than `15:30 IST`. `SessionFSM` switches `continuous_end_ist` and `cas_window` automatically based on `session_date` and overrides from the Postgres `market_holidays` table (handling Diwali Muhurat and special sessions).

### 5.7 Market-Wide Circuit Breakers (MWCB), Price Bands & Feed Freeze

- **Index MWCB (`Nifty 50` / `Sensex` vs. previous close)**:
  - `10%` move: `45m` halt (`< 13:00 IST`), `15m` halt (`13:00–14:30 IST`), no halt (`>= 14:30 IST`), followed by a `15m` reopening call auction.
  - `15%` move: `105m` halt (`< 13:00 IST`), `45m` halt (`13:00–14:00 IST`), rest-of-day halt (`>= 14:00 IST`), `+ 15m` call auction if reopened.
  - `20%` move: immediate rest-of-day halt at any time.
- **Individual Stock Price Bands (`2% / 5% / 10% / 20%` non-F&O; `10%` dynamic cooling-off band for F&O stocks)**:
  - **Upper Circuit Lock** (`asks == []` or `ltp >= upper_circuit_limit`): `BUY` orders are **unfillable**; `SELL` orders fill against resting UC bids.
  - **Lower Circuit Lock** (`bids == []` or `ltp <= lower_circuit_limit`): **`SELL` orders are UNFILLABLE**. `SimulatedBroker` explicitly refuses to execute Stop-Loss sells when a stock is locked at Lower Circuit so that evolution penalizes circuit-prone exposure instead of assuming phantom stop protection.
- **Feed Freeze**: Whenever `market_data_status != "FRESH"` (tick age `> stale_threshold_seconds`), `SimulatedBroker` blocks new simulated fills and `RiskGovernor` rejects new entry orders.

### 5.8 Pluggable NSE Tax & Cost Engine (`ZerodhaNSECostModel`)

All statutory and brokerage charges use verified **December 2026 Zerodha / NSE rates** (including Union Budget 2026–27 F&O STT hikes effective `1 April 2026` and NSE's `0.00307%` equity transaction charge including IPFT):

| Cost Component | Equity Intraday (`MIS`) | Equity Delivery (`CNC`) | NSE Futures (Reference) | NSE Options (Reference) |
|---|---|---|---|---|
| **Brokerage** | `min(0.03%, ₹20)` / order | **₹0** | `min(0.03%, ₹20)` / order | Flat **₹20** / order |
| **STT** *(rounded to `₹1`)* | `0.025%` sell side | `0.10%` **buy & sell** | `0.05%` sell side *(Apr 2026)* | `0.15%` sell premium *(Apr 2026)* |
| **NSE Tx Charge (incl. IPFT)** | `0.00307%` buy & sell | `0.00307%` buy & sell | `0.00183%` buy & sell | `0.03553%` on premium |
| **SEBI Turnover Fee** | `₹10 / crore` (`0.0001%`) | `₹10 / crore` (`0.0001%`) | `₹10 / crore` | `₹10 / crore` |
| **GST** | `18%` on `(brok + tx + SEBI)` | `18%` on `(tx + SEBI)` | `18%` on `(brok + tx + SEBI)` | `18%` on `(brok + tx + SEBI)` |
| **Stamp Duty** | `0.003%` buy side | `0.015%` buy side | `0.002%` buy side | `0.003%` buy side |
| **DP Charge (CDSL sell)** | `₹0` | **₹15.34** / scrip / sell day | `₹0` | `₹0` |
| **Auto-SqOff Penalty** | **₹59** (`₹50 + 18% GST`) if RMS closes | N/A | `₹59` if RMS closes | `₹59` if RMS closes |

**Exact Round-Trip Formula & Verified Breakeven Costs** (Buy = Sell = $N$, Turnover = $2N$, before bid-ask spread/slippage of `~4–10 bps` on NSE large-caps):

$$\text{Total\_RT} = \text{Brok}_{\text{RT}} + \text{round}_{\text{₹1}}(\text{STT}) + 2\cdot r_{\text{exch}}N + 2\cdot 10^{-6}N + r_{\text{stamp}}N + 0.18(\text{Brok}_{\text{RT}} + \text{Exch} + \text{SEBI}) + \text{DP}$$

| Trade Profile (Notional $N$) | Explicit Fees & Taxes (`₹`) | Explicit Breakeven (`bps`) | All-In Hurdle w/ Spread & Slippage |
|---|---|---|---|
| **MIS `₹25,000`** *(0.03% < ₹20 cap)* | **₹26.57** | **10.63 bps** | **~15–21 bps** |
| **MIS `₹1,00,000`** *(hits ₹20/leg cap at ₹66,667)* | **₹82.68** | **8.27 bps** | **~12–18 bps** |
| **MIS `₹5,00,000`** *(approaches 3.55 bps asymptotic floor)* | **₹224.61** | **4.49 bps** | **~9–13 bps** |
| **CNC `₹25,000`** *(overnight w/ ₹15.34 DP)* | **₹70.96** | **28.38 bps** | **~32–38 bps** |
| **CNC `₹1,00,000`** *(overnight w/ ₹15.34 DP)* | **₹237.82** | **23.78 bps** | **~28–34 bps** |

*(Note: Small `0.01` INR rounding variations e.g. `₹70.96` vs `₹70.97` depend on whether statutory `ROUND_HALF_UP` is applied per line item or on total; `ZerodhaNSECostModel` rounds STT per contract-note rule to nearest integer `₹1` and remaining lines to `0.01` INR.)*

**Critical Subtle NSE/Zerodha Classification Rules Implemented in `ZerodhaNSECostModel`**:
1. **Same-Day `CNC` Intraday Tax Rule**: Buying and selling the same stock on the same calendar trading day under `CNC` is classified by NSE/CDSL as **intraday**—there is **no DP debit (`₹0`)**, sell STT drops from `0.10%` to `0.025%`, buy stamp duty drops from `0.015%` to `0.003%`, and Zerodha charges `₹0` delivery brokerage. `CostModel.estimate()` classifies cleanly on `(product, is_same_day_roundtrip)`.
2. **`effective_date` Versioning & `stress_multiplier`**: Fee tables are keyed by `effective_date` (e.g., pre- and post-`2026-04-01`), and support `stress_multiplier` (`1.0` for live/shadow parity, **`1.5–2.0`** for evolutionary fitness and Mode 4 Promotion Proof stress checks).

---

## 6. Historical Backfill, Daily `/instruments` Sync & Synthetic Generator

### 6.1 Chunked Kite Historical Backfill (`scripts/backfill.py` Replacement)

The Day-1 [`scripts/backfill.py`](../scripts/backfill.py) must evolve into a rate-limited, idempotent historical ingestion pipeline calling `GET /instruments/historical/:instrument_token/:interval`:

- **Rate Limiter**: Strict client token-bucket paced at **`<= 3 req/sec`** (official Kite Historical API limit; configurable `2.5 req/sec` conservative default to prevent HTTP `429` retries).
- **Per-Request Lookback Chunk Windows** (never request more than the API allows per call):
  - `minute` (`1m`) / `2minute`: **60 days** per chunk
  - `3minute` / `5minute` / `10minute`: **100 days** per chunk
  - `15minute` / `30minute`: **200 days** per chunk
  - `60minute` (`1h`): **400 days** per chunk
  - `day`: **2,000 days** per chunk
- **Stitching & Hygiene Rules**:
  - Split multi-year ranges backward from `end_date` into non-overlapping `[chunk_start, chunk_end]` intervals; filter bars outside active continuous trading (`09:15–15:30 IST`, respecting `09:15–15:15 IST` for Aug 3–Dec 4, 2026 F&O cash equities) and skip dates present in `market_holidays`.
  - Bulk upsert via Postgres `COPY` staging table `ON CONFLICT (instrument_token, timeframe, ts) DO UPDATE` into `candles_1m`, `candles_5m`, and `candles_15m`.
  - **L2 Depth Caveat**: Kite Historical REST returns OHLCV (+ OI) only—never historical 5-level order-book depth. Historical bar replay therefore runs under Section 5.5 (`Bar-Mode Fallback`) until Mode 3 live recording accumulates multi-month L2 Parquet archives.

### 6.2 Daily `08:30 IST` `/instruments` Master Sync

Every trading morning at `08:30 IST` (after Zerodha's `06:00 IST` daily token reset and `08:00–08:25 IST` exchange master refresh):
- Fetch `GET /instruments` gzip CSV (`10 req/s` endpoint class, 1 call/day).
- Key instruments by `(exchange, tradingsymbol)` rather than raw token alone (protecting against corporate actions / token reassignments).
- Refresh `instrument_token`, authoritative monthly `tick_size`, `lot_size`, `segment`, and CAS eligibility flags in `instruments` and Redis before `09:00 IST` pre-open.

### 6.3 Multi-Regime Synthetic NSE Market Generator (`app/sim/synthetic.py`)

Before multi-year live `MODE_FULL` L2 Parquet captures exist—and to stress-test genomes against rare tail crises without overfitting one historical path—the harness includes a seeded **Multi-Regime Synthetic NSE Generator**:

1. **6-State Continuous-Time Markov Regime Driver**: Samples regime sequences across `TREND_LOWVOL`, `TREND_HIGHVOL`, `MEANREV_LOWVOL`, `MEANREV_HIGHVOL`, `CHOP_FLAT`, and `SHOCK_EVENT`, with configurable transition matrices and shock-injection schedules (e.g., `-8%` gap-down open or `-10%` intraday cascade).
2. **Intraday NSE U-Shaped Volatility & Volume Profile**: Scales instantaneous variance $\sigma(t)$ and trade arrival intensity $\lambda(t)$ across IST session buckets (`09:15–09:45` opening surge, `11:30–13:30` midday chop, `14:30–15:15` MIS unwind acceleration).
3. **Correlated Multi-Stock Jump-Diffusion + L2 Book Synthesis**:
   - Generates cross-correlated log-returns across the 10 [`app/config.py`](../app/config.py#L15-L28) symbols via a common NIFTY-50 factor + sector/idiosyncratic innovations quantized onto exact Apr-2026 price-tiered ticks.
   - Emits ~1 Hz `MODE_FULL` 5-level depth snapshots (`bid_1..5`, `ask_1..5`, `orders`, cumulative `volume_traded` + `volume_delta`) where bid-ask spread widens monotonically with `vol_z` and depth collapses to empty opposite levels during synthetic UC/LC circuit locks.
4. **Hard Isolation Tag**: Every synthetic run is permanently flagged `sim_config_json.source = "synthetic"` in Postgres `runs`. Synthetic sessions validate invariants and stress-test tail behavior, **but NEVER count toward Mode 4 Promotion Proof Gate requirements** (which accept only real historical + live Mode 3 NSE sessions).

---

## 7. Telemetry Mapping & Simulator Verification Checklist

- **PostgreSQL Audit Tables** ([`storage/postgres/schema.sql`](../storage/postgres/schema.sql)): `market_holidays`, `runs`, `virtual_portfolios` (with DB-enforced `CHECK (cash >= 0)` and `CHECK (equity >= 0)`), `simulated_orders`, `trades`, `daily_pnl`, `risk_events`, `promotion_proofs`.
- **Redis Hot Keys**: `session:nse:state`, `harness:run:{run_id}:status`, `harness:arena:{run_id}:leaderboard` (ZSET), `harness:bot:{run_id}:{bot_id}:portfolio`, `harness:regime:latest`.
- **Phase 1–3 Mandatory Simulator Test Assertions**:
  1. `SimClock` determinism: identical `(run_id, seed, parquet_slice)` yields bit-identical order IDs, fill prices, and ending `Decimal` equity.
  2. Zero same-tick lookahead: order emitted on tick $T_k$ with `latency_ms=180` never fills on tick $T_k$ or any tick `< T_k + 180 ms`.
  3. Cancel-race accuracy: tick in $[t_c, t_c + \Delta t)$ fills resting limit order prior to pending cancel execution.
  4. Lower-circuit lock refusal: `SELL` stop-loss submitted when `bids == []` / `ltp <= lower_circuit_limit` stays `OPEN` (unfilled) until liquidity returns.
  5. Tick-size quantization: ₹2,685.55 `RELIANCE` order snaps to `₹0.10` grid (`Decimal("2685.50")` / `Decimal("2685.60")`), never `0.05`.
  6. Exact Zerodha fee parity: automated test vectors asserting `₹26.57` (₹25k MIS), `₹82.68` (₹1L MIS), `₹70.96` (₹25k overnight CNC), `₹237.82` (₹1L overnight CNC), and `₹0` DP fee on same-day `CNC` round-trips.
