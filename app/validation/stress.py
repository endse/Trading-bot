from __future__ import annotations

import math
import random
from dataclasses import dataclass
from typing import Callable, Dict, List, Mapping, Sequence

from app.validation.cv import CPCVResult, WFOResult
from app.validation.stats import DSRResult, PBOResult, SPAResult


@dataclass(frozen=True)
class StressResult:
    n_draws: int
    cost_mult: float
    mean_total_return_bps: float
    p05_total_return_bps: float
    profitable_ratio: float
    sharpe_stress: float
    max_drawdown_p95_bps: float


@dataclass(frozen=True)
class PlateauResult:
    n_draws: int
    jitter_pct: float
    profitable_ratio: float
    mean_score: float


@dataclass(frozen=True)
class ValidationReport:
    passed_all_7_stages: bool
    stage_checks: Dict[str, bool]
    failed_stages: tuple[str, ...]


def _pct(vals: Sequence[float], p: float) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    pos = (p / 100.0) * (len(s) - 1)
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return s[lo]
    return s[lo] + (pos - lo) * (s[hi] - s[lo])


def monte_carlo_friction_stress(
    trade_returns_bps: Sequence[float],
    *,
    explicit_cost_bps: float = 10.63,
    cost_mult: float = 1.5,
    n_draws: int = 1000,
    adverse_fill_bps: float = 4.0,
    dropout_rate: float = 0.10,
    seed: int = 42,
) -> StressResult:
    """Stage 7: 1,000-draw adverse fill, friction scaling & winning-fill dropout stress."""
    if not trade_returns_bps:
        return StressResult(n_draws, cost_mult, 0.0, 0.0, 0.0, 0.0, 0.0)

    rng = random.Random(seed)
    n_trades = len(trade_returns_bps)
    extra_cost_bps = max(0.0, cost_mult - 1.0) * explicit_cost_bps
    totals: List[float] = []
    sharpes: List[float] = []
    mdds: List[float] = []

    for _ in range(n_draws):
        draw_rets: List[float] = []
        eq = 0.0
        peak = 0.0
        mdd = 0.0
        for _t in range(n_trades):
            base_r = trade_returns_bps[rng.randrange(n_trades)]
            # Drop winning fills randomly while keeping losing fills (pessimistic queue dropout)
            if base_r > 0.0 and rng.random() < dropout_rate:
                continue
            slip = rng.uniform(0.0, adverse_fill_bps)
            adj = base_r - extra_cost_bps - slip
            draw_rets.append(adj)
            eq += adj
            if eq > peak:
                peak = eq
            dd = peak - eq
            if dd > mdd:
                mdd = dd

        totals.append(eq)
        mdds.append(mdd)
        if len(draw_rets) >= 2:
            mu = sum(draw_rets) / len(draw_rets)
            var = sum((x - mu) ** 2 for x in draw_rets) / (len(draw_rets) - 1)
            std = math.sqrt(var)
            sharpes.append((mu / std) * math.sqrt(len(draw_rets)) if std > 1e-12 else 0.0)
        else:
            sharpes.append(0.0)

    prof_ratio = sum(1 for x in totals if x > 0.0) / n_draws
    return StressResult(
        n_draws=n_draws,
        cost_mult=cost_mult,
        mean_total_return_bps=sum(totals) / n_draws,
        p05_total_return_bps=_pct(totals, 5.0),
        profitable_ratio=prof_ratio,
        sharpe_stress=sum(sharpes) / n_draws,
        max_drawdown_p95_bps=_pct(mdds, 95.0),
    )


def parameter_plateau_jitter(
    base_params: Mapping[str, float],
    eval_fn: Callable[[Dict[str, float]], float],
    *,
    jitter_pct: float = 0.10,
    n_draws: int = 200,
    seed: int = 42,
) -> PlateauResult:
    """Perturb continuous strategy parameters by +/-jitter_pct and measure profitable share."""
    rng = random.Random(seed)
    scores: List[float] = []
    for _ in range(n_draws):
        perturbed = {k: v * rng.uniform(1.0 - jitter_pct, 1.0 + jitter_pct) for k, v in base_params.items()}
        scores.append(float(eval_fn(perturbed)))
    prof = sum(1 for s in scores if s > 0.0) / max(1, len(scores))
    return PlateauResult(
        n_draws=n_draws,
        jitter_pct=jitter_pct,
        profitable_ratio=prof,
        mean_score=sum(scores) / max(1, len(scores)),
    )


def evaluate_7_stage_gate(
    *,
    purged_kfold_passed: bool,
    cpcv: CPCVResult,
    wfo: WFOResult,
    dsr: DSRResult,
    pbo: PBOResult,
    spa: SPAResult,
    perm_p_value: float,
    stress_15x: StressResult,
    plateau: PlateauResult | None = None,
    min_observations: int = 1250,
    min_cpcv_sharpe: float = 1.2,
) -> ValidationReport:
    """Evaluate all 7 sequential anti-overfitting gates from docs/02 §5."""
    checks = {
        "stage_1_purged_kfold": bool(purged_kfold_passed),
        "stage_2_cpcv": (
            cpcv.median_sharpe_annualized >= min_cpcv_sharpe
            and cpcv.p10_sharpe_annualized > 0.25
            and cpcv.losing_paths == 0
        ),
        "stage_3_wfo": (wfo.wfe >= 0.50 and wfo.positive_window_ratio >= 0.70),
        "stage_4_dsr": (dsr.dsr >= 0.95 and dsr.t_obs >= min_observations and dsr.min_trl <= dsr.t_obs),
        "stage_5_pbo": (pbo.pbo < 0.20 and pbo.loss_given_is_winner < 0.15),
        "stage_6_spa_perm": (spa.p_value < 0.05 and perm_p_value < 0.05),
        "stage_7_stress": (
            stress_15x.sharpe_stress > 0.4
            and stress_15x.profitable_ratio >= 0.80
            and (plateau is None or plateau.profitable_ratio >= 0.80)
        ),
    }
    failed = tuple(k for k, ok in checks.items() if not ok)
    return ValidationReport(
        passed_all_7_stages=(len(failed) == 0),
        stage_checks=checks,
        failed_stages=failed,
    )
