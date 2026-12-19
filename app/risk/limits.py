from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Dict, Mapping

from app.harness.events import RegimeState
from app.harness.genome import RegimeFilter, SoftRiskParams
from app.sim.tick_size import to_decimal

DEFAULT_SECTOR_MAP: Dict[str, str] = {
    "HDFCBANK": "BANKS",
    "ICICIBANK": "BANKS",
    "SBIN": "BANKS",
    "AXISBANK": "BANKS",
    "INFY": "IT",
    "TCS": "IT",
    "RELIANCE": "ENERGY",
    "BHARTIARTL": "TELECOM",
    "LT": "INFRA",
    "ITC": "FMCG",
}


@dataclass(frozen=True)
class EffectiveRiskLimits:
    """Genome-tightened view of immutable HardRiskLimits (never wider than hard caps)."""

    min_regime_confidence: float
    allowed_regimes: tuple[RegimeState, ...] | None
    min_edge_cost_ratio: Decimal
    breakeven_trigger_r: Decimal
    max_hold_bars: int
    max_trades_per_day: int
    cooldown_bars: int


@dataclass(frozen=True)
class HardRiskLimits:
    """Immutable server-side safety ceilings from docs/05-risk-engine-capital-preservation.md.

    StrategyGenomes and external payloads may ONLY tighten these values, never widen them.
    """

    # Layer 1: Zero-Debt Gate
    min_cash_reserve_inr: Decimal = Decimal("500.00")
    max_leverage: Decimal = Decimal("1.0")
    allowed_products: frozenset[str] = field(default_factory=lambda: frozenset({"MIS", "CNC"}))
    allowed_order_types: frozenset[str] = field(default_factory=lambda: frozenset({"LIMIT", "SL_LMT", "MARKET_COLLAR"}))

    # Layer 2: Session, Feed Freshness & Circuit Guard
    circuit_proximity_pct: Decimal = Decimal("0.01")
    marketable_collar_bps: Decimal = Decimal("25")

    # Layer 3: Default-to-CASH Abstain
    min_regime_confidence: float = 0.65
    max_vol_zscore: float = 3.0
    max_spread_ratio: float = 2.5

    # Layer 4: Fee-Aware Minimum Expected Edge
    min_edge_cost_ratio: Decimal = Decimal("3.0")
    hard_edge_cost_floor: Decimal = Decimal("2.5")

    # Layer 5: Sleeve Exposure / Optional Continuous CPPI (>= Rs 10L)
    cppi_enabled: bool = False
    cppi_floor_ratio: Decimal = Decimal("0.95")
    cppi_multiplier: Decimal = Decimal("3.0")

    # Layer 6: Fractional Kelly + Vol + Risk Budget + Concentration
    max_kelly_fraction: Decimal = Decimal("0.25")
    vol_target_ann: float = 0.15
    risk_budget_pct: Decimal = Decimal("0.0035")
    max_symbol_pct: Decimal = Decimal("0.25")
    max_single_notional_inr: Decimal | None = None
    max_sector_positions: int = 2
    sector_map: Mapping[str, str] = field(default_factory=lambda: dict(DEFAULT_SECTOR_MAP))

    # Layer 7: Mandatory SL + +0.5R Breakeven Lock + ATR Trail + Time-Stop
    max_trade_loss_bps: Decimal = Decimal("100")
    breakeven_trigger_r: Decimal = Decimal("0.5")
    breakeven_min_cost_mult: Decimal = Decimal("2.0")
    atr_trail_trigger_r: Decimal = Decimal("1.0")
    atr_trail_mult: Decimal = Decimal("1.5")
    peak_profit_lock_pct: Decimal = Decimal("0.65")
    max_hold_bars: int = 12

    # Layer 8: Daily Loss Kill-Switch
    daily_loss_limit_pct: Decimal = Decimal("0.01")
    daily_loss_limit_inr: Decimal | None = None

    # Layer 9: Drawdown Ladder
    degrade_drawdown_pct: Decimal = Decimal("0.03")
    hard_drawdown_pct: Decimal = Decimal("0.05")

    # Layer 10: Streak, Rate & Rejection Circuit Breakers
    consec_loss_cooldown_count: int = 3
    cooldown_minutes: int = 45
    max_trades_per_day: int = 20
    hard_max_trades_per_day: int = 25
    max_orders_per_sec: int = 5
    exit_max_orders_per_sec: int = 10
    max_orders_per_min: int = 300
    max_orders_per_day: int = 4000
    max_modifications_per_order: int = 20
    symbol_reject_disable_count: int = 3
    global_reject_halt_count: int = 5
    global_reject_window_sec: int = 60

    def __post_init__(self) -> None:
        if self.min_cash_reserve_inr < Decimal("0"):
            raise ValueError("min_cash_reserve_inr must be non-negative")
        if self.max_leverage <= Decimal("0") or self.max_leverage > Decimal("1.0"):
            raise ValueError(f"max_leverage must be in (0, 1.0], got {self.max_leverage}")
        if not (1 <= self.max_orders_per_sec <= 10):
            raise ValueError(f"max_orders_per_sec must be in [1, 10], got {self.max_orders_per_sec}")
        if not (1 <= self.exit_max_orders_per_sec <= 10):
            raise ValueError(f"exit_max_orders_per_sec must be in [1, 10], got {self.exit_max_orders_per_sec}")
        if self.min_edge_cost_ratio < self.hard_edge_cost_floor:
            raise ValueError("min_edge_cost_ratio cannot sit below hard_edge_cost_floor")
        if self.hard_drawdown_pct < self.degrade_drawdown_pct:
            raise ValueError("hard_drawdown_pct must be >= degrade_drawdown_pct")
        if self.cppi_multiplier <= Decimal("0") or self.cppi_multiplier > Decimal("3.0"):
            raise ValueError(f"cppi_multiplier must be in (0, 3.0], got {self.cppi_multiplier}")
        if self.max_trade_loss_bps <= Decimal("0") or self.max_trade_loss_bps > Decimal("100"):
            raise ValueError(f"max_trade_loss_bps must be in (0, 100], got {self.max_trade_loss_bps}")

    def effective_for_genome(
        self,
        overrides: SoftRiskParams | None = None,
        regime_filter: RegimeFilter | None = None,
    ) -> EffectiveRiskLimits:
        """Apply tightening-only genome overrides against immutable HardRiskLimits."""
        eff_edge = self.min_edge_cost_ratio
        eff_trades = min(self.max_trades_per_day, self.hard_max_trades_per_day)
        eff_hold = self.max_hold_bars
        eff_be_r = self.breakeven_trigger_r
        eff_cooldown_bars = 3

        if overrides is not None:
            eff_edge = max(self.min_edge_cost_ratio, self.hard_edge_cost_floor, to_decimal(overrides.min_edge_to_cost_ratio))
            eff_trades = min(self.max_trades_per_day, self.hard_max_trades_per_day, int(overrides.max_trades_per_day))
            eff_hold = min(self.max_hold_bars, int(overrides.max_hold_bars))
            eff_be_r = min(Decimal("1.0"), max(self.breakeven_trigger_r, to_decimal(overrides.breakeven_lock_r)))
            eff_cooldown_bars = max(2, int(overrides.cooldown_bars))

        eff_conf = self.min_regime_confidence
        allowed_regimes: tuple[RegimeState, ...] | None = None
        if regime_filter is not None:
            eff_conf = max(self.min_regime_confidence, float(regime_filter.min_confidence))
            allowed_regimes = regime_filter.allowed_regimes

        return EffectiveRiskLimits(
            min_regime_confidence=eff_conf,
            allowed_regimes=allowed_regimes,
            min_edge_cost_ratio=eff_edge,
            breakeven_trigger_r=eff_be_r,
            max_hold_bars=eff_hold,
            max_trades_per_day=eff_trades,
            cooldown_bars=eff_cooldown_bars,
        )

    def summary(self) -> Dict[str, Any]:
        return {
            "min_cash_reserve_inr": str(self.min_cash_reserve_inr),
            "max_leverage": str(self.max_leverage),
            "min_regime_confidence": self.min_regime_confidence,
            "min_edge_cost_ratio": str(self.min_edge_cost_ratio),
            "cppi_enabled": self.cppi_enabled,
            "max_kelly_fraction": str(self.max_kelly_fraction),
            "risk_budget_pct": str(self.risk_budget_pct),
            "max_symbol_pct": str(self.max_symbol_pct),
            "max_single_notional_inr": str(self.max_single_notional_inr) if self.max_single_notional_inr is not None else None,
            "max_sector_positions": self.max_sector_positions,
            "max_trade_loss_bps": str(self.max_trade_loss_bps),
            "breakeven_trigger_r": str(self.breakeven_trigger_r),
            "daily_loss_limit_pct": str(self.daily_loss_limit_pct),
            "degrade_drawdown_pct": str(self.degrade_drawdown_pct),
            "hard_drawdown_pct": str(self.hard_drawdown_pct),
            "max_trades_per_day": self.max_trades_per_day,
            "max_orders_per_sec": self.max_orders_per_sec,
            "max_modifications_per_order": self.max_modifications_per_order,
        }
