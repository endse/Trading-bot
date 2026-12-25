from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from typing import Dict, Literal
from uuid import UUID

from app.models import Candle, MarketState, Tick
from app.sim.costs import RoundTripCostEstimate
from app.sim.session_fsm import SessionPhase, SessionState
from app.sim.tick_size import to_decimal
from app.time_utils import ensure_utc

RegimeState = Literal[
    "TREND_LOWVOL",
    "TREND_HIGHVOL",
    "MEANREV_LOWVOL",
    "MEANREV_HIGHVOL",
    "CHOP_FLAT",
    "SHOCK_EVENT",
]

ProductLiteral = Literal["MIS", "CNC"]
SideLiteral = Literal["BUY", "SELL"]
OrderTypeLiteral = Literal["LIMIT", "SL_LMT", "MARKET_COLLAR"]
TifLiteral = Literal["DAY", "IOC"]
FeedStatusLiteral = Literal["FRESH", "STALE", "DISCONNECTED"]
RiskStateLiteral = Literal["ACTIVE", "COOLDOWN", "DAILY_HALT", "HARD_HALT"]
EventKindLiteral = Literal[
    "TICK",
    "BAR_CLOSE",
    "SESSION_PHASE",
    "CIRCUIT",
    "FEED_HEALTH",
    "REGIME_UPDATE",
]


@dataclass(frozen=True)
class CircuitUpdate:
    symbol: str
    instrument_token: int
    lower_circuit_limit: Decimal
    upper_circuit_limit: Decimal
    mwcb_halt_pct: int | None = None
    ts: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    def __post_init__(self) -> None:
        object.__setattr__(self, "symbol", self.symbol.strip().upper())
        object.__setattr__(self, "ts", ensure_utc(self.ts))
        object.__setattr__(self, "lower_circuit_limit", to_decimal(self.lower_circuit_limit))
        object.__setattr__(self, "upper_circuit_limit", to_decimal(self.upper_circuit_limit))
        if self.lower_circuit_limit > self.upper_circuit_limit:
            raise ValueError("lower_circuit_limit cannot exceed upper_circuit_limit")


@dataclass(frozen=True)
class FeedHealth:
    symbol: str
    status: FeedStatusLiteral
    tick_age_seconds: float
    dropped_packets: int
    ts: datetime

    def __post_init__(self) -> None:
        object.__setattr__(self, "symbol", self.symbol.strip().upper())
        object.__setattr__(self, "ts", ensure_utc(self.ts))


@dataclass(frozen=True)
class RegimeSnapshot:
    regime: RegimeState
    confidence: float
    vol_zscore: float
    veto_active: bool
    risk_scale: float
    valid_until: datetime

    def __post_init__(self) -> None:
        object.__setattr__(self, "valid_until", ensure_utc(self.valid_until))
        if not (0.0 <= self.risk_scale <= 1.0):
            raise ValueError(f"risk_scale must be within [0.0, 1.0], got {self.risk_scale}")


@dataclass(frozen=True)
class DecimalCandle:
    """Decimal-converted closed OHLCV bar used internally by FeatureEngine and SimulatedBroker."""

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

    def __post_init__(self) -> None:
        object.__setattr__(self, "symbol", self.symbol.strip().upper())
        object.__setattr__(self, "ts", ensure_utc(self.ts))
        object.__setattr__(self, "open", to_decimal(self.open))
        object.__setattr__(self, "high", to_decimal(self.high))
        object.__setattr__(self, "low", to_decimal(self.low))
        object.__setattr__(self, "close", to_decimal(self.close))
        if self.open <= 0 or self.high <= 0 or self.low <= 0 or self.close <= 0:
            raise ValueError("DecimalCandle OHLC prices must be strictly positive")
        if self.high < self.low:
            raise ValueError(f"DecimalCandle high ({self.high}) < low ({self.low})")
        if self.volume < 0:
            raise ValueError(f"DecimalCandle volume must be non-negative, got {self.volume}")

    @classmethod
    def from_candle(cls, candle: Candle) -> "DecimalCandle":
        return cls(
            symbol=candle.symbol,
            instrument_token=candle.instrument_token,
            timeframe=candle.timeframe,
            ts=ensure_utc(candle.ts),
            open=to_decimal(candle.open),
            high=to_decimal(candle.high),
            low=to_decimal(candle.low),
            close=to_decimal(candle.close),
            volume=candle.volume,
            price_basis=candle.price_basis,
        )


