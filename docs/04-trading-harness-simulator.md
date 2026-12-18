# 04 — Unified Trading Harness & Late-2026 NSE Execution Simulator

> **Document Suite**: [Documentation Hub](./README.md) · **Related**: [01 — Market Microstructure & SEBI](./01-market-microstructure-kite-sebi.md) · [02 — Forecasting, Strategy-Training & Validation](./02-training-algorithm-prism-qd.md) · [03 — Multi-Model Architecture (Future)](./03-multi-model-architecture.md) · [05 — Risk Engine & Capital Preservation](./05-risk-engine-capital-preservation.md) · [06 — Codebase Audit & Backlog](./06-codebase-audit-and-roadmap.md) · [07 — Operations Runbook](./07-operations-runbook.md) · [08 — Historical Data, Licensing & TCO](./08-historical-data-licensing-and-tco.md) · [09 — Database Schema & ADRs](./09-database-schema-and-adr.md)
>
> **Scope & Status**: Architectural and engineering specification for the unified event-driven trading harness (`app/harness/`) and late-2026 NSE/Zerodha execution simulator (`app/sim/`). Live broker execution (`app/execution/broker_kite.py`) is separated from `app/sim/`. All target modules shown in backticks are Phase 1–5 blueprint deliverables; links to `../app/*`, `../scripts/*`, `../storage/*`, and `../tests/*` reference verified files in the Day-1 baseline.

---

## 1. Design Goal: One Deterministic Engine Across Research, Arena, Shadow, and Live

Most algorithmic trading failures originate in **train/serve skew**: a vectorized Pandas backtest assumes frictionless fills at bar close, while a live loop reads a different WebSocket schema, uses IEEE-754 floats for tick-size rounding, ignores exchange session phases, or bypasses risk checks during order modification.

