from __future__ import annotations

import math
import random
from dataclasses import dataclass
from itertools import combinations
from typing import List, Sequence, Tuple

EULER_MASCHERONI = 0.5772156649015329


@dataclass(frozen=True)
class DSRResult:
    sr_per_period: float
    sr_star: float
    sr_std: float
    skew: float
    kurtosis_raw: float
    n_eff: int
    dsr: float
    min_trl: float
    t_obs: int


@dataclass(frozen=True)
class PBOResult:
    pbo: float
    loss_given_is_winner: float
    n_combinations: int
    logits: tuple[float, ...]


@dataclass(frozen=True)
class SPAResult:
    t_stat: float
    p_value: float
    rw_adjusted_p_values: tuple[float, ...]
    n_bootstrap: int
    avg_block_len: float


def norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def norm_ppf(p: float) -> float:
    """Inverse standard normal CDF (Acklam rational approximation)."""
    if p <= 0.0 or p >= 1.0:
        raise ValueError(f"p must lie strictly inside (0, 1), got {p}")
    a = (
        -3.969683028665376e01,
        2.209460984245205e02,
        -2.759285104469687e02,
        1.383577518672690e02,
        -3.066479806614716e01,
        2.506628277459239e00,
    )
    b = (
        -5.447609879822406e01,
        1.615858368580409e02,
        -1.556989798598866e02,
        6.680131188771972e01,
        -1.328068155288572e01,
    )
    c = (
        -7.784894002430293e-03,
        -3.223964580411365e-01,
        -2.400758277161838e00,
        -2.549732539343734e00,
        4.374664141464968e00,
        2.938163982698783e00,
    )
    d = (
        7.784695709041462e-03,
        3.224671290700398e-01,
        2.445134137142996e00,
        3.754408661907416e00,
    )
    plow = 0.02425
    phigh = 1.0 - plow
    if p < plow:
        q = math.sqrt(-2.0 * math.log(p))
        return (((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / (
            (((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1.0
        )
    if p <= phigh:
        q = p - 0.5
        r = q * q
        return (
            (((((a[0] * r + a[1]) * r + a[2]) * r + a[3]) * r + a[4]) * r + a[5]) * q
        ) / (((((b[0] * r + b[1]) * r + b[2]) * r + b[3]) * r + b[4]) * r + 1.0)
    q = math.sqrt(-2.0 * math.log(1.0 - p))
    return -(((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / (
        (((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1.0
    )


def per_period_sharpe(returns: Sequence[float]) -> float:
    """Compute strictly per-period Sharpe ratio (NEVER annualized)."""
    n = len(returns)
    if n < 2:
        return 0.0
    mean_r = sum(returns) / n
    var_r = sum((r - mean_r) ** 2 for r in returns) / (n - 1)
    std_r = math.sqrt(var_r)
    if std_r <= 1e-12:
        return 0.0
    return mean_r / std_r


def sample_skew_and_raw_kurtosis(returns: Sequence[float]) -> Tuple[float, float]:
    """Return (skewness, raw_kurtosis) where Gaussian raw kurtosis == 3.0."""
    n = len(returns)
    if n < 3:
        return 0.0, 3.0
    mu = sum(returns) / n
    diffs = [r - mu for r in returns]
    m2 = sum(d * d for d in diffs) / n
    if m2 <= 1e-24:
        return 0.0, 3.0
    m3 = sum(d * d * d for d in diffs) / n
    m4 = sum(d * d * d * d for d in diffs) / n
    skew = m3 / (m2 ** 1.5)
    kurt_raw = m4 / (m2 * m2)
    return skew, kurt_raw


def deflated_sharpe_ratio(
    returns: Sequence[float],
    *,
    n_eff: int = 1,
    cross_trial_sr_var: float = 0.0,
    alpha: float = 0.05,
) -> DSRResult:
    """Stage 4: Deflated Sharpe Ratio & MinTRL (Bailey & Lopez de Prado, 2014).

    Guards ``n_eff <= 1 -> sr_star = 0.0`` (reduces cleanly to PSR with no -inf).
    """
    t_obs = len(returns)
    sr_hat = per_period_sharpe(returns)
    skew, kurt_raw = sample_skew_and_raw_kurtosis(returns)

    if t_obs < 2:
        return DSRResult(sr_hat, 0.0, math.inf, skew, kurt_raw, max(1, n_eff), 0.0, math.inf, t_obs)

    var_factor = max(1e-12, 1.0 - skew * sr_hat + ((kurt_raw - 1.0) / 4.0) * (sr_hat * sr_hat))
    sr_std = math.sqrt(var_factor / (t_obs - 1))

    eff_n = int(n_eff)
    if eff_n <= 1 or cross_trial_sr_var <= 0.0:
        sr_star = 0.0
    else:
        p1 = min(1.0 - 1e-12, max(1e-12, 1.0 - 1.0 / eff_n))
        p2 = min(1.0 - 1e-12, max(1e-12, 1.0 - 1.0 / (eff_n * math.e)))
        sr_star = math.sqrt(cross_trial_sr_var) * (
            (1.0 - EULER_MASCHERONI) * norm_ppf(p1) + EULER_MASCHERONI * norm_ppf(p2)
        )

    z_stat = (sr_hat - sr_star) / sr_std if sr_std > 1e-12 else 0.0
    dsr = norm_cdf(z_stat)

    z_alpha = norm_ppf(1.0 - alpha)
    if sr_hat > sr_star:
        min_trl = 1.0 + var_factor * ((z_alpha / (sr_hat - sr_star)) ** 2)
    else:
        min_trl = math.inf

    return DSRResult(
        sr_per_period=sr_hat,
        sr_star=sr_star,
        sr_std=sr_std,
        skew=skew,
        kurtosis_raw=kurt_raw,
        n_eff=max(1, eff_n),
        dsr=dsr,
        min_trl=min_trl,
        t_obs=t_obs,
    )


def cscv_pbo(
    strategy_returns_matrix: Sequence[Sequence[float]],
    *,
    n_blocks: int = 8,
    max_combinations: int = 400,
    seed: int = 42,
) -> PBOResult:
    """Stage 5: Probability of Backtest Overfitting via CSCV (Bailey et al., 2017)."""
    m = len(strategy_returns_matrix)
    if m < 2:
        raise ValueError("CSCV PBO requires at least 2 strategies")
    t_len = len(strategy_returns_matrix[0])
    if any(len(row) != t_len for row in strategy_returns_matrix):
        raise ValueError("All strategy return series must have identical length")
    if n_blocks < 4 or n_blocks % 2 != 0:
        raise ValueError("n_blocks must be an even integer >= 4")
    if t_len < n_blocks:
        raise ValueError(f"Return series length ({t_len}) < n_blocks ({n_blocks})")

    block_size = t_len // n_blocks
    usable_t = block_size * n_blocks
    blocks: List[List[Tuple[float, ...]]] = []
    for b in range(n_blocks):
        a = b * block_size
        z = a + block_size if b < n_blocks - 1 else usable_t
        blocks.append([tuple(strategy_returns_matrix[s][a:z]) for s in range(m)])

    half = n_blocks // 2
    all_combos = list(combinations(range(n_blocks), half))
    if len(all_combos) > max_combinations:
        rng = random.Random(seed)
        all_combos = rng.sample(all_combos, max_combinations)

    logits: List[float] = []
    oos_losses = 0
    for is_ids in all_combos:
        is_set = set(is_ids)
        oos_ids = [b for b in range(n_blocks) if b not in is_set]

        is_srs: List[float] = []
        oos_srs: List[float] = []
        for s in range(m):
            is_series: List[float] = []
            oos_series: List[float] = []
            for b in is_ids:
                is_series.extend(blocks[b][s])
            for b in oos_ids:
                oos_series.extend(blocks[b][s])
            is_srs.append(per_period_sharpe(is_series))
            oos_srs.append(per_period_sharpe(oos_series))

        winner = max(range(m), key=lambda idx: is_srs[idx])
        winner_oos = oos_srs[winner]
        if winner_oos <= 0.0:
            oos_losses += 1
        # Average rank for ties so zero-variance blocks never falsely bias winner
        less_count = sum(1 for x in oos_srs if x < winner_oos)
        eq_count = sum(1 for x in oos_srs if x == winner_oos)
        rank = less_count + (eq_count + 1) / 2.0
        omega = min(1.0 - 1e-9, max(1e-9, rank / (m + 1.0)))
        logits.append(math.log(omega / (1.0 - omega)))

    pbo = sum(1 for lam in logits if lam <= 0.0) / len(logits)
    loss_prob = oos_losses / len(logits)
    return PBOResult(
        pbo=pbo,
        loss_given_is_winner=loss_prob,
        n_combinations=len(logits),
        logits=tuple(logits),
    )


def _stationary_bootstrap_indices(t_len: int, prob_new: float, rng: random.Random) -> List[int]:
    idx: List[int] = []
    cur = rng.randrange(t_len)
    for _ in range(t_len):
        idx.append(cur)
        if rng.random() < prob_new:
            cur = rng.randrange(t_len)
        else:
            cur = (cur + 1) % t_len
    return idx


def hansen_spa_test(
    excess_returns_matrix: Sequence[Sequence[float]],
    *,
    n_bootstrap: int = 2000,
    seed: int = 42,
    avg_block_len: float | None = None,
) -> SPAResult:
    """Stage 6: Hansen (2005) SPA test + Romano-Wolf StepM FWER adjusted p-values."""
    k = len(excess_returns_matrix)
    if k < 1:
        raise ValueError("excess_returns_matrix must contain at least 1 strategy")
    t_len = len(excess_returns_matrix[0])
    if t_len < 5:
        raise ValueError("Need at least 5 observations for SPA test")
    if any(len(row) != t_len for row in excess_returns_matrix):
        raise ValueError("All excess return series must have equal length")

    blk_len = avg_block_len if avg_block_len is not None else max(1.0, t_len ** (1.0 / 3.0))
    prob_new = min(1.0, max(1e-6, 1.0 / blk_len))
    rng = random.Random(seed)

    means = [sum(row) / t_len for row in excess_returns_matrix]
    omegas: List[float] = []
    for i, row in enumerate(excess_returns_matrix):
        mu = means[i]
        var = sum((r - mu) ** 2 for r in row) / (t_len - 1)
        omegas.append(max(1e-12, math.sqrt(var)))

    sqrt_t = math.sqrt(t_len)
    t_indiv = [sqrt_t * means[i] / omegas[i] for i in range(k)]
    t_obs = max(0.0, max(t_indiv))

    thresh = math.sqrt(2.0 * math.log(max(1.01, math.log(max(3.0, float(t_len))))))
    mu_c = [means[i] if t_indiv[i] <= -thresh else 0.0 for i in range(k)]
    # Centered excess returns under consistent SPA null
    centered = [[excess_returns_matrix[i][t] - means[i] + mu_c[i] for t in range(t_len)] for i in range(k)]
    rw_null = [[excess_returns_matrix[i][t] - means[i] for t in range(t_len)] for i in range(k)]

    boot_spa_exceed = 0
    # Store bootstrap t-stats for Romano-Wolf StepM
    rw_boot_stats: List[List[float]] = [[] for _ in range(k)]

    for _ in range(n_bootstrap):
        b_idx = _stationary_bootstrap_indices(t_len, prob_new, rng)
        max_spa = 0.0
        for i in range(k):
            c_row = centered[i]
            n_row = rw_null[i]
            c_mean = sum(c_row[j] for j in b_idx) / t_len
            n_mean = sum(n_row[j] for j in b_idx) / t_len
            st_c = sqrt_t * c_mean / omegas[i]
            if st_c > max_spa:
                max_spa = st_c
            rw_boot_stats[i].append(sqrt_t * n_mean / omegas[i])
        if max_spa >= t_obs:
            boot_spa_exceed += 1

    p_spa = (boot_spa_exceed + 1.0) / (n_bootstrap + 1.0) if t_obs > 0.0 else 1.0

    # Romano-Wolf StepM sequential adjusted p-values (descending t_indiv)
    order = sorted(range(k), key=lambda idx: t_indiv[idx], reverse=True)
    rw_p = [1.0] * k
    remaining = list(order)
    prev_p = 0.0
    for idx in order:
        obs_i = t_indiv[idx]
        exceed = 0
        for b in range(n_bootstrap):
            if max(rw_boot_stats[r][b] for r in remaining) >= obs_i:
                exceed += 1
        raw_p = (exceed + 1.0) / (n_bootstrap + 1.0)
        adj_p = max(prev_p, raw_p)
        rw_p[idx] = min(1.0, adj_p)
        prev_p = rw_p[idx]
        remaining.remove(idx)

    return SPAResult(
        t_stat=t_obs,
        p_value=p_spa,
        rw_adjusted_p_values=tuple(rw_p),
        n_bootstrap=n_bootstrap,
        avg_block_len=blk_len,
    )


def circular_shift_permutation_test(
    positions: Sequence[float],
    asset_returns: Sequence[float],
    *,
    n_perms: int = 1000,
    seed: int = 42,
) -> float:
    """Return circular-shift permutation p-value verifying timing edge > random shift."""
    n = len(positions)
    if n < 3 or len(asset_returns) != n:
        raise ValueError("positions and asset_returns must have equal length >= 3")
    obs = sum(p * r for p, r in zip(positions, asset_returns)) / n
    rng = random.Random(seed)
    exceed = 0
    for _ in range(n_perms):
        shift = rng.randrange(1, n)
        perm_val = sum(positions[(i - shift) % n] * asset_returns[i] for i in range(n)) / n
        if perm_val >= obs:
            exceed += 1
    return (exceed + 1.0) / (n_perms + 1.0)
