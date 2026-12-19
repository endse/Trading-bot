from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Dict, Sequence
from uuid import UUID, uuid4

from app.time_utils import ensure_utc


@dataclass(frozen=True)
class PromotionEvidence:
    genome_id: UUID
    backtest_run_id: UUID
    paper_run_ids: tuple[UUID, ...]
    # Offline 7-stage statistical metrics
    cpcv_median_sharpe_15x: float
    cpcv_losing_paths: int
    dsr: float
    pbo: float
    spa_p_value: float
    wfe: float
    # Live-tick shadow metrics
    shadow_data_sources: tuple[str, ...]
    shadow_sessions: int
    shadow_trades_count: int
    shadow_distinct_regimes: int
    shadow_hard_breaches: int
    shadow_net_pnl_inr: Decimal
    shadow_max_dd_pct: float
    shadow_avg_slippage_bps: float
    backtest_modeled_slippage_bps: float
    shadow_trade_returns_bps: tuple[float, ...] = ()
    backtest_trade_returns_bps: tuple[float, ...] = ()


@dataclass(frozen=True)
class PromotionProof:
    proof_id: UUID
    genome_id: UUID
    backtest_run_id: UUID
    paper_run_ids: tuple[UUID, ...]
    passed: bool
    checks: Dict[str, bool]
    failed_checks: tuple[str, ...]
    metrics: Dict[str, Any]
    created_at: datetime
    expires_at: datetime

    def to_dict(self) -> Dict[str, Any]:
        return {
            "proof_id": str(self.proof_id),
            "genome_id": str(self.genome_id),
            "backtest_run_id": str(self.backtest_run_id),
            "paper_run_ids": [str(r) for r in self.paper_run_ids],
            "passed": self.passed,
            "checks": dict(self.checks),
            "failed_checks": list(self.failed_checks),
            "metrics": dict(self.metrics),
            "created_at": self.created_at.isoformat(),
            "expires_at": self.expires_at.isoformat(),
        }


def _welch_non_inferiority_tstat(shadow: Sequence[float], backtest: Sequence[float], margin_mult: float = 0.5) -> float:
    if len(shadow) < 2 or len(backtest) < 2:
        return 0.0
    mu_s = sum(shadow) / len(shadow)
    mu_b = sum(backtest) / len(backtest)
    var_s = sum((x - mu_s) ** 2 for x in shadow) / (len(shadow) - 1)
    var_b = sum((x - mu_b) ** 2 for x in backtest) / (len(backtest) - 1)
    std_b = math.sqrt(max(0.0, var_b))
    se = math.sqrt(max(1e-12, var_s / len(shadow) + var_b / len(backtest)))
    return (mu_s - (mu_b - margin_mult * std_b)) / se


def evaluate_promotion_proof(
    evidence: PromotionEvidence,
    *,
    now_utc: datetime | None = None,
    validity_days: int = 14,
) -> PromotionProof:
    """Evaluate all 8 deterministic promotion gates from docs/05 §5.2."""
    now = ensure_utc(now_utc) if now_utc is not None else datetime.now(timezone.utc)
    expires = now + timedelta(days=max(1, validity_days))

    offline_ok = (
        evidence.cpcv_median_sharpe_15x >= 1.2
        and evidence.cpcv_losing_paths == 0
        and evidence.dsr >= 0.95
        and evidence.pbo < 0.20
        and evidence.spa_p_value < 0.05
        and evidence.wfe >= 0.50
    )

    cleaned_sources = tuple(s.strip().upper() for s in evidence.shadow_data_sources if s.strip())
    non_synth_ok = bool(cleaned_sources) and ("SYNTHETIC" not in cleaned_sources)

    duration_ok = evidence.shadow_sessions >= 20
    sample_ok = evidence.shadow_trades_count >= 50 and evidence.shadow_distinct_regimes >= 2
    breaches_ok = evidence.shadow_hard_breaches == 0
    pnl_dd_ok = evidence.shadow_net_pnl_inr > Decimal("0") and evidence.shadow_max_dd_pct <= 0.025

    if evidence.shadow_trade_returns_bps and evidence.backtest_trade_returns_bps:
        ni_tstat = _welch_non_inferiority_tstat(evidence.shadow_trade_returns_bps, evidence.backtest_trade_returns_bps)
        non_inf_ok = ni_tstat >= -1.645
    else:
        ni_tstat = 0.0
        non_inf_ok = evidence.shadow_net_pnl_inr > Decimal("0")

    phi_slip = evidence.shadow_avg_slippage_bps / max(evidence.backtest_modeled_slippage_bps, 0.5)
    slip_ok = phi_slip <= 1.35

    checks = {
        "offline_7_stage_passed": offline_ok,
        "non_synthetic_shadow": non_synth_ok,
        "shadow_duration": duration_ok,
        "sample_and_regimes": sample_ok,
        "zero_hard_breaches": breaches_ok,
        "shadow_pnl_and_drawdown": pnl_dd_ok,
        "non_inferiority": non_inf_ok,
        "execution_fidelity_slippage": slip_ok,
    }
    failed = tuple(k for k, ok in checks.items() if not ok)
    return PromotionProof(
        proof_id=uuid4(),
        genome_id=evidence.genome_id,
        backtest_run_id=evidence.backtest_run_id,
        paper_run_ids=evidence.paper_run_ids,
        passed=(len(failed) == 0),
        checks=checks,
        failed_checks=failed,
        metrics={
            "phi_slip": round(phi_slip, 4),
            "non_inferiority_tstat": round(ni_tstat, 4),
            "shadow_sessions": evidence.shadow_sessions,
            "shadow_trades_count": evidence.shadow_trades_count,
            "shadow_net_pnl_inr": str(evidence.shadow_net_pnl_inr),
            "shadow_max_dd_pct": evidence.shadow_max_dd_pct,
        },
        created_at=now,
        expires_at=expires,
    )


