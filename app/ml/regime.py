from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Dict, Sequence

import numpy as np

from app.harness.events import DecimalCandle, RegimeSnapshot, RegimeState

REGIME_STATES: tuple[RegimeState, ...] = (
    "TREND_LOWVOL",
    "TREND_HIGHVOL",
    "MEANREV_LOWVOL",
    "MEANREV_HIGHVOL",
    "CHOP_FLAT",
    "SHOCK_EVENT",
)


@dataclass(frozen=True)
class RegimeForecast:
    """Output of the 6-state Regime & Parkinson volatility estimator."""

    dominant_regime: RegimeState
    confidence: float
    probabilities: Dict[RegimeState, float]
    parkinson_vol_now: float
    pred_vol_30m: float
    vol_zscore: float
    shock_detected: bool

    def to_regime_snapshot(
        self,
        ts: datetime,
        *,
        valid_for_seconds: int = 300,
        shock_risk_scale: float = 0.0,
        highvol_risk_scale: float = 0.65,
        chop_risk_scale: float = 0.50,
    ) -> RegimeSnapshot:
        if self.dominant_regime == "SHOCK_EVENT" or self.shock_detected:
            veto = True
            scale = max(0.0, min(1.0, shock_risk_scale))
        elif self.dominant_regime in {"TREND_HIGHVOL", "MEANREV_HIGHVOL"}:
            veto = False
            scale = max(0.0, min(1.0, highvol_risk_scale))
        elif self.dominant_regime == "CHOP_FLAT":
            veto = False
            scale = max(0.0, min(1.0, chop_risk_scale))
        else:
            veto = False
            scale = 1.0

        return RegimeSnapshot(
            regime=self.dominant_regime,
            confidence=max(0.0, min(1.0, float(self.confidence))),
            vol_zscore=float(self.vol_zscore),
            veto_active=veto,
            risk_scale=scale,
            valid_until=ts + timedelta(seconds=max(1, valid_for_seconds)),
        )


def compute_parkinson_bar_vol(bars: Sequence[DecimalCandle]) -> np.ndarray:
    """Per-bar Parkinson volatility ``sqrt(ln(H/L)^2 / (4 ln 2))`` (zero lookahead)."""
    denom = 4.0 * math.log(2.0)
    vals = np.zeros(len(bars), dtype=np.float64)
    for i, bar in enumerate(bars):
        if bar.high > 0 and bar.low > 0 and bar.high >= bar.low:
            hl = math.log(float(bar.high) / float(bar.low))
            vals[i] = math.sqrt(max(0.0, (hl * hl) / denom))
    return vals


