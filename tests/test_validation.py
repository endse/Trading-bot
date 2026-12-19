from __future__ import annotations

import math
import random

from app.validation import (
    CombinatorialPurgedCV,
    PurgedKFold,
    WalkForwardOptimizer,
    circular_shift_permutation_test,
    cscv_pbo,
    deflated_sharpe_ratio,
    evaluate_7_stage_gate,
    hansen_spa_test,
    monte_carlo_friction_stress,
    norm_cdf,
    norm_ppf,
    parameter_plateau_jitter,
    sample_skew_and_raw_kurtosis,
    split_holdout_vault,
)


def test_purged_kfold_and_cpcv_10_2_structure():
    spans = [(i, i + 3) for i in range(100)]
    pkf = PurgedKFold(n_splits=5, embargo_pct=0.02, lookback_bars=2, max_hold_bars=3)
    splits = pkf.split(100, label_spans=spans)
    assert len(splits) == 5
    emb = pkf.embargo_size(100)
    assert emb == 5
    for train_idx, test_idx in splits:
        t_start, t_end = min(test_idx), max(test_idx)
        for i in train_idx:
            s0, s1 = spans[i]
            assert s1 < t_start or s0 > t_end
            assert not (t_end < i <= t_end + emb)

    cpcv = CombinatorialPurgedCV(n_blocks=10, k_test=2)
    assert cpcv.n_splits == 45
    assert cpcv.n_paths == 9
    rng = random.Random(42)
    synth_rets = [0.002 + rng.gauss(0.0, 0.004) for _ in range(500)]
    res = cpcv.evaluate_returns(synth_rets)
    assert res.n_splits == 45
    assert res.n_paths == 9
    assert len(res.path_sharpes_annualized) == 9
    assert res.losing_paths == 0
    assert res.median_sharpe_annualized > 2.0

    dev, vault = split_holdout_vault(1000, holdout_pct=0.15)
    assert dev == (0, 850) and vault == (850, 1000)


def test_dsr_guards_and_raw_kurtosis_accuracy():
    # Inverse CDF round-trip precision check
    for p in (0.01, 0.05, 0.5, 0.95, 0.99):
        assert abs(norm_cdf(norm_ppf(p)) - p) < 1e-6

    rng = random.Random(123)
    gauss = [rng.gauss(0.0, 0.01) for _ in range(5000)]
    skew, kurt_raw = sample_skew_and_raw_kurtosis(gauss)
    assert abs(skew) < 0.15
    assert abs(kurt_raw - 3.0) < 0.25  # Raw kurtosis == 3.0 (never excess 0.0!)

    # n_eff <= 1 guard must NEVER produce -inf or NaN
    r1 = deflated_sharpe_ratio(gauss[:200], n_eff=1, cross_trial_sr_var=0.05)
    assert r1.sr_star == 0.0
    assert math.isfinite(r1.dsr)
    r0 = deflated_sharpe_ratio(gauss[:200], n_eff=0, cross_trial_sr_var=0.05)
    assert r0.sr_star == 0.0
    assert math.isfinite(r0.dsr)


def test_anti_overfitting_null_gate_rejects_random_walks_and_accepts_drift():
    rng = random.Random(7)
    t_len = 600
    # 20 pure random-walk strategies (zero true alpha)
    null_matrix = [[rng.gauss(0.0, 0.01) for _ in range(t_len)] for _ in range(20)]
    null_best = max(null_matrix, key=lambda r: sum(r))
    dsr_null = deflated_sharpe_ratio(null_best, n_eff=20, cross_trial_sr_var=0.005)
    pbo_null = cscv_pbo(null_matrix, n_blocks=8, seed=7)
    spa_null = hansen_spa_test(null_matrix, n_bootstrap=500, seed=7)
    assert dsr_null.dsr < 0.95
    assert pbo_null.pbo >= 0.25
    assert spa_null.p_value > 0.05

    # Strong positive-drift strategy set passes cleanly
    drift_matrix = [[0.0025 + rng.gauss(0.0, 0.005) for _ in range(1300)]]
    drift_matrix.extend([[rng.gauss(0.0, 0.008) for _ in range(1300)] for _ in range(7)])
    cpcv = CombinatorialPurgedCV(n_blocks=10, k_test=2).evaluate_returns(drift_matrix[0])
    wfo = WalkForwardOptimizer(is_window=126, oos_window=42).evaluate(drift_matrix[0])
    dsr_ok = deflated_sharpe_ratio(drift_matrix[0], n_eff=8, cross_trial_sr_var=0.002)
    pbo_ok = cscv_pbo(drift_matrix, n_blocks=8, seed=7)
    spa_ok = hansen_spa_test(drift_matrix, n_bootstrap=500, seed=7)

    # Strong timing correlation on an aperiodic signal passes circular-shift permutation test
    pos = [1.0 if rng.random() > 0.5 else -1.0 for _ in range(300)]
    rets = [p * 0.005 + rng.gauss(0.0, 0.002) for p in pos]
    perm_p = circular_shift_permutation_test(pos, rets, n_perms=300, seed=7)

    trades_bps = [60.0 + rng.gauss(0.0, 12.0) for _ in range(120)]
    stress = monte_carlo_friction_stress(trades_bps, cost_mult=1.5, n_draws=1000, seed=7)
    plateau = parameter_plateau_jitter({"a": 1.0, "b": 2.0}, lambda p: 1.0 - abs(p["a"] - 1.0), jitter_pct=0.10, n_draws=100)

    report = evaluate_7_stage_gate(
        purged_kfold_passed=True,
        cpcv=cpcv,
        wfo=wfo,
        dsr=dsr_ok,
        pbo=pbo_ok,
        spa=spa_ok,
        perm_p_value=perm_p,
        stress_15x=stress,
        plateau=plateau,
        min_observations=1250,
    )
    assert report.passed_all_7_stages is True
    assert report.failed_stages == ()
    assert stress.profitable_ratio >= 0.80
    assert plateau.profitable_ratio >= 0.80
