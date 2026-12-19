from app.harness.baselines import (
    CashOnlyPolicy,
    EMAPullbackPolicy,
    ORBBreakoutPolicy,
    VWAPReversionPolicy,
    VolCompressionBreakPolicy,
    build_baseline_policy,
    default_mvp_baseline_genomes,
)
from app.harness.clock import Clock, SimClock, WallClock
from app.harness.features import FeatureEngine, OHLCVFeatureEngine
from app.harness.feeds import DataFeed, InMemoryEventFeed, KiteLiveFeed, PostgresBarFeed
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.harness.runner import HarnessRunner, RunConfig, RunSummary
from app.harness.genome import (
    ASTNode,
    CompiledPolicy,
    ExecutionParams,
    MAX_AST_DEPTH,
    NicheTarget,
    Policy,
    RegimeFilter,
    SoftRiskParams,
    StrategyGenome,
    evaluate_ast,
)
from app.harness.ledger import PortfolioLedger
from app.harness.events import (
    ApprovedOrder,
    BrokerAccountSnapshot,
    BrokerAck,
    CircuitUpdate,
    DecimalCandle,
    DecimalMarketState,
    EquitySnapshot,
    FeatureSnapshot,
    FeedHealth,
    FillEvent,
    MarketEvent,
    OrderIntent,
    OrderUpdate,
    PortfolioView,
    PositionState,
    RegimeSnapshot,
    RegimeState,
    RiskAction,
    RiskDecision,
    RoundTripCostEstimate,
    RoundTripTradeRecord,
    SessionPhase,
    SessionState,
)

__all__ = [
    "ASTNode",
    "ApprovedOrder",
    "BrokerAccountSnapshot",
    "BrokerAck",
    "CashOnlyPolicy",
    "CircuitUpdate",
    "Clock",
    "CompiledPolicy",
    "DataFeed",
    "DecimalCandle",
    "DecimalMarketState",
    "EMAPullbackPolicy",
    "EquitySnapshot",
    "ExecutionParams",
    "FeatureEngine",
    "FeatureSnapshot",
    "FeedHealth",
    "FillEvent",
    "HarnessRunner",
    "InMemoryEventFeed",
    "KiteLiveFeed",
    "MAX_AST_DEPTH",
    "MarketEvent",
    "NicheTarget",
    "OHLCVFeatureEngine",
    "ORBBreakoutPolicy",
    "OrderIntent",
    "OrderUpdate",
    "Policy",
    "PortfolioLedger",
    "PortfolioView",
    "PositionState",
    "PostgresBarFeed",
    "RegimeFilter",
    "RegimeSnapshot",
    "RegimeState",
    "RiskAction",
    "RiskDecision",
    "RoundTripCostEstimate",
    "RoundTripTradeRecord",
    "RunConfig",
    "RunSummary",
    "SessionPhase",
    "SessionState",
    "SimClock",
    "SoftRiskParams",
    "StrategyGenome",
    "VWAPReversionPolicy",
    "VolCompressionBreakPolicy",
    "WallClock",
    "build_baseline_policy",
    "default_mvp_baseline_genomes",
    "evaluate_ast",
]


def __getattr__(name: str):
    if name in {"HarnessRunner", "RunConfig", "RunSummary"}:
        from app.harness import runner as _runner

        return getattr(_runner, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