def build_regime_feature_matrix(
    bars: Sequence[DecimalCandle],
    *,
    trend_window: int = 12,
    vol_window: int = 36,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Build strictly causal regime matrix ``[trend_strength, efficiency, vol_z, abs_ret_z]``.

    Returns ``(X, parkinson_vol, realized_vol_30m_target_helper)``.
    """
    n = len(bars)
    if n == 0:
        return np.zeros((0, 4), dtype=np.float64), np.zeros(0, dtype=np.float64), np.zeros(0, dtype=np.float64)

    closes = np.array([float(b.close) for b in bars], dtype=np.float64)
    pvol = compute_parkinson_bar_vol(bars)
    rets = np.zeros(n, dtype=np.float64)
    for i in range(1, n):
        if closes[i - 1] > 0.0 and closes[i] > 0.0:
            rets[i] = math.log(closes[i] / closes[i - 1])

    X = np.zeros((n, 4), dtype=np.float64)
    for i in range(n):
        t0 = max(0, i - trend_window + 1)
        seg_rets = rets[t0 : i + 1]
        net_move = abs(closes[i] - closes[t0])
        path_len = float(np.sum(np.abs(np.diff(closes[t0 : i + 1])))) if i > t0 else 0.0
        efficiency = (net_move / path_len) if path_len > 1e-12 else 0.0
        vol_local = float(np.std(seg_rets)) if len(seg_rets) > 1 else 0.0
        trend_z = (abs(float(np.sum(seg_rets))) / (vol_local * math.sqrt(len(seg_rets)) + 1e-9)) if len(seg_rets) > 1 else 0.0

        v0 = max(0, i - vol_window + 1)
        v_hist = pvol[v0 : i + 1]
        v_mean = float(np.mean(v_hist))
        v_std = float(np.std(v_hist))
        vol_z = ((pvol[i] - v_mean) / v_std) if v_std > 1e-9 else 0.0

        r_hist = np.abs(rets[v0 : i + 1])
        r_mean = float(np.mean(r_hist))
        r_std = float(np.std(r_hist))
        abs_ret_z = ((abs(rets[i]) - r_mean) / r_std) if r_std > 1e-9 else 0.0

        X[i, 0] = min(5.0, trend_z)
        X[i, 1] = min(1.0, max(0.0, efficiency))
        X[i, 2] = max(-5.0, min(8.0, vol_z))
        X[i, 3] = max(-3.0, min(10.0, abs_ret_z))

    # Causal rolling 6-bar RMS Parkinson volatility (30m on 5m bars)
    rolling_30m = np.zeros(n, dtype=np.float64)
    for i in range(n):
        s0 = max(0, i - 5)
        seg = pvol[s0 : i + 1]
        rolling_30m[i] = math.sqrt(float(np.mean(seg * seg)))
    return X, pvol, rolling_30m


def _logsumexp(arr: np.ndarray, axis: int = -1, keepdims: bool = False) -> np.ndarray:
    m = np.max(arr, axis=axis, keepdims=True)
    res = m + np.log(np.sum(np.exp(arr - m), axis=axis, keepdims=True) + 1e-300)
    if not keepdims:
        res = np.squeeze(res, axis=axis)
    return res


class RegimeVolEstimator:
    """Pure-NumPy 6-state Gaussian HMM + regularized Parkinson volatility forecaster.

    All scalers, HMM parameters, semantic state mappings, and volatility regression
    coefficients are fitted strictly on training-fold bars (zero future leakage).
    Inference uses strictly causal **forward filtering** (never future-peeking smoothing).
    """

    def __init__(
        self,
        *,
        n_states: int = 6,
        em_iters: int = 20,
        vol_horizon_bars: int = 6,
        shock_vol_z: float = 3.0,
        shock_ret_z: float = 3.5,
        seed: int = 42,
    ) -> None:
        if n_states != 6:
            raise ValueError("RegimeVolEstimator requires exactly 6 canonical RegimeState states")
        self.n_states = n_states
        self.em_iters = max(1, em_iters)
        self.vol_horizon_bars = max(1, vol_horizon_bars)
        self.shock_vol_z = shock_vol_z
        self.shock_ret_z = shock_ret_z
        self.seed = seed

        self._fitted = False
        self._feat_mean = np.zeros(4, dtype=np.float64)
        self._feat_std = np.ones(4, dtype=np.float64)
        self._pi = np.full(6, 1.0 / 6.0, dtype=np.float64)
        self._trans = np.full((6, 6), 1.0 / 6.0, dtype=np.float64)
        self._means = np.zeros((6, 4), dtype=np.float64)
        self._vars = np.ones((6, 4), dtype=np.float64)
        self._state_map: list[RegimeState] = list(REGIME_STATES)
        self._vol_weights = np.zeros(6, dtype=np.float64)  # [1, pvol, trend_z, eff, vol_z, abs_ret_z]
        self._last_posterior = np.full(6, 1.0 / 6.0, dtype=np.float64)

    def _log_emissions(self, Z: np.ndarray) -> np.ndarray:
        n, d = Z.shape
        out = np.zeros((n, self.n_states), dtype=np.float64)
        const = -0.5 * d * math.log(2.0 * math.pi)
        for k in range(self.n_states):
            var_k = np.maximum(self._vars[k], 1e-3)
            diff = Z - self._means[k]
            out[:, k] = const - 0.5 * float(np.sum(np.log(var_k))) - 0.5 * np.sum((diff * diff) / var_k, axis=1)
        return out

    def _assign_semantic_labels(self, means_raw: np.ndarray) -> list[RegimeState]:
        """Deterministically map 6 latent HMM centroids to canonical RegimeState labels."""
        # Columns: 0=trend_z, 1=efficiency, 2=vol_z, 3=abs_ret_z
        remaining = set(range(self.n_states))
        assigned: dict[int, RegimeState] = {}

        # 1. SHOCK_EVENT: highest joint tail score (vol_z + abs_ret_z)
        shock_idx = max(remaining, key=lambda k: float(means_raw[k, 2] + means_raw[k, 3]))
        assigned[shock_idx] = "SHOCK_EVENT"
        remaining.remove(shock_idx)

        # 2. CHOP_FLAT: lowest directional efficiency + low vol
        chop_idx = min(remaining, key=lambda k: float(means_raw[k, 1] + 0.3 * means_raw[k, 0] + 0.2 * means_raw[k, 2]))
        assigned[chop_idx] = "CHOP_FLAT"
        remaining.remove(chop_idx)

        # 3. Partition remaining 4 into HIGHVOL (top 2 vol_z) vs LOWVOL (bottom 2 vol_z)
        by_vol = sorted(remaining, key=lambda k: float(means_raw[k, 2]))
        lowvol = by_vol[:2]
        highvol = by_vol[2:]

        low_trend = max(lowvol, key=lambda k: float(means_raw[k, 0] + means_raw[k, 1]))
        low_mr = [k for k in lowvol if k != low_trend][0]
        assigned[low_trend] = "TREND_LOWVOL"
        assigned[low_mr] = "MEANREV_LOWVOL"

        high_trend = max(highvol, key=lambda k: float(means_raw[k, 0] + means_raw[k, 1]))
        high_mr = [k for k in highvol if k != high_trend][0]
        assigned[high_trend] = "TREND_HIGHVOL"
        assigned[high_mr] = "MEANREV_HIGHVOL"

        return [assigned[k] for k in range(self.n_states)]

    def fit(self, bars: Sequence[DecimalCandle]) -> "RegimeVolEstimator":
        X_raw, pvol, _ = build_regime_feature_matrix(bars)
        n = len(X_raw)
        if n < 30:
            raise ValueError(f"RegimeVolEstimator requires >= 30 training bars, got {n}")

        self._feat_mean = np.mean(X_raw, axis=0)
        self._feat_std = np.maximum(np.std(X_raw, axis=0), 1e-6)
        Z = (X_raw - self._feat_mean) / self._feat_std

        # Deterministic quantile-seeded cluster initialization (no random restarts variance)
        rng = np.random.default_rng(self.seed)
        order = np.argsort(Z[:, 2] + 0.5 * Z[:, 0])
        quant_pos = np.linspace(0, n - 1, self.n_states, dtype=int)
        self._means = Z[order[quant_pos]].copy() + rng.normal(0.0, 1e-3, size=(self.n_states, 4))
        self._vars = np.tile(np.maximum(np.var(Z, axis=0), 0.1), (self.n_states, 1))
        self._pi = np.full(self.n_states, 1.0 / self.n_states, dtype=np.float64)
        self._trans = np.full((self.n_states, self.n_states), 0.05, dtype=np.float64)
        np.fill_diagonal(self._trans, 0.75)
        self._trans /= self._trans.sum(axis=1, keepdims=True)

        # Baum-Welch EM in log-space
        for _ in range(self.em_iters):
            log_em = self._log_emissions(Z)
            log_pi = np.log(np.maximum(self._pi, 1e-12))
            log_trans = np.log(np.maximum(self._trans, 1e-12))

            log_alpha = np.zeros((n, self.n_states), dtype=np.float64)
            log_alpha[0] = log_pi + log_em[0]
            for t in range(1, n):
                log_alpha[t] = log_em[t] + _logsumexp(log_alpha[t - 1][:, None] + log_trans, axis=0)

            log_beta = np.zeros((n, self.n_states), dtype=np.float64)
            for t in range(n - 2, -1, -1):
                log_beta[t] = _logsumexp(log_trans + log_em[t + 1][None, :] + log_beta[t + 1][None, :], axis=1)

            log_gamma = log_alpha + log_beta
            log_gamma -= _logsumexp(log_gamma, axis=1, keepdims=True)
            gamma = np.exp(log_gamma)

            # Update pi & transition matrix with Dirichlet smoothing
            self._pi = np.maximum(gamma[0], 1e-6)
            self._pi /= np.sum(self._pi)

            xi_sum = np.full((self.n_states, self.n_states), 1e-3, dtype=np.float64)
            for t in range(n - 1):
                log_xi = log_alpha[t][:, None] + log_trans + log_em[t + 1][None, :] + log_beta[t + 1][None, :]
                log_xi -= _logsumexp(log_xi)
                xi_sum += np.exp(log_xi)
            self._trans = xi_sum / np.sum(xi_sum, axis=1, keepdims=True)

            # Update Gaussian diagonal parameters
            nk = np.maximum(np.sum(gamma, axis=0), 1e-6)
            self._means = (gamma.T @ Z) / nk[:, None]
            for k in range(self.n_states):
                diff = Z - self._means[k]
                self._vars[k] = np.maximum((gamma[:, k][:, None] * (diff * diff)).sum(axis=0) / nk[k], 0.05)

        means_raw = (self._means * self._feat_std) + self._feat_mean
        self._state_map = self._assign_semantic_labels(means_raw)

        # Fit Ridge forecaster for next-horizon Parkinson RMS volatility (purely causal targets)
        h = self.vol_horizon_bars
        if n > h + 10:
            rows = []
            targets = []
            for t in range(n - h):
                future_seg = pvol[t + 1 : t + 1 + h]
                y_vol = math.sqrt(float(np.mean(future_seg * future_seg)))
                rows.append([1.0, pvol[t], X_raw[t, 0], X_raw[t, 1], X_raw[t, 2], X_raw[t, 3]])
                targets.append(y_vol)
            A = np.array(rows, dtype=np.float64)
            y = np.array(targets, dtype=np.float64)
            reg = np.eye(A.shape[1], dtype=np.float64) * 1e-2
            reg[0, 0] = 0.0
            self._vol_weights = np.linalg.solve(A.T @ A + reg, A.T @ y)
        else:
            self._vol_weights = np.array([float(np.mean(pvol)), 0.0, 0.0, 0.0, 0.0, 0.0], dtype=np.float64)

        # Initialize causal forward filter state from end of training set
        self._last_posterior = self._pi.copy()
        self._fitted = True
        self.predict_sequence(bars)
        return self

    def predict_sequence(self, bars: Sequence[DecimalCandle]) -> list[RegimeForecast]:
        """Strictly causal forward-filtered regime posteriors (zero future-bar smoothing)."""
        if not self._fitted:
            raise RuntimeError("RegimeVolEstimator must be fitted before prediction")
        X_raw, pvol, _ = build_regime_feature_matrix(bars)
        if len(X_raw) == 0:
            return []

        Z = (X_raw - self._feat_mean) / self._feat_std
        log_em = self._log_emissions(Z)
        log_trans = np.log(np.maximum(self._trans, 1e-12))

        forecasts: list[RegimeForecast] = []
        log_prev = np.log(np.maximum(self._pi, 1e-12))

        for t in range(len(X_raw)):
            if t == 0:
                log_post = log_prev + log_em[t]
            else:
                log_post = log_em[t] + _logsumexp(log_prev[:, None] + log_trans, axis=0)
            log_post -= _logsumexp(log_post)
            post = np.exp(log_post)
            log_prev = log_post

            probs: Dict[RegimeState, float] = {st: 0.0 for st in REGIME_STATES}
            for k in range(self.n_states):
                probs[self._state_map[k]] += float(post[k])

            vol_z = float(X_raw[t, 2])
            abs_ret_z = float(X_raw[t, 3])
            shock = vol_z >= self.shock_vol_z or abs_ret_z >= self.shock_ret_z

            if shock:
                dominant: RegimeState = "SHOCK_EVENT"
                conf = max(probs["SHOCK_EVENT"], 0.85)
            else:
                dominant = max(REGIME_STATES, key=lambda s: probs[s])
                conf = probs[dominant]

            fv = np.array([1.0, pvol[t], X_raw[t, 0], X_raw[t, 1], X_raw[t, 2], X_raw[t, 3]], dtype=np.float64)
            pred_vol = max(1e-4, float(fv @ self._vol_weights))

            forecasts.append(
                RegimeForecast(
                    dominant_regime=dominant,
                    confidence=min(1.0, max(0.0, conf)),
                    probabilities=probs,
                    parkinson_vol_now=float(pvol[t]),
                    pred_vol_30m=pred_vol,
                    vol_zscore=vol_z,
                    shock_detected=shock,
                )
            )

        self._last_posterior = np.exp(log_prev)
        return forecasts


__all__ = [
    "REGIME_STATES",
    "RegimeForecast",
    "RegimeVolEstimator",
    "build_regime_feature_matrix",
    "compute_parkinson_bar_vol",
]