class OneSidedCUSUM:
    """One-sided Page-Hinkley / CUSUM detector for negative trade expectancy drift."""

    def __init__(self, *, mu_0: float, delta: float = 0.0, h_alarm: float = 4.0) -> None:
        self.mu_0 = float(mu_0)
        self.delta = max(0.0, float(delta))
        self.h_alarm = max(1e-6, float(h_alarm))
        self.g: float = 0.0
        self.alarmed: bool = False

    def update(self, net_return: float) -> bool:
        self.g = max(0.0, self.g + (self.mu_0 - float(net_return) - self.delta))
        if self.g > self.h_alarm:
            self.alarmed = True
        return self.alarmed

    def reset(self) -> None:
        self.g = 0.0
        self.alarmed = False


CANARY_STAGE_PCT: Dict[int, Decimal] = {
    0: Decimal("0.00"),
    1: Decimal("0.10"),
    2: Decimal("0.25"),
    3: Decimal("0.50"),
    4: Decimal("1.00"),
}


@dataclass
class CanaryStageState:
    genome_id: UUID
    current_stage: int = 1
    capital_cap_inr: Decimal = Decimal("50000.00")
    stage_profitable_sessions: int = 0
    stage_live_trades: int = 0
    demotion_reason: str | None = None
    last_demoted_at: datetime | None = None

    @property
    def allocation_pct(self) -> Decimal:
        return CANARY_STAGE_PCT.get(self.current_stage, Decimal("0.00"))

    @property
    def max_positions(self) -> int:
        return 1 if self.current_stage == 1 else (0 if self.current_stage == 0 else 5)

    @property
    def daily_loss_cap_inr(self) -> Decimal | None:
        return Decimal("500.00") if self.current_stage == 1 else None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "genome_id": str(self.genome_id),
            "current_stage": self.current_stage,
            "allocation_pct": str(self.allocation_pct),
            "capital_cap_inr": str(self.capital_cap_inr),
            "max_positions": self.max_positions,
            "daily_loss_cap_inr": str(self.daily_loss_cap_inr) if self.daily_loss_cap_inr is not None else None,
            "stage_profitable_sessions": self.stage_profitable_sessions,
            "stage_live_trades": self.stage_live_trades,
            "demotion_reason": self.demotion_reason,
            "last_demoted_at": self.last_demoted_at.isoformat() if self.last_demoted_at else None,
        }


class CanaryRampManager:
    """Gated 10% -> 25% -> 50% -> 100% live capital ramp with instant automatic demotion."""

    def __init__(self, state: CanaryStageState | None = None) -> None:
        self._states: Dict[UUID, CanaryStageState] = {}
        if state is not None:
            self._states[state.genome_id] = state

    def state_for(self, genome_id: UUID, *, capital_cap_inr: Decimal = Decimal("50000.00")) -> CanaryStageState:
        st = self._states.get(genome_id)
        if st is None:
            st = CanaryStageState(genome_id=genome_id, current_stage=1, capital_cap_inr=capital_cap_inr)
            self._states[genome_id] = st
        return st

    def record_session_and_maybe_promote(
        self,
        genome_id: UUID,
        *,
        session_profitable: bool,
        live_trades: int,
    ) -> CanaryStageState:
        st = self.state_for(genome_id)
        if st.current_stage == 0:
            return st
        if session_profitable:
            st.stage_profitable_sessions += 1
        st.stage_live_trades += max(0, int(live_trades))
        if st.current_stage < 4 and st.stage_profitable_sessions >= 5 and st.stage_live_trades >= 20:
            st.current_stage += 1
            st.stage_profitable_sessions = 0
            st.stage_live_trades = 0
        return st

    def check_demotion(
        self,
        genome_id: UUID,
        *,
        drawdown_pct: float = 0.0,
        rolling_10_slip_ratio: float = 1.0,
        recon_failed: bool = False,
        cusum_alarm: bool = False,
        now_utc: datetime | None = None,
    ) -> bool:
        st = self.state_for(genome_id)
        reasons: list[str] = []
        if drawdown_pct >= 0.03:
            reasons.append(f"DRAWDOWN_{drawdown_pct*100:.2f}PCT")
        if rolling_10_slip_ratio > 1.75:
            reasons.append(f"SLIPPAGE_{rolling_10_slip_ratio:.2f}X")
        if recon_failed:
            reasons.append("RECON_DIVERGENCE")
        if cusum_alarm:
            reasons.append("CUSUM_DRIFT_ALARM")
        if not reasons:
            return False
        st.current_stage = 0
        st.demotion_reason = ",".join(reasons)
        st.last_demoted_at = ensure_utc(now_utc) if now_utc is not None else datetime.now(timezone.utc)
        return True

    def all_states(self) -> list[Dict[str, Any]]:
        return [s.to_dict() for s in self._states.values()]
