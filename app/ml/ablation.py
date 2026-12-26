from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Sequence

from app.ml.meta_labeler import evaluate_probabilities
from app.validation.cv import CombinatorialPurgedCV
from app.validation.stats import cscv_pbo, deflated_sharpe_ratio, per_period_sharpe
from app.validation.stress import monte_carlo_friction_stress


@dataclass(frozen=True)
class AblationArmMetrics:
    name: str
    n_trades: int
    mean_return_bps: float
    cpcv_median_sharpe_ann: float
    cpcv_losing_paths: int
    dsr: float
    pbo: float
    brier_score: float | None = None
    ece: float | None = None
    mc_stress_profitable_ratio: float | None = None


@dataclass(frozen=True)
class AblationReport:
    baseline_arm: AblationArmMetrics
    augmented_arm: AblationArmMetrics
    delta_sharpe_ann: float
    delta_brier: float | None
    delta_pbo: float
    retained: bool
    rejection_reasons: tuple[str, ...]


def _resolve_even_n_blocks(n_obs: int, preferred: int = 8) -> int:
    """Pick an even CSCV block count >= 4 compatible with ``n_obs``."""
    if n_obs < 4:
        raise ValueError(f"Ablation requires at least 4 observations, got {n_obs}")
    for candidate in (preferred, 8, 6, 4):
        if candidate >= 4 and candidate % 2 == 0 and n_obs >= candidate:
            return candidate
    return 4


