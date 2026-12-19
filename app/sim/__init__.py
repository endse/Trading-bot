from typing import TYPE_CHECKING

from app.sim.costs import (
    CostModel,
    DEFAULT_DP_CHARGE_FEMALE,
    DEFAULT_DP_CHARGE_MALE,
    RMS_AUTO_SQUAREOFF_CHARGE,
    RoundTripCostEstimate,
    ZerodhaNSECostModel,
)

if TYPE_CHECKING:
    from app.sim.broker_sim import ExecutionBroker, LatencyProfile, PendingActionQueue, SimulatedBroker


def __getattr__(name: str):
    if name in {"ExecutionBroker", "LatencyProfile", "PendingActionQueue", "SimulatedBroker"}:
        from app.sim import broker_sim

        return getattr(broker_sim, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
from app.sim.session_fsm import (
    CAS_PILOT_END,
    CAS_PILOT_START,
    MarketHoliday,
    SessionFSM,
    SessionPhase,
    SessionState,
    mwcb_halt_duration_minutes,
)
from app.sim.tick_size import (
    INDEX_OPTION_TICK_SIZE,
    NSE_EQUITY_TICK_TIERS,
    is_valid_tick_price,
    quantize_price,
    resolve_tick_size,
    tick_size_for_price,
    to_decimal,
)

__all__ = [
    "CAS_PILOT_END",
    "CAS_PILOT_START",
    "CostModel",
    "DEFAULT_DP_CHARGE_FEMALE",
    "DEFAULT_DP_CHARGE_MALE",
    "ExecutionBroker",
    "INDEX_OPTION_TICK_SIZE",
    "LatencyProfile",
    "MarketHoliday",
    "NSE_EQUITY_TICK_TIERS",
    "PendingActionQueue",
    "RMS_AUTO_SQUAREOFF_CHARGE",
    "RoundTripCostEstimate",
    "SessionFSM",
    "SessionPhase",
    "SessionState",
    "SimulatedBroker",
    "ZerodhaNSECostModel",
    "is_valid_tick_price",
    "mwcb_halt_duration_minutes",
    "quantize_price",
    "resolve_tick_size",
    "tick_size_for_price",
    "to_decimal",
]
