from __future__ import annotations

from typing import Literal, Mapping, Protocol
from uuid import UUID

from pydantic import BaseModel, Field, field_validator, model_validator

from app.harness.events import FeatureSnapshot, MarketEvent, OrderIntent, PortfolioView, RegimeSnapshot, RegimeState

ASTOp = Literal["gt", "lt", "gte", "lte", "and", "or", "add", "sub", "mul", "feature", "const"]
ASTFeature = Literal[
    "vwap_zscore",
    "atr_ratio",
    "rsi_norm",
    "rel_vol",
    "orb_z",
    "ema_diff",
    "ofi_z",
    "microprice_drift",
]
MAX_AST_DEPTH = 3


class ASTNode(BaseModel, frozen=True):
    """Bounded zero-eval() signal AST (max depth <= 3, whitelist operators only)."""

    op: ASTOp
    feature: ASTFeature | None = None
    value: float | None = None
    left: "ASTNode | None" = None
    right: "ASTNode | None" = None

    @model_validator(mode="after")
    def _validate_node(self) -> "ASTNode":
        if self.op == "const":
            if self.value is None:
                raise ValueError("const ASTNode requires numeric value")
        elif self.op == "feature":
            if self.feature is None:
                raise ValueError("feature ASTNode requires feature name")
        else:
            if self.left is None or self.right is None:
                raise ValueError(f"Binary ASTNode op={self.op!r} requires left and right children")

        if _ast_depth(self) > MAX_AST_DEPTH:
            raise ValueError(f"ASTNode exceeds maximum allowed depth of {MAX_AST_DEPTH}")
        return self


def _ast_depth(node: ASTNode) -> int:
    if node.left is None and node.right is None:
        return 0
    left_d = _ast_depth(node.left) if node.left is not None else 0
    right_d = _ast_depth(node.right) if node.right is not None else 0
    return 1 + max(left_d, right_d)


def evaluate_ast(node: ASTNode, features: Mapping[str, float]) -> float:
    """Safely evaluate a bounded ASTNode without Python eval() or exec()."""
    if node.op == "const":
        assert node.value is not None
        return float(node.value)
    if node.op == "feature":
        assert node.feature is not None
        return float(features.get(node.feature, 0.0))

    assert node.left is not None and node.right is not None
    lv = evaluate_ast(node.left, features)
    rv = evaluate_ast(node.right, features)

    if node.op == "add":
        return lv + rv
    if node.op == "sub":
        return lv - rv
    if node.op == "mul":
        return lv * rv
    if node.op == "gt":
        return 1.0 if lv > rv else 0.0
    if node.op == "lt":
        return 1.0 if lv < rv else 0.0
    if node.op == "gte":
        return 1.0 if lv >= rv else 0.0
    if node.op == "lte":
        return 1.0 if lv <= rv else 0.0
    if node.op == "and":
        return 1.0 if (lv > 0.0 and rv > 0.0) else 0.0
    if node.op == "or":
        return 1.0 if (lv > 0.0 or rv > 0.0) else 0.0
    raise ValueError(f"Unsupported AST op: {node.op!r}")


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
    """Genomes may only tighten HardRiskLimits, never widen them."""

    min_edge_to_cost_ratio: float = Field(default=3.0, ge=2.5, le=6.0)
    sl_atr_mult: float = Field(default=1.5, ge=0.75, le=2.5)
    tp_atr_mult: float = Field(default=2.5, ge=1.25, le=4.5)
    breakeven_lock_r: float = Field(default=0.5, ge=0.5, le=1.5)
    max_hold_bars: int = Field(default=12, ge=3, le=45)
    max_trades_per_day: int = Field(default=15, ge=1, le=25)
    cooldown_bars: int = Field(default=3, ge=2, le=20)


class StrategyGenome(BaseModel, frozen=True):
    """Canonical SSOT StrategyGenome (<= 5 stationary features, AST depth <= 3)."""

    genome_id: UUID
    name: str
    generation: int = Field(ge=0)
    parent_ids: tuple[UUID, ...] = ()
    creation_mode: Literal["seed", "llm_explore", "llm_crossover", "cma_mae_refine"] = "seed"
    compiled_policy_version: str = "v1"
    threshold_profile_id: str | None = None
    niche_target: NicheTarget
    product: Literal["MIS", "CNC"] = "MIS"
    symbols: tuple[str, ...]
    primary_family: Literal[
        "vwap_reversion",
        "orb_breakout",
        "ofi_momentum",
        "ema_pullback",
        "vol_compression_break",
        "cash_only",
    ]
    feature_weights: dict[str, float]
    signal_ast: ASTNode | None = None
    entry_threshold: float = Field(default=1.0, ge=0.5, le=3.0)
    meta_prob_min: float = Field(default=0.55, ge=0.52, le=0.80)
    execution_params: ExecutionParams = ExecutionParams()
    regime_filter: RegimeFilter = RegimeFilter()
    risk_overrides: SoftRiskParams = SoftRiskParams()
    regime_veto_rubric: str = ""

    @field_validator("symbols")
    @classmethod
    def _normalize_symbols(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        cleaned = tuple(s.strip().upper() for s in value if s.strip())
        if not cleaned:
            raise ValueError("StrategyGenome requires at least one symbol")
        return cleaned

    @model_validator(mode="after")
    def _validate_complexity(self) -> "StrategyGenome":
        if len(self.feature_weights) > 5:
            raise ValueError("feature_weights supports max 5 features")
        return self


class Policy(Protocol):
    genome: StrategyGenome

    def on_event(
        self,
        event: MarketEvent,
        features: FeatureSnapshot,
        portfolio: PortfolioView,
        regime: RegimeSnapshot | None,
    ) -> list[OrderIntent]: ...


class CompiledPolicy:
    """Deterministic zero-I/O policy evaluator shared across Modes 1-4."""

    def __init__(self, genome: StrategyGenome) -> None:
        self.genome = genome

    def score(self, feature_map: Mapping[str, float]) -> float:
        if self.genome.primary_family == "cash_only":
            return 0.0
        if self.genome.signal_ast is not None:
            return evaluate_ast(self.genome.signal_ast, feature_map)
        return sum(float(w) * float(feature_map.get(name, 0.0)) for name, w in self.genome.feature_weights.items())

    def on_event(
        self,
        event: MarketEvent,
        features: FeatureSnapshot,
        portfolio: PortfolioView,
        regime: RegimeSnapshot | None,
    ) -> list[OrderIntent]:
        del event, features, portfolio, regime
        if self.genome.primary_family == "cash_only":
            return []
        return []