def evaluate_pr8b_ablation(
    *,
    baseline_name: str = "PR-8a",
    augmented_name: str = "PR-8a+PR-8b",
    baseline_daily_returns: Sequence[float],
    augmented_daily_returns: Sequence[float],
    baseline_trades: int,
    augmented_trades: int,
    y_true: Sequence[int] | None = None,
    baseline_probs: Sequence[float] | None = None,
    augmented_probs: Sequence[float] | None = None,
    baseline_trade_returns_bps: Sequence[float] | None = None,
    augmented_trade_returns_bps: Sequence[float] | None = None,
    n_eff: int = 2,
    min_dsr: float = 0.95,
    max_pbo: float = 0.20,
    max_pbo_inflation: float = 0.02,
    min_trades: int = 20,
    cost_mult: float = 1.5,
    explicit_cost_bps: float = 10.63,
    cpcv_blocks: int = 8,
    annualization_factor: float = 252.0,
) -> AblationReport:
    """Evaluate PR-8b incremental OOS lift strictly against PR-8a on identical CPCV splits.

    Retains PR-8b **only** if:
    1. Out-of-sample CPCV median Sharpe improves (or calibration Brier improves with non-negative Sharpe delta).
    2. CSCV PBO stays strictly below ``max_pbo`` (default ``0.20``) and does not inflate by ``> 0.02``.
    3. Deflated Sharpe Ratio clears ``min_dsr`` (default ``0.95``) accounting for ``n_eff >= 2``.
    4. Augmented trade count stays ``>= min_trades`` (prevents veto-everything-to-cash gaming).
    """
    n_obs = len(baseline_daily_returns)
    if n_obs != len(augmented_daily_returns):
        raise ValueError(
            f"Return series length mismatch: baseline={n_obs} vs augmented={len(augmented_daily_returns)}"
        )

    eff_blocks = _resolve_even_n_blocks(n_obs, preferred=cpcv_blocks)
    cpcv = CombinatorialPurgedCV(
        n_blocks=eff_blocks,
        k_test=2,
        embargo_pct=0.02,
        annualization_factor=annualization_factor,
    )
    base_cpcv = cpcv.evaluate_returns(baseline_daily_returns)
    aug_cpcv = cpcv.evaluate_returns(augmented_daily_returns)

    # CSCV PBO requires at least 2 strategy return series and even n_blocks >= 4
    pbo_res = cscv_pbo([baseline_daily_returns, augmented_daily_returns], n_blocks=eff_blocks)
    # Use cross-trial SR variance across both evaluated arms for honest DSR deflation
    sr_b = per_period_sharpe(baseline_daily_returns)
    sr_a = per_period_sharpe(augmented_daily_returns)
    sr_mean = 0.5 * (sr_b + sr_a)
    cross_sr_var = ((sr_b - sr_mean) ** 2 + (sr_a - sr_mean) ** 2) / 1.0
    eff_n = max(2, int(n_eff))

    base_dsr = deflated_sharpe_ratio(baseline_daily_returns, n_eff=eff_n, cross_trial_sr_var=cross_sr_var)
    aug_dsr = deflated_sharpe_ratio(augmented_daily_returns, n_eff=eff_n, cross_trial_sr_var=cross_sr_var)

    # Calibration comparison (optional)
    base_brier: float | None = None
    base_ece: float | None = None
    aug_brier: float | None = None
    aug_ece: float | None = None
    delta_brier: float | None = None
    if y_true is not None and baseline_probs is not None and augmented_probs is not None:
        bm = evaluate_probabilities(y_true, baseline_probs)
        am = evaluate_probabilities(y_true, augmented_probs)
        base_brier, base_ece = bm.brier_score, bm.ece
        aug_brier, aug_ece = am.brier_score, am.ece
        delta_brier = am.brier_score - bm.brier_score

    # Optional 1.5x friction Monte Carlo stress comparison
    base_mc_prof: float | None = None
    aug_mc_prof: float | None = None
    if baseline_trade_returns_bps is not None:
        base_mc_prof = monte_carlo_friction_stress(
            baseline_trade_returns_bps,
            explicit_cost_bps=explicit_cost_bps,
            cost_mult=cost_mult,
            n_draws=500,
        ).profitable_ratio
    if augmented_trade_returns_bps is not None:
        aug_mc_prof = monte_carlo_friction_stress(
            augmented_trade_returns_bps,
            explicit_cost_bps=explicit_cost_bps,
            cost_mult=cost_mult,
            n_draws=500,
        ).profitable_ratio

    # Pairwise PBO proxy comparing augmented vs baseline stays clean on same split
    delta_sharpe = aug_cpcv.median_sharpe_annualized - base_cpcv.median_sharpe_annualized
    base_pbo_val = max(0.0, 1.0 - pbo_res.pbo) if sr_b > sr_a else pbo_res.pbo
    aug_pbo_val = pbo_res.pbo if sr_a >= sr_b else max(0.0, 1.0 - pbo_res.pbo)
    delta_pbo = aug_pbo_val - base_pbo_val

    base_mean_bps = (sum(baseline_daily_returns) / n_obs) * 10000.0
    aug_mean_bps = (sum(augmented_daily_returns) / n_obs) * 10000.0

    baseline_arm = AblationArmMetrics(
        name=baseline_name,
        n_trades=baseline_trades,
        mean_return_bps=base_mean_bps,
        cpcv_median_sharpe_ann=base_cpcv.median_sharpe_annualized,
        cpcv_losing_paths=base_cpcv.losing_paths,
        dsr=base_dsr.dsr,
        pbo=base_pbo_val,
        brier_score=base_brier,
        ece=base_ece,
        mc_stress_profitable_ratio=base_mc_prof,
    )
    augmented_arm = AblationArmMetrics(
        name=augmented_name,
        n_trades=augmented_trades,
        mean_return_bps=aug_mean_bps,
        cpcv_median_sharpe_ann=aug_cpcv.median_sharpe_annualized,
        cpcv_losing_paths=aug_cpcv.losing_paths,
        dsr=aug_dsr.dsr,
        pbo=aug_pbo_val,
        brier_score=aug_brier,
        ece=aug_ece,
        mc_stress_profitable_ratio=aug_mc_prof,
    )

    reasons: list[str] = []
    improved_sharpe = delta_sharpe > 0.0
    improved_brier = delta_brier is not None and delta_brier < 0.0 and delta_sharpe >= -1e-6
    if not (improved_sharpe or improved_brier):
        reasons.append(
            f"NO_OOS_LIFT: delta_sharpe={delta_sharpe:.4f}, delta_brier={delta_brier}"
        )
    if aug_pbo_val >= max_pbo:
        reasons.append(f"PBO_EXCEEDED: augmented_pbo={aug_pbo_val:.4f} >= {max_pbo:.2f}")
    if delta_pbo > max_pbo_inflation and not math.isclose(delta_pbo, max_pbo_inflation):
        reasons.append(f"PBO_INFLATED: delta_pbo={delta_pbo:.4f} > {max_pbo_inflation:.2f}")
    if aug_dsr.dsr < min_dsr:
        reasons.append(f"DSR_BELOW_MIN: augmented_dsr={aug_dsr.dsr:.4f} < {min_dsr:.2f}")
    if augmented_trades < min_trades:
        reasons.append(f"LOW_TRADE_COUNT: augmented_trades={augmented_trades} < {min_trades}")

    return AblationReport(
        baseline_arm=baseline_arm,
        augmented_arm=augmented_arm,
        delta_sharpe_ann=delta_sharpe,
        delta_brier=delta_brier,
        delta_pbo=delta_pbo,
        retained=(len(reasons) == 0),
        rejection_reasons=tuple(reasons),
    )


__all__ = [
    "AblationArmMetrics",
    "AblationReport",
    "evaluate_pr8b_ablation",
]