To eliminate train/serve skew under **Decision D1** (1× cash-backed long-only NSE Equity Intraday `MIS` targeting `<= 20` trades/day on `5m–30m` horizons across the liquid large-caps in [`app/config.py`](../app/config.py#L15-L28), plus offline `CNC` benchmarking) and **Decision D4** (Unified Deterministic Harness + NSE Simulator), the harness enforces four structural invariants:

1. **Single `Policy` Contract Across Modes 1–4**: Every trading bot implements the exact same pure, zero-I/O `Policy.on_event(...)` interface whether running in Mode 1 (Historical Backtest), Mode 2 (50–500 Bot Evolutionary Arena), Mode 3 (Live-Tick Shadow Paper), or Mode 4 (4-Lock Gated `KiteLiveBroker`).
2. **Non-Bypassable Deterministic Gatekeeping**: Every `OrderIntent` emitted by a `Policy` must pass through the deterministic 10-layer [`RiskGovernor`](./05-risk-engine-capital-preservation.md) and atomic `PortfolioLedger.reserve_for_order()` **before** reaching any `ExecutionBroker`.
3. **Exact `Decimal` / Integer-Paise Monetary Arithmetic**: All prices, tick increments, ledger balances, reservations, fees, taxes, and PnL calculations use `decimal.Decimal` (quantized to `0.0001` INR or integer paise `1 INR = 100 paise`), never IEEE-754 binary `float`. On NSE, a ₹0.10 tick on a ₹2,685.50 share cannot be represented cleanly in binary float (`2685.5 % 0.10 == 0.09999999999990905`), which silently breaks tick validation and ledger reconciliation unless converted at ingestion via `Decimal(str(x))`.
4. **Zero-LLM-on-Tick Determinism**: Neither frontier reasoning models (Tier 1) nor fast intraday models (Tier 2) sit synchronously on the tick path. Semantic overlays arrive asynchronously via TTL-bounded `REGIME_UPDATE` events; replay runs are bit-exact given `(run_id, seed, data_range)`.

---

## 2. Bridging the Day-1 Baseline Without Breaking Existing Tests

The Day-1 codebase passes all 10 unit tests in [`tests/test_market_data.py`](../tests/test_market_data.py) and [`tests/test_storage.py`](../tests/test_storage.py), yet contains several critical couplings that would corrupt backtests or crash live trading if wired naively. The harness resolves every baseline gap additively while preserving 100% backward compatibility with the existing Day-1 API and tests:

| Day-1 Module & Lines | Observed Baseline Coupling / Defect | Non-Breaking Harness Integration Fix |
|---|---|---|
| [`app/state_manager.py`](../app/state_manager.py#L48-L60) | `_status_for_tick()` calls `datetime.now(timezone.utc)` directly, fails with `TypeError` on timezone-naive `KiteTicker` timestamps, and contains a `if dt < now - timedelta(days=7): return "FRESH"` workaround for `2024-01-02` test ticks ([`test_market_data.py`](../tests/test_market_data.py#L20-L43)). | Inject `clock: Callable[[], datetime] \| None = None` on `MarketStateManager.__init__`; normalize naive timestamps to UTC at ingestion; **remove** the 7-day `FRESH` bypass cleanly and update `test_market_state_manager_tracks_latest_tick` in PR-1 to inject `clock=lambda: ts`. |
| [`app/candle_engine.py`](../app/candle_engine.py#L45-L75) | Line 72 executes `candle.volume += tick.volume`, which assumes per-tick volume deltas (asserted by [`test_candle_aggregator_rolls_up_minute_candles`](../tests/test_market_data.py#L46-L73)). Live Kite `volume_traded` is **cumulative daily volume**, inflating 1m–15m volumes by `60×–10,000×`. | Preserve `CandleAggregator` default `volume_mode="delta"` for existing callers/tests; add optional `volume_delta: int \| None = None` on [`Tick`](../app/models.py#L9-L18) and compute per-session `delta = max(0, cum_vol - prev_cum_vol)` (resetting on trading-day rollover) inside the feed normalizer before passing to harness candle builders. |
| [`app/adapters.py`](../app/adapters.py#L74-L130) | `_on_connect()` (`L74-L78`) calls `ws.subscribe(list(self.symbol_names))` passing string symbols instead of integer `instrument_token`s; `normalize_tick()` (`L103-L130`) keeps only `(price, qty)` in `depth`, discarding `orders` counts, `average_traded_price`, `ohlc`, `buy_quantity`/`sell_quantity`, and circuit limits. | Fix `_on_connect()` to resolve integer tokens and invoke `ws.set_mode(ws.MODE_FULL, tokens)`; extend [`Tick`](../app/models.py#L9-L18) and [`MarketState`](../app/models.py#L21-L31) with optional defaulted fields (`depth_orders: dict[str, list[int]] \| None = None`, `vwap`, `ohlc`, `upper_circuit_limit`, `lower_circuit_limit`, `total_buy_qty`, `total_sell_qty`, `volume_delta`) so existing tests stay green. |
| [`app/service.py`](../app/service.py#L13-L37) & [`app/main.py`](../app/main.py#L15-L109) | `MarketDataService` exists in `app/service.py` but is unused in `app/main.py`; `POST /tick` runs synchronous `PostgresCandleStore.save_candle()` per tick. | Wire `MarketDataService` as the shared ingress pipeline for live/shadow ticks, decoupling WebSocket ingestion from async/batched DB sinks and routing ticks cleanly into `FeatureEngine`. |
| [`app/storage.py`](../app/storage.py#L56-L142) | `PostgresCandleStore` opens and closes a brand-new TCP + auth Postgres connection per `save_candle()` call, and [`test_storage.py`](../tests/test_storage.py#L59-L85) monkeypatches `app.storage.psycopg.connect`. | Keep `PostgresCandleStore` intact so monkeypatched tests stay green; add pooled `PostgresHarnessStore` (`psycopg_pool.ConnectionPool` + `COPY` / `executemany`) in `app/storage.py` for all harness telemetry. |
| [`scripts/backfill.py`](../scripts/backfill.py#L11-L34) | Generates 10 synthetic `2024-01-02` ticks in memory and prints to stdout. | Retain `build_sample_history()` for smoke checks; implement licensed vendor CSV/Parquet importer + `<= 3 req/s` Kite session helper and daily `08:30 IST` `/instruments` sync (Section 6). |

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
from uuid import UUID
from pydantic import BaseModel, Field, model_validator

from app.models import Candle, MarketState, Tick

RegimeState = Literal[
    "TREND_LOWVOL", "TREND_HIGHVOL",
    "MEANREV_LOWVOL", "MEANREV_HIGHVOL",
    "CHOP_FLAT", "SHOCK_EVENT",
]

SessionPhase = Literal[
    "HOLIDAY_WEEKEND",
    "CLOSED_PRE",
    "PRE_OPEN_ALL",        # 09:00–09:05 IST (MKT + LMT; bot observes only)
    "PRE_OPEN_LIMIT",      # 09:05–09:10 IST (LMT only; random close 09:08–09:10)
    "PRE_OPEN_MATCH_BUF",  # 09:10–09:15 IST (equilibrium match + buffer; no orders)
    "CONTINUOUS_ACTIVE",   # 09:15–15:05 IST (entries + exits allowed)
    "NO_NEW_MIS",          # 15:05–15:15 IST (block new MIS; exits & CNC allowed)
    "MIS_FORCE_SQUAREOFF", # 15:15–15:25 IST (bot cancels MIS SL & flattens before 15:25 RMS)
    "CONTINUOUS_CNC_ONLY", # 15:25–15:30 IST (Zerodha MIS auto-squareoff at 15:25)
    "CLOSING_AUCTION_CAS", # 15:30–15:40 IST (match 15:40–15:45; F&O cash stocks eff. Dec 7, 2026)
    "HALTED_FROZEN",       # MWCB / exchange halt
    "CLOSED_POST",         # 15:45–24:00 IST (settlement, EOD cleanup)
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
    no_new_mis_ist: str = "15:05:00"          # "14:55:00" for Aug 3–Dec 4, 2026 F&O replay
    mis_force_squareoff_ist: str = "15:15:00" # "15:05:00" for Aug 3–Dec 4, 2026 F&O replay
    cas_window_end_ist: str = "15:40:00"      # "15:35:00" for Aug 3–Dec 4, 2026 F&O replay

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
    symbol: str                           # Per-symbol feed health (decoupled from exchange-wide SessionPhase)
    status: Literal["FRESH", "STALE", "DISCONNECTED"]
    tick_age_seconds: float
    dropped_packets: int
    ts: datetime

@dataclass(frozen=True)
class RegimeSnapshot:
    regime: RegimeState
    confidence: float
    vol_zscore: float
    veto_active: bool
    risk_scale: float                     # [0.0, 1.0]; Tier-2 optional veto defaults to local quant guards on expiry
    valid_until: datetime

@dataclass(frozen=True)
class DecimalCandle:
    """Decimal-converted closed bar used internally by FeatureEngine and SimulatedBroker."""
    symbol: str
    instrument_token: int
    timeframe: str
    ts: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: int
    price_basis: Literal["RAW", "ADJUSTED"] = "ADJUSTED"

@dataclass(frozen=True)
class DecimalMarketState:
    """Decimal-converted MarketState boundary (Decimal(str(x)) conversion from Day-1 float models)."""
    symbol: str
    instrument_token: int
    ltp: Decimal
    bid: Decimal
    ask: Decimal
    spread: Decimal
    volume: int
    market_data_status: Literal["FRESH", "STALE", "DISCONNECTED"]
    upper_circuit_limit: Decimal | None = None
    lower_circuit_limit: Decimal | None = None
    ts: datetime | None = None

@dataclass(frozen=True)
class MarketEvent:
    kind: Literal[
        "TICK", "BAR_CLOSE", "SESSION_PHASE",
        "CIRCUIT", "FEED_HEALTH", "REGIME_UPDATE",
    ]
    ts: datetime                          # Timezone-aware UTC timestamp
    symbol: str | None
    payload: (
        Tick | DecimalCandle | SessionState | CircuitUpdate | FeedHealth | RegimeSnapshot
    )
```

### 3.2 Shared Feature, Canonical `StrategyGenome` DSL, Order & Ledger Contracts

```python
@dataclass(frozen=True)
class FeatureSnapshot:
    """Immutable PIT feature vector computed ONCE per event. v1_ohlcv (MVP) leaves L2 fields None."""
    feature_schema: Literal["v1_ohlcv", "v2_ohlcv_l2"]
    ts: datetime
    symbol: str
    ltp: Decimal
    bid: Decimal
    ask: Decimal
    spread_bps: Decimal
    median_spread_bps: Decimal
    tick_size: Decimal
    bars_ready: dict[str, DecimalCandle]  # Latest closed 1m / 5m / 15m Decimal bars
    atr_14: dict[str, Decimal]            # Rolling ATR per timeframe
    sigma_ann: float                      # Annualized symbol volatility for Layer-6 parity sizing
    realized_vol_30m: float
    vol_zscore: float
    vwap_intraday: Decimal
    vwap_zscore: float
    rsi_norm: float
    rel_vol: float
    # Tier-B L2 fields (populated ONLY when feature_schema == "v2_ohlcv_l2" in Stage 2)
    obi_1: float | None = None
    obi_5: float | None = None
    ofi_delta: float | None = None
    micro_price: Decimal | None = None
    depth_liq_5bps_inr: Decimal | None = None
    depth_liq_10bps_inr: Decimal | None = None
    depth_liq_25bps_inr: Decimal | None = None
    meta_prob_up: float | None = None     # Optional Loop-1 calibrated q_t

class ASTNode(BaseModel, frozen=True):
    """Bounded zero-eval() signal AST (max depth <= 3, whitelist ops only)."""
    op: Literal["gt", "lt", "gte", "lte", "and", "or", "add", "sub", "mul", "feature", "const"]
    feature: Literal["vwap_zscore", "atr_ratio", "rsi_norm", "rel_vol", "orb_z", "ema_diff", "ofi_z", "microprice_drift"] | None = None
    value: float | None = None
    left: "ASTNode | None" = None
    right: "ASTNode | None" = None

class NicheTarget(BaseModel, frozen=True):
    regime: RegimeState
    horizon_class: Literal["MIS_5M", "MIS_15M", "CNC_SWING"]
    turnover_bin: Literal["LOW", "MEDIUM", "HIGH"]

class ExecutionParams(BaseModel, frozen=True):
    order_style: Literal["PASSIVE_LIMIT_MICRO", "JOIN_BBO", "IOC_MARKETABLE"] = "JOIN_BBO"
    limit_offset_ticks: int = Field(default=0, ge=-3, le=5)
    ttl_ms: int = Field(default=30_000, ge=1_000, le=300_000)
    marketable_collar_bps: int = Field(default=25, ge=5, le=100)

class RegimeFilter(BaseModel, frozen=True):
    allowed_regimes: tuple[RegimeState, ...] = ("TREND_LOWVOL", "MEANREV_LOWVOL")
    min_confidence: float = Field(default=0.65, ge=0.50, le=0.99)

class SoftRiskParams(BaseModel, frozen=True):
    """Genomes can ONLY tighten HardRiskLimits, never widen them."""
    min_edge_to_cost_ratio: float = Field(default=3.0, ge=2.5, le=6.0)
    sl_atr_mult: float = Field(default=1.5, ge=0.75, le=2.5)
    tp_atr_mult: float = Field(default=2.5, ge=1.25, le=4.5)
    breakeven_lock_r: float = Field(default=0.5, ge=0.5, le=1.5)
    max_hold_bars: int = Field(default=12, ge=3, le=45)
    max_trades_per_day: int = Field(default=15, ge=1, le=25)
    cooldown_bars: int = Field(default=3, ge=2, le=20)

class StrategyGenome(BaseModel, frozen=True):
    """CANONICAL SSOT StrategyGenome (<= 10 free numeric genes, AST depth <= 3)."""
    genome_id: UUID
    name: str
    generation: int = Field(ge=0)
    parent_ids: tuple[UUID, ...] = ()
    creation_mode: Literal["seed", "llm_explore", "llm_crossover", "cma_mae_refine"] = "seed"
    compiled_policy_version: str
    threshold_profile_id: str | None = None  # Bound to pinned Tier-2 model in Stage 2
    niche_target: NicheTarget
    product: Literal["MIS", "CNC"] = "MIS"   # Long-only 1x cash-backed (D1)
    symbols: tuple[str, ...]
    primary_family: Literal[
        "vwap_reversion",
        "orb_breakout",
        "ofi_momentum",                      # Stage 2 Tier-B only
        "ema_pullback",
        "vol_compression_break",
        "cash_only",                         # Hard-coded CASH_ONLY sentinel baseline
    ]
    feature_weights: dict[str, float]        # L1-normalized, max 5 stationary features
    signal_ast: ASTNode | None = None        # Optional compiled AST (depth <= 3)
    entry_threshold: float = Field(default=1.0, ge=0.5, le=3.0)
    meta_prob_min: float = Field(default=0.55, ge=0.52, le=0.80)
    execution_params: ExecutionParams = ExecutionParams()
    regime_filter: RegimeFilter = RegimeFilter()
    risk_overrides: SoftRiskParams = SoftRiskParams()
    regime_veto_rubric: str = ""             # Stage 2 Tier-2 semantic veto rubric only

    @model_validator(mode="after")
    def _validate_complexity(self) -> "StrategyGenome":
        if len(self.feature_weights) > 5:
            raise ValueError("feature_weights supports max 5 features")
        return self

@dataclass(frozen=True)
class OrderIntent:
    bot_id: str
    genome_id: UUID
    symbol: str
    instrument_token: int
    product: Literal["MIS", "CNC"]
    side: Literal["BUY", "SELL"]
    order_type: Literal["LIMIT", "SL_LMT", "MARKET_COLLAR"]
    tif: Literal["DAY", "IOC"]
    qty: int
    limit_price: Decimal | None
    trigger_price: Decimal | None
    stop_loss_price: Decimal | None       # Mandatory on all entry intents
    take_profit_price: Decimal | None
    expected_edge_bps: Decimal            # Rule-based ATR/target edge in MVP, or meta-labeler EV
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
    order_id: UUID
    client_order_tag: str                 # Deterministic <= 20-char Kite tag for crash WAL
    intent: OrderIntent
    approved_qty: int
    collared_limit_price: Decimal
    trigger_price: Decimal | None
    stop_loss_price: Decimal | None
    reserved_cash: Decimal
    market_protection_pct: int | None     # -1 (auto) or 1..100 for kiteconnect >= 5.1.0
    algo_id: str

@dataclass(frozen=True)
class RiskDecision:
    status: Literal["APPROVED", "CLIPPED", "REJECTED", "FLATTEN_ALL", "HALT"]
    rule_code: str
    reason: str
    approved_order: ApprovedOrder | None = None
    detail: dict[str, str | float | int | bool | Decimal] = field(default_factory=dict)

@dataclass(frozen=True)
class RiskAction:
    """Autonomous stop/flatten/halt action emitted by RiskGovernor.on_market_event()."""
    action: Literal["MODIFY_STOP", "CANCEL_AND_FLATTEN", "HALT_SESSION", "HARD_HALT"]
    rule_code: str
    symbol: str | None
    order_id: UUID | None = None
    new_stop_price: Decimal | None = None
    reason: str = ""

@dataclass(frozen=True)
class BrokerAck:
    broker_order_id: str
    order_id: UUID
    accepted: bool
    status: Literal["PENDING_SUBMIT", "PENDING_LATENCY", "OPEN", "CANCEL_PENDING", "REJECTED", "CANCELLED"]
    ack_ts: datetime
    reject_reason: str | None = None

@dataclass(frozen=True)
class OrderUpdate:
    broker_order_id: str
    order_id: UUID
    status: Literal["OPEN", "PARTIAL", "CANCEL_PENDING", "FILLED", "CANCELLED", "REJECTED"]
    filled_qty: int
    remaining_qty: int
    avg_price: Decimal
    ts: datetime
    reject_reason: str | None = None

@dataclass(frozen=True)
class FillEvent:
    fill_id: UUID
    order_id: UUID
    broker_order_id: str
    broker_trade_id: str | None           # Unique exchange trade ID for postback deduplication
    run_id: UUID
    portfolio_id: UUID
    genome_id: UUID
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
class PositionState:
    symbol: str
    product: Literal["MIS", "CNC"]
    qty: int
    avg_entry_price: Decimal
    stop_loss_price: Decimal | None
    take_profit_price: Decimal | None
    peak_price: Decimal
    breakeven_locked: bool
    opened_ts: datetime
    opened_bar_idx: int

@dataclass(frozen=True)
class PortfolioView:
    """Read-only point-in-time snapshot passed to Policy and RiskGovernor."""
    run_id: UUID
    portfolio_id: UUID
    bot_id: str
    genome_id: UUID
    cash: Decimal
    reserved_cash: Decimal
    equity: Decimal
    day_start_equity: Decimal
    hwm: Decimal
    cppi_floor: Decimal
    positions: dict[str, PositionState]   # symbol -> durable PositionState
    open_order_ids: tuple[UUID, ...]
    trades_today: int
    consecutive_losses: int
    realized_pnl_today: Decimal
    unrealized_pnl: Decimal
    size_multiplier: Decimal
    risk_state: Literal["ACTIVE", "COOLDOWN", "DAILY_HALT", "HARD_HALT"]
    cooldown_until: datetime | None

@dataclass(frozen=True)
class RoundTripTradeRecord:
    """Completed round-trip trade stored in Postgres roundtrip_trades."""
    trade_id: UUID
    run_id: UUID
    portfolio_id: UUID
    genome_id: UUID
    entry_order_id: UUID
    exit_order_id: UUID
    symbol: str
    product: Literal["MIS", "CNC"]
    qty: int
    entry_price: Decimal
    exit_price: Decimal
    gross_pnl: Decimal
    total_cost: Decimal
    net_pnl: Decimal
    regime: RegimeState
    tax_bucket: Literal["SPECULATIVE_INTRADAY", "STCG_CNC", "LTCG_CNC"]
    exit_reason: str
    opened_ts: datetime
    closed_ts: datetime

@dataclass(frozen=True)
class BrokerAccountSnapshot:
    ts: datetime
    available_cash: Decimal
    positions: dict[str, int]             # symbol -> net intraday qty
    holdings: dict[str, int]              # symbol -> demat + t1_quantity (for CNC checks)
    open_order_ids: tuple[str, ...]
```

### 3.3 Core Service Protocols

```python
class Clock(Protocol):
    def now(self) -> datetime: ...        # UTC; SimClock advances per MarketEvent; WallClock = UTC now

class DataFeed(Protocol):
    def iter_events(self) -> Iterator[MarketEvent]: ...

class FeatureEngine(Protocol):
    """Single shared stateful ring-buffer computer per run (OHLCV v1 in Phase 2; L2 v2 in Stage 2)."""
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

class CostModel(Protocol):
    rounding_mode: Literal["exact", "contract_note"]
    def estimate_leg(self, symbol: str, product: Literal["MIS", "CNC"], side: Literal["BUY", "SELL"], qty: int, price: Decimal) -> dict[str, Decimal]: ...
    def estimate_roundtrip(self, symbol: str, product: Literal["MIS", "CNC"], qty: int, price: Decimal, is_same_day_cnc: bool = False) -> RoundTripCostEstimate: ...
    def reconcile_same_day_cnc(self, buy_fees: dict[str, Decimal], sell_qty: int, sell_price: Decimal) -> dict[str, Decimal]: ...

class RiskGovernor(Protocol):
    """DETERMINISTIC NON-BYPASSABLE GATE below all strategies/LLMs and above ExecutionBroker."""
    def evaluate(
        self,
        intent: OrderIntent,
        market: DecimalMarketState,
        features: FeatureSnapshot,
        session: SessionState,
        regime: RegimeSnapshot | None,
        portfolio: PortfolioView,
        cost_est: RoundTripCostEstimate,
        genome_limits: SoftRiskParams,
        q_t: float | None = None,
    ) -> RiskDecision: ...

    def on_market_event(
        self,
        event: MarketEvent,
        features: FeatureSnapshot,
        market: DecimalMarketState,
        session: SessionState,
        portfolio: PortfolioView,
    ) -> list[RiskAction]: ...

class PortfolioLedger(Protocol):
    """Strict double-entry cash + reserved_cash + durable positions + fees + HWM. Isolated per bot_id."""
    def reserve_for_order(self, order_id: UUID, cash_needed: Decimal) -> bool: ...
    def adjust_reservation_on_partial_fill(self, order_id: UUID, fill: FillEvent) -> None: ...
    def release_reservation(self, order_id: UUID) -> None: ...
    def apply_fill(self, fill: FillEvent) -> RoundTripTradeRecord | None: ...
    def mark_to_market(self, prices: dict[str, Decimal], ts: datetime) -> EquitySnapshot: ...

class ExecutionBroker(Protocol):
    """Implemented identically by SimulatedBroker (Modes 1–3) and KiteLiveBroker (Mode 4)."""
    def submit(self, order: ApprovedOrder) -> BrokerAck: ...
    def cancel(self, broker_order_id: str) -> BrokerAck: ...
    def modify(self, broker_order_id: str, new_price: Decimal, new_qty: int) -> BrokerAck: ...
    def on_market_event(self, event: MarketEvent) -> list[OrderUpdate | FillEvent]: ...
    def reconcile(self) -> BrokerAccountSnapshot: ...

class TelemetryStore(Protocol):
    """Buffered batch sink -> Postgres (durable) + Redis (hot state)."""
    def record_order(self, order: ApprovedOrder | OrderUpdate, run_id: UUID, portfolio_id: UUID) -> None: ...
    def record_fill(self, fill: FillEvent) -> None: ...
    def record_roundtrip_trade(self, trade: RoundTripTradeRecord) -> None: ...
    def record_risk_event(self, run_id: UUID, portfolio_id: UUID | None, genome_id: UUID | None, symbol: str | None, severity: str, decision: RiskDecision, ts: datetime) -> None: ...
    def record_daily_pnl(self, run_id: UUID, portfolio_id: UUID, genome_id: UUID, snapshot: EquitySnapshot, session_date: str, stats: dict) -> None: ...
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
    BROKER -->|"FillEvent / OrderUpdate"| APPLY["PortfolioLedger.apply_fill() -> fills & roundtrip_trades"]
    APPLY --> TELEM["TelemetryStore (Postgres COPY + Redis)"]
```

### 3.5 Crash-Safe Order State Machine, WAL & Cancel-Before-Flatten OCO Invariants

Every live and simulated order follows a crash-safe lifecycle preventing duplicate submission, postback double-counting, and net-short flips:

1. **Write-Ahead `PENDING_SUBMIT` + Kite `tag`:** Before calling `kite.place_order()`, `SimulatedBroker` / `KiteLiveBroker` (`app/execution/broker_kite.py`) persists a `simulated_orders` row with `status="PENDING_SUBMIT"` and deterministic `client_order_tag` (`<= 20` chars). On restart or `ReadTimeout`, reconciliation matches `kite.orders()` by `tag` before retrying.
2. **Exchange-Trade-ID & Monotonic Delta Fill Deduplication:** `fills` enforces a partial unique index on `(order_id, broker_trade_id)` and computes `delta_filled = max(0, update.filled_qty - order.filled_qty)` so duplicate `on_order_update` postbacks never double-apply to `PortfolioLedger`.
3. **Partial-Fill `SL_LMT` & Reservation Adjustment:** Protective `SL_LMT` exits attach strictly to `confirmed_filled_qty` (monotonically modified upward as partial fills settle), while `PortfolioLedger.adjust_reservation_on_partial_fill()` releases excess reserved cash on partial fills/cancels.
4. **Cancel-Before-Flatten OCO Barrier:** Before any Take-Profit, `-1.0%` daily kill-switch, or `15:15 IST` force-flatten submits a `SELL` order, the order manager transitions the resting `SL_LMT` to `CANCEL_PENDING`, cancels it, and awaits `CANCELLED` acknowledgement (or reconciles its fill) before dispatching the flatten `SELL`—eliminating simultaneous double-sell net-short flips.
5. **Kite Order-Type Mapping (`kiteconnect >= 5.2.2`):** `"LIMIT" -> ORDER_TYPE_LIMIT`, `"SL_LMT" -> ORDER_TYPE_SL`, `"MARKET_COLLAR" -> ORDER_TYPE_MARKET` with explicit `market_protection=-1` (auto) or `1..100` (`NSE/MSD/67753` compliance).

---

## 4. Operating Modes (Modes 1–4) & Concurrency Architecture

| Mode | Feed Source | ExecutionBroker | Concurrency & Compute Pattern | Determinism & Persistence Strategy |
|---|---|---|---|---|
| **1. Historical Replay Backtest** | Licensed 5+ yr OHLCV bars (`corporate_actions` + `universe_membership`) | `SimulatedBroker` (seeded RNG) | **Stage 1 MVP:** Single-process deterministic event-driven replay (`RAW` prices for tick/fill math, `ADJUSTED` series for indicators). **Stage 2:** Optional 2-stage coarse filter + Arena. | Deterministic `SimClock`; `seed = sha256(run_id, genome_id, date)`. Full audit rows flushed via Postgres `COPY`. |
| **2. Multi-Bot Evolutionary Arena** *(Stage 2 `ADR-008`)* | Single shared `ArenaBusFeed` | `50–500` isolated `SimulatedBroker` + `PortfolioLedger` + `RiskGovernor` | **Shared-Feature Fan-Out:** `1` `FeatureEngine` computes once -> `ProcessPoolExecutor` over read-only `mmap` NumPy/Arrow arrays (run on developer/ephemeral compute, never live VPS). | Zero Postgres writes on tick path; ring buffers flush `daily_pnl` & `generation_lineage`. |
| **3. Live-Tick Shadow Validation** | Live `KiteTicker` (`MODE_FULL`, 184B) via [`MarketDataService`](../app/service.py) | `SimulatedBroker` (live 5-level depth sweep + latency heap + exact 2026 NSE fees) | Runs `5–15` (MVP) or up to `24` (Stage 2) candidates + `CASH_ONLY` on real-time NSE ticks + EOD **Replay-vs-Shadow Drift Monitor**. | Persists `simulated_orders`, `fills`, `roundtrip_trades`, `risk_events`, `daily_pnl` to Postgres + Redis. **Raw Kite ticks stay in ephemeral session memory and purge at EOD (`ADR-003`).** |
| **4. Live Capital Execution** | Live `KiteTicker` (`MODE_FULL`) + WS Order Postbacks | `KiteLiveBroker` (`app/execution/broker_kite.py`, **HARD-DISABLED BY DEFAULT**) | Single promoted champion (or capped Stage-2 ensemble). Continuous **Dual-View Broker Reconciliation** every `15s` + postbacks. | **4-Lock Gate** + `3–5s` grace window + `kite.trades()` self-heal before **Divergence `HARD_HALT`**. |

### 4.1 Why the 2-Stage Funnel + Shared `mmap` Arena Avoids Bottlenecks *(Stage 2)*

- **Pure Vectorized Alone Is Unsafe**: Vectorized NumPy cannot accurately simulate FIFO passive queue positions, cancel races during `180 ms` REST RTT, intra-bar SL-before-TP path dependency, ratcheting exposure caps, or `+0.5R` breakeven locks.
- **Pure Event-Driven Over 10,000 Genomes Is Too Slow**: Recomputing rolling VWAP/ATR/OBI 10,000 times inside Python loops wastes CPU.
- **Resolution**: Vectorized coarse filters eliminate unviable parameter vectors while recording every trial into Postgres `generation_lineage` (`N_eff`), while event-driven `Arena` computes `FeatureSnapshot` once into read-only `mmap` arrays (`ADR-008`).

### 4.2 Ephemeral Live `MODE_FULL` Session Buffer Schema (`ADR-003`)

Because Kite Connect terms restrict permanent local historical market databases (`08` §2.1), Mode 3 live `MODE_FULL` packet buffers reside strictly in **ephemeral in-memory / `/tmp` session storage** and purge automatically at `15:50 IST` after EOD slippage/parity summary calculation. Ephemeral session buffers record:
- `exchange_ts_utc`, `recv_ts_utc`, `instrument_token`, `symbol`
- `ltp`, `last_traded_quantity`, `cum_volume_traded`, `volume_delta`, `avg_traded_price`
- `total_buy_qty`, `total_sell_qty`, `lower_circuit_limit`, `upper_circuit_limit`
- `bid_px_1..5`, `bid_qty_1..5`, `bid_orders_1..5`, `ask_px_1..5`, `ask_qty_1..5`, `ask_orders_1..5`

Any future permanent historical L2 research dataset (`Tier-B`) must be sourced from an NSE-authorized vendor under explicit archival licensing (`08` §1.1).

---

## 5. Realistic Late-2026 NSE Execution Simulator (`app/sim/`)

`SimulatedBroker` models every structural friction verified against NSE and Zerodha specifications as of December 2026 ([01 — Market Microstructure, Kite & SEBI](./01-market-microstructure-kite-sebi.md)).

### 5.1 Apr-2025 / Apr-2026 NSE Price-Tiered Tick Quantization (`app/sim/tick_size.py`)

Effective 15 April 2025 (reviewed monthly by NSE and active throughout 2026), NSE equity cash tick sizes depend on the stock's price band—**never hardcode ₹0.05**:

| NSE Share Price Band | Tick Size (`₹`) | Affected Symbols in [`app/config.py`](../app/config.py#L15-L28) (Illustrative 2026 Prices) |
|---|---|---|
| `< ₹250.00` | **₹0.01** | — *(any sub-₹250 additions dynamically synced)* |
| `₹250.00 – ₹1,000.00` | **₹0.05** | `ITC`, `SBIN` *(if `<= ₹1,000` at monthly review)* |
| `> ₹1,000.00 – ₹5,000.00` | **₹0.10** | `RELIANCE`, `HDFCBANK`, `ICICIBANK`, `INFY`, `TCS`, `LT`, `AXISBANK`, `BHARTIARTL` *(8 of 10 defaults)* |
| `> ₹5,000.00 – ₹10,000.00` | **₹0.50** | High-price large-caps *(dynamic sync)* |
| `> ₹10,000.00 – ₹20,000.00` | **₹1.00** | High-price scrips *(dynamic sync)* |
| `> ₹20,000.00` | **₹5.00** | Ultra-high-price scrips *(dynamic sync)* |

**Quantization Rule**:
- `SimulatedBroker` reads the authoritative `tick_size` from the daily `08:30 IST` `/instruments` snapshot (falling back to the price-band lookup only for synthetic tests).
- All order prices quantize in `Decimal`: passive `BUY` orders round **down** (`ROUND_FLOOR`) to the nearest valid tick; passive `SELL` orders round **up** (`ROUND_CEILING`); stop-triggers and marketable collars snap strictly onto the tick grid before submission, rejecting any unquantizable or non-positive price.

### 5.2 Deterministic Latency Injection & Cancel-Race Engine (`PendingActionQueue`)

Retail algorithms hosted in AWS Mumbai (`ap-south-1`) experience ~45–55 ms median Kite order RTT on calm days and 80–350+ ms spikes during expiry/open bursts, plus WebSocket tick relay variance.

```text
Tick T_k arrives at t_k -> Policy emits OrderIntent -> RiskGovernor approves at t_submit = t_k
                                                               |
                                                               v
                       PendingActionQueue (min-heap keyed by (t_effective, seq_id))
                       t_effective = t_submit + delta_t,  delta_t = base_ms + rng.lognormal(...)
                                                               |
     +---------------------------------------------------------+--------------------------+
     v                                                                                    v
Tick T_k itself is NEVER eligible (Zero Lookahead)                        First event with ts >= t_effective pops
                                                                          & executes action (submit/modify/cancel)
```

- **Configurable Profiles (`50–500 ms`)**:
  - `RETAIL_MUMBAI_DEFAULT`: lognormal RTT with **180 ms median**, **80–350 ms** typical P10–P90 range.
  - `FAST_COLOCATED_PROXY`: `50 ms` deterministic floor.
  - `STRESS_VOLATILE`: `500 ms` tail stress profile (used in validation Stage 7).
- **Zero Same-Tick Lookahead**: An order generated on `Tick` $T_k$ is **never** matched against $T_k$; it becomes active only when the heap pops at `event.ts >= t_effective`.
- **Cancel-Race Realism**: If `cancel(broker_order_id)` is issued at $t_c$, the cancel enters `PendingActionQueue` with effective timestamp $t_c + \Delta t$. Any market tick arriving in $[t_c, t_c + \Delta t)$ **can still fill the resting limit order** before the cancel reaches the matching engine—eliminating unrealistic "free cancel" fills.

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
    HOLIDAY_WEEKEND --> CLOSED_PRE : Next trading day 0000 IST
    CLOSED_PRE --> PRE_OPEN_ALL : 0900 IST (MKT and LMT, observe only)
    PRE_OPEN_ALL --> PRE_OPEN_LIMIT : 0905 IST (LMT only, random close 0908-0910)
    PRE_OPEN_LIMIT --> PRE_OPEN_MATCH_BUF : 0910 IST (Eq open 0910-12, buffer 0912-15)
    PRE_OPEN_MATCH_BUF --> CONTINUOUS_ACTIVE : 0915 IST (Normal trading)

    CONTINUOUS_ACTIVE --> HALTED_FROZEN : MWCB or Stock Circuit halt
    HALTED_FROZEN --> CONTINUOUS_ACTIVE : Reopening auction cleared
    HALTED_FROZEN --> CLOSED_POST : 1545 IST (Rest-of-day halt)

    CONTINUOUS_ACTIVE --> NO_NEW_MIS : 1505 IST (Block new MIS, exits and CNC ok)
    NO_NEW_MIS --> MIS_FORCE_SQUAREOFF : 1515 IST (Cancel SL and flatten MIS, 1520 alarm)
    MIS_FORCE_SQUAREOFF --> CONTINUOUS_CNC_ONLY : 1525 IST (Zerodha RMS sq-off ₹59)
    CONTINUOUS_CNC_ONLY --> CLOSING_AUCTION_CAS : 1530 IST (CAS Dec 7 2026 1530-1540)
    CLOSING_AUCTION_CAS --> CLOSED_POST : 1545 IST (EOD settlement and cleanup)
    CLOSED_POST --> [*]
```

**Critical Session & Historical Replay Rules**:
- **Pre-Open Split (Effective Sep 7, 2026)**:
  - `09:00–09:05 IST` (`PRE_OPEN_ALL`): Market and limit orders accepted/modified/cancelled by exchange; bot **observes only** (`0` orders).
  - `09:05–09:10 IST` (`PRE_OPEN_LIMIT`): Limit orders only (`MKT` rejected); random close occurs between `09:08` and `09:10 IST`.
  - `09:10–09:15 IST` (`PRE_OPEN_MATCH_BUF`): `09:10–09:12` equilibrium open price discovery + `09:12–09:15` buffer; **no orders**.
- **MIS Safety Buffers**:
  - `15:05 IST` (`NO_NEW_MIS`): Hard block on all new `MIS` entries; `MIS` exits and `CNC` trades allowed.
  - `15:15 IST` (`MIS_FORCE_SQUAREOFF`): Bot automatically cancels open `MIS` `SL_LMT` orders (OCO barrier) and submits collared marketable-limit exits for all `MIS` positions (`10-minute` cushion before Zerodha's `15:25 IST` RMS auto-square-off that incurs `₹50 + 18% GST = ₹59` per order). Unsquared `MIS` remaining at `15:20 IST` fires a critical alarm and global kill-switch escalation.
- **Closing Auction Session (CAS, Effective Dec 7, 2026)**:
  - Applies to all F&O cash equities (`15:30–15:40 IST` order phases; reference price = `15:15–15:30` VWAP `±3%` band; `15:30–15:31` ref window; `15:31–15:36` MKT+LMT; `15:36–15:38/40` LMT-only with random close; `SL` orders banned; `15:40–15:45` matching/buffer). Bot default: **NO ORDERS** during CAS.
- **Historical Replay Date Guard (Aug 3 – Dec 4, 2026)**: Between August 3 and December 4, 2026, NSE initially piloted CAS at `15:15–15:35 IST`, meaning F&O cash continuous trading ended at `15:15 IST` rather than `15:30 IST`. `SessionFSM` switches `no_new_mis_ist` (`14:55:00`), `mis_force_squareoff_ist` (`15:05:00`), and `cas_window_end_ist` (`15:35:00`) automatically based on `session_date` and overrides from `market_holidays`.
- **Per-Symbol Feed Staleness Decoupled**: `FeedHealth` (`FRESH`/`STALE`/`DISCONNECTED`) is tracked per symbol in `MarketStateManager` and enforced by `RiskGovernor` Layer 2—not conflated with exchange-wide `SessionPhase` so a stale feed during `MIS_FORCE_SQUAREOFF` still allows protective flattening.

### 5.7 Market-Wide Circuit Breakers (MWCB), Price Bands & Feed Freeze

- **Index MWCB (`Nifty 50` / `Sensex` vs. previous close)**:
  - `10%` move: `45m` halt (`< 13:00 IST`), `15m` halt (`13:00–14:30 IST`), no halt (`>= 14:30 IST`), followed by a `15m` reopening call auction.
  - `15%` move: `105m` halt (`< 13:00 IST`), `45m` halt (`13:00–14:00 IST`), rest-of-day halt (`>= 14:00 IST`), `+ 15m` call auction if reopened.
  - `20%` move: immediate rest-of-day halt at any time.
- **Individual Stock Price Bands (`2% / 5% / 10% / 20%` non-F&O; `10%` dynamic cooling-off band for F&O stocks)**:
  - **Upper Circuit Lock** (`asks == []` or `ltp >= upper_circuit_limit`): `BUY` orders cannot fill; `SELL` orders fill against resting UC bids.
  - **Lower Circuit Lock** (`bids == []` or `ltp <= lower_circuit_limit`): **`SELL` orders cannot fill**. `SimulatedBroker` explicitly refuses to execute Stop-Loss sells when a stock is locked at Lower Circuit so backtests penalize circuit-prone exposure rather than assuming unavailable stop protection.
- **Feed Freeze**: Whenever `market_data_status != "FRESH"` (tick age `> stale_threshold_seconds`), `SimulatedBroker` blocks new entry fills and `RiskGovernor` rejects new entry orders.

### 5.8 Pluggable NSE Tax & Cost Engine (`ZerodhaNSECostModel`)

Statutory rate schedules (`MIS`, `CNC`, Futures, Options) are defined once in [01 — Market Microstructure & SEBI (§5)](./01-market-microstructure-kite-sebi.md#5-post-budget-april-1-2026-transaction-costs--mathematical-hft-ruin-proof) as the Single Source of Truth. `ZerodhaNSECostModel` (`app/sim/costs.py`) implements the `CostModel` protocol with two explicit rounding modes (`rounding_mode: Literal["exact", "contract_note"] = "contract_note"`):

| Benchmark Profile | `exact` Mode (Unrounded STT) | `contract_note` Mode (Integer `₹1` STT + `0.01` Line Rounding) | Notes |
|---|---|---|---|
| **`MIS @ ₹25,000`** | **`₹26.57`** (`10.63 bps`) | **`₹26.32`** (`₹6.00` rounded STT; `₹26.33` per-line) | Both assertions tested explicitly |
| **`MIS @ ₹1,00,000`** | **`₹82.68`** (`8.27 bps`) | **`₹82.68`** | Hits `₹20/leg` brokerage cap |
| **`MIS @ ₹5,00,000`** | **`₹224.61`** (`4.49 bps`) | **`₹224.61`** | Approaches `3.55 bps` floor |
| **`CNC @ ₹25,000`** *(overnight, male DP)* | **`₹70.96`** (`28.38 bps`) | **`₹70.97`** | Female primary DP = `₹15.05` (`₹70.67`/`₹70.68`) |
| **`CNC @ ₹1,00,000`** *(overnight, male DP)* | **`₹237.82`** (`23.78 bps`) | **`₹237.82`** | Includes `₹15.34` CDSL DP fee |

**Critical Implementation Rules in `ZerodhaNSECostModel`**:
1. **Same-Day `CNC` Intraday Tax Reclassification (`reconcile_same_day_cnc`)**: When a `CNC` `BUY` leg (which provisionally accrued `0.10%` buy STT + `0.015%` buy stamp) is sold on the same calendar trading day, `reconcile_same_day_cnc()` adjusts the round-trip to intraday statutory rates (`0.025%` sell STT only, `0.003%` buy stamp, `₹0` DP charge, `₹0` delivery brokerage) and credits back the over-reserved buy-leg tax delta to `PortfolioLedger`.
2. **`effective_date` Versioning & `stress_multiplier`**: Fee tables are keyed by `effective_date` (pre- and post-`2026-04-01`), and support `stress_multiplier` (`1.0` for live/shadow parity, **`1.5` and `2.0`** for Mode 1 validation and Promotion Proof checks).

---

## 6. Historical Ingestion, Daily `/instruments` Sync & Optional Synthetic Stress Generator

### 6.1 Licensed Multi-Year Ingestion & Ephemeral Kite Session Pipeline (`scripts/backfill.py`)

Under `ADR-003` ([08 — Historical Data, Licensing & TCO](./08-historical-data-licensing-and-tco.md)), `scripts/backfill.py` separates licensed multi-year research ingestion from Kite live runtime:

- **Primary Multi-Year Research Loader (5+ Years / `>= 1,250` Trading Days)**: Imports licensed vendor OHLCV files (TrueData/GFDL CSV/Parquet) + NSE `corporate_actions` + `universe_membership` into `candles_1m`, `candles_5m`, and `candles_15m` via Postgres `COPY` staging (`ON CONFLICT (instrument_token, timeframe, ts, price_basis) DO UPDATE`), preserving both `RAW` prices (for exact historical tick/qty/fee simulation) and `ADJUSTED` prices (for continuous indicators).
- **Rate-Limited Kite Session Backfill Helper (`<= 3 req/sec`)**: Uses a strict client token bucket (`2.5 req/sec` conservative default) with Kite lookback caps (`1m`: `60d`; `5m`: `100d`; `15m`: `200d`; `60m`: `400d`; `day`: `2,000d`) strictly for short intraday warm-up (`1m`/`5m` rolling buffers during active paid Kite sessions, respecting Kite interval mapping `"minute"->"1m"`, `"5minute"->"5m"`, `"15minute"->"15m"` and IST->UTC conversion).
- **Session Hygiene**: Filters bars outside active continuous trading (`09:15–15:30 IST`, respecting `09:15–15:15 IST` for Aug 3–Dec 4, 2026 F&O cash equities) and skips `market_holidays`.
- **L2 Depth Caveat**: Kite Historical REST returns OHLCV (+ OI) only—never historical 5-level depth. MVP runs exclusively on bar-mode `Tier-A` features until licensed historical L2 data is acquired (`ADR-008`).

### 6.2 Daily `08:30 IST` `/instruments` Master Sync

Every trading morning at `08:30 IST` (after Zerodha's `06:00 IST` daily token reset and `08:00–08:25 IST` exchange master refresh):
- Fetch `GET /instruments` gzip CSV (`10 req/s` endpoint class, 1 call/day).
- Key instruments by `(exchange, tradingsymbol)` rather than raw token alone (protecting against corporate actions / token reassignments).
- Refresh `instrument_token`, authoritative monthly `tick_size`, `lot_size`, `segment`, and CAS eligibility flags in `instruments` and Redis before `09:00 IST` pre-open.

### 6.3 Optional Multi-Regime Synthetic Stress Generator (`app/sim/synthetic.py` — Tail-Test Only)

*Conditional/Optional Stress Tool:* Generates synthetic jump-diffusion and regime-shock paths (`TREND_LOWVOL`, `TREND_HIGHVOL`, `MEANREV_LOWVOL`, `MEANREV_HIGHVOL`, `CHOP_FLAT`, `SHOCK_EVENT`) strictly for Layer-1 Zero-Debt fuzzing and tail-crash stress testing. Every synthetic run is permanently flagged `runs.data_source = 'SYNTHETIC'` in Postgres and **never** counts toward alpha validation or Mode 4 `promotion_proofs`.

---

## 7. Telemetry Mapping & Simulator Verification Checklist

- **PostgreSQL Audit Tables** ([09 — Database Schema & ADRs](./09-database-schema-and-adr.md)): `corporate_actions`, `universe_membership`, `market_holidays`, `runs`, `virtual_portfolios` (DB-enforced `CHECK (cash >= 0)` and `CHECK (equity >= 0)`), `positions`, `simulated_orders`, `fills`, `roundtrip_trades`, `daily_pnl`, `risk_events`, `promotion_proofs`, `canary_state`.
- **Redis Hot Keys**: `session:nse:state`, `harness:run:{run_id}:status`, `harness:arena:{run_id}:leaderboard` (ZSET), `harness:bot:{run_id}:{bot_id}:portfolio`, `harness:regime:latest`.
- **Phase 2 Mandatory Simulator Test Assertions**:
  1. `SimClock` determinism: identical `(run_id, seed, data_slice)` yields bit-identical order IDs, fill prices, and ending `Decimal` equity.
  2. Zero same-tick lookahead: order emitted on tick $T_k$ with `latency_ms=180` never fills on tick $T_k$ or any tick `< T_k + 180 ms`.
  3. Cancel-race & OCO barrier accuracy: tick in $[t_c, t_c + \Delta t)$ fills resting limit order prior to pending cancel; flatten never dispatches while resting `SL_LMT` is uncancelled.
  4. Lower-circuit lock refusal: `SELL` stop-loss submitted when `bids == []` / `ltp <= lower_circuit_limit` stays `OPEN` (unfilled) until liquidity returns.
  5. Tick-size quantization: ₹2,685.55 `RELIANCE` order snaps to `₹0.10` grid (`Decimal("2685.50")` / `Decimal("2685.60")`), never `0.05`.
  6. Exact Zerodha fee parity: automated test vectors verifying both `rounding_mode="exact"` (`₹26.57` @ ₹25k MIS, `₹70.96` @ ₹25k CNC) and `rounding_mode="contract_note"` (`₹26.32` @ ₹25k MIS, `₹70.97` @ ₹25k CNC), `₹82.68` (`₹1L` MIS), `₹237.82` (`₹1L` overnight CNC), and `reconcile_same_day_cnc` `₹0` DP adjustment.