@dataclass(frozen=True)
class DecimalMarketState:
    """Decimal-converted MarketState boundary eliminating IEEE-754 float drift."""

    symbol: str
    instrument_token: int
    ltp: Decimal
    bid: Decimal
    ask: Decimal
    spread: Decimal
    volume: int
    market_data_status: FeedStatusLiteral
    upper_circuit_limit: Decimal | None = None
    lower_circuit_limit: Decimal | None = None
    ts: datetime | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "symbol", self.symbol.strip().upper())
        object.__setattr__(self, "ltp", to_decimal(self.ltp))
        object.__setattr__(self, "bid", to_decimal(self.bid))
        object.__setattr__(self, "ask", to_decimal(self.ask))
        object.__setattr__(self, "spread", to_decimal(self.spread))
        if self.upper_circuit_limit is not None:
            object.__setattr__(self, "upper_circuit_limit", to_decimal(self.upper_circuit_limit))
        if self.lower_circuit_limit is not None:
            object.__setattr__(self, "lower_circuit_limit", to_decimal(self.lower_circuit_limit))
        if self.ts is not None:
            object.__setattr__(self, "ts", ensure_utc(self.ts))

    @classmethod
    def from_market_state(cls, state: MarketState) -> "DecimalMarketState":
        status: FeedStatusLiteral = (
            state.market_data_status
            if state.market_data_status in {"FRESH", "STALE", "DISCONNECTED"}
            else "DISCONNECTED"
        )
        return cls(
            symbol=state.symbol,
            instrument_token=state.instrument_token,
            ltp=to_decimal(state.ltp),
            bid=to_decimal(state.bid),
            ask=to_decimal(state.ask),
            spread=to_decimal(state.spread),
            volume=state.volume,
            market_data_status=status,
            upper_circuit_limit=to_decimal(state.upper_circuit) if state.upper_circuit is not None else None,
            lower_circuit_limit=to_decimal(state.lower_circuit) if state.lower_circuit is not None else None,
            ts=ensure_utc(state.timestamp) if state.timestamp is not None else None,
        )


EventPayload = Tick | DecimalCandle | SessionState | CircuitUpdate | FeedHealth | RegimeSnapshot


@dataclass(frozen=True)
class MarketEvent:
    kind: EventKindLiteral
    ts: datetime
    symbol: str | None
    payload: EventPayload

    def __post_init__(self) -> None:
        object.__setattr__(self, "ts", ensure_utc(self.ts))
        if self.symbol is not None:
            object.__setattr__(self, "symbol", self.symbol.strip().upper())


@dataclass(frozen=True)
class FeatureSnapshot:
    """Immutable point-in-time feature vector computed once per event."""

    feature_schema: Literal["v1_ohlcv", "v2_ohlcv_l2"]
    ts: datetime
    symbol: str
    ltp: Decimal
    bid: Decimal
    ask: Decimal
    spread_bps: Decimal
    median_spread_bps: Decimal
    tick_size: Decimal
    bars_ready: Dict[str, DecimalCandle]
    atr_14: Dict[str, Decimal]
    sigma_ann: float
    realized_vol_30m: float
    vol_zscore: float
    vwap_intraday: Decimal
    vwap_zscore: float
    rsi_norm: float
    rel_vol: float
    # Tier-B L2 fields remain None in Stage 1 v1_ohlcv MVP
    obi_1: float | None = None
    obi_5: float | None = None
    ofi_delta: float | None = None
    micro_price: Decimal | None = None
    depth_liq_5bps_inr: Decimal | None = None
    depth_liq_10bps_inr: Decimal | None = None
    depth_liq_25bps_inr: Decimal | None = None
    meta_prob_up: float | None = None
    # Stage 2 PR-8a causal NSE covariates (defaulted for full v1_ohlcv backward compat)
    ist_session_sin: float = 0.0
    ist_session_cos: float = 0.0
    session_window_code: int = 0
    parkinson_vol_30m: float = 0.0
    india_vix_zscore: float | None = None
    nifty_rel_strength_bps: float | None = None
    usdinr_ret_bps: float | None = None


@dataclass(frozen=True)
class OrderIntent:
    bot_id: str
    genome_id: UUID
    symbol: str
    instrument_token: int
    product: ProductLiteral
    side: SideLiteral
    order_type: OrderTypeLiteral
    tif: TifLiteral
    qty: int
    limit_price: Decimal | None
    trigger_price: Decimal | None
    stop_loss_price: Decimal | None
    take_profit_price: Decimal | None
    expected_edge_bps: Decimal
    reason: str
    ts: datetime

    def __post_init__(self) -> None:
        object.__setattr__(self, "symbol", self.symbol.strip().upper())
        object.__setattr__(self, "ts", ensure_utc(self.ts))
        if self.qty <= 0:
            raise ValueError(f"OrderIntent qty must be positive, got {self.qty}")


@dataclass(frozen=True)
class ApprovedOrder:
    order_id: UUID
    client_order_tag: str
    intent: OrderIntent
    approved_qty: int
    collared_limit_price: Decimal
    trigger_price: Decimal | None
    stop_loss_price: Decimal | None
    reserved_cash: Decimal
    market_protection_pct: int | None
    algo_id: str

    def __post_init__(self) -> None:
        if len(self.client_order_tag) > 20:
            raise ValueError(f"client_order_tag exceeds Kite 20-char cap: {self.client_order_tag!r}")
        if self.approved_qty <= 0:
            raise ValueError(f"approved_qty must be positive, got {self.approved_qty}")


@dataclass(frozen=True)
class RiskDecision:
    status: Literal["APPROVED", "CLIPPED", "REJECTED", "FLATTEN_ALL", "HALT"]
    rule_code: str
    reason: str
    approved_order: ApprovedOrder | None = None
    detail: Dict[str, str | float | int | bool | Decimal] = field(default_factory=dict)


@dataclass(frozen=True)
class RiskAction:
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
    broker_trade_id: str | None
    run_id: UUID
    portfolio_id: UUID
    genome_id: UUID
    bot_id: str
    symbol: str
    product: ProductLiteral
    side: SideLiteral
    qty: int
    fill_price: Decimal
    ref_mid_price: Decimal
    slippage_bps: Decimal
    fees_breakdown: Dict[str, Decimal]
    total_fee: Decimal
    ts: datetime

    def __post_init__(self) -> None:
        object.__setattr__(self, "symbol", self.symbol.strip().upper())
        object.__setattr__(self, "ts", ensure_utc(self.ts))
        object.__setattr__(self, "fill_price", to_decimal(self.fill_price))
        object.__setattr__(self, "ref_mid_price", to_decimal(self.ref_mid_price))
        object.__setattr__(self, "slippage_bps", to_decimal(self.slippage_bps))
        object.__setattr__(self, "total_fee", to_decimal(self.total_fee))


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
    product: ProductLiteral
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
    positions: Dict[str, PositionState]
    open_order_ids: tuple[UUID, ...]
    trades_today: int
    consecutive_losses: int
    realized_pnl_today: Decimal
    unrealized_pnl: Decimal
    size_multiplier: Decimal
    risk_state: RiskStateLiteral
    cooldown_until: datetime | None


@dataclass(frozen=True)
class RoundTripTradeRecord:
    trade_id: UUID
    run_id: UUID
    portfolio_id: UUID
    genome_id: UUID
    entry_order_id: UUID
    exit_order_id: UUID
    symbol: str
    product: ProductLiteral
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
    positions: Dict[str, int]
    holdings: Dict[str, int]
    open_order_ids: tuple[str, ...]


__all__ = [
    "ApprovedOrder",
    "BrokerAccountSnapshot",
    "BrokerAck",
    "CircuitUpdate",
    "DecimalCandle",
    "DecimalMarketState",
    "EquitySnapshot",
    "FeatureSnapshot",
    "FeedHealth",
    "FillEvent",
    "MarketEvent",
    "OrderIntent",
    "OrderUpdate",
    "PortfolioView",
    "PositionState",
    "RegimeSnapshot",
    "RegimeState",
    "RiskAction",
    "RiskDecision",
    "RoundTripCostEstimate",
    "RoundTripTradeRecord",
    "SessionPhase",
    "SessionState",
]
