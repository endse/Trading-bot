from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Literal, Mapping, Protocol, Sequence

import numpy as np

from app.harness.events import FeatureSnapshot, MarketEvent, OrderIntent, PortfolioView, RegimeSnapshot
from app.harness.features import ML_FEATURE_NAMES, extract_ml_feature_vector
from app.validation.cv import PurgedKFold

ModelTypeLiteral = Literal["lightgbm", "double_ensemble"]
CalibrationLiteral = Literal["platt", "isotonic", "none"]


@dataclass(frozen=True)
class MetaLabelerConfig:
    """Hyperparameters and anti-overfitting defaults for PR-8a Meta-Labeler."""

    model_type: ModelTypeLiteral = "lightgbm"
    calibration: CalibrationLiteral = "platt"
    n_cv_splits: int = 5
    embargo_pct: float = 0.02
    max_hold_bars: int = 12
    prob_threshold: float = 0.55
    min_cost_mult: float = 3.0
    # Regularized shallow LightGBM defaults tailored for noisy intraday equities
    n_estimators: int = 80
    learning_rate: float = 0.05
    num_leaves: int = 15
    max_depth: int = 4
    min_child_samples: int = 20
    subsample: float = 0.8
    colsample_bytree: float = 0.8
    reg_alpha: float = 0.5
    reg_lambda: float = 2.0
    # Qlib DoubleEnsemble settings (used when model_type == "double_ensemble")
    ensemble_rounds: int = 3
    sr_decay: float = 0.5
    fs_ratio: float = 0.8
    seed: int = 42

    def __post_init__(self) -> None:
        if not (0.0 <= self.prob_threshold <= 1.0):
            raise ValueError(f"prob_threshold must be within [0, 1], got {self.prob_threshold}")
        if self.min_cost_mult < 3.0:
            raise ValueError(f"min_cost_mult must be >= 3.0 per D1 cost hurdle, got {self.min_cost_mult}")
        if self.n_cv_splits < 2:
            raise ValueError("n_cv_splits must be >= 2")
        if self.ensemble_rounds < 2:
            raise ValueError("ensemble_rounds must be >= 2")
        if not (0.3 <= self.fs_ratio <= 1.0):
            raise ValueError("fs_ratio must be within [0.3, 1.0]")


@dataclass(frozen=True)
class CalibrationMetrics:
    brier_score: float
    log_loss: float
    ece: float
    roc_auc: float | None
    n_samples: int
    positive_rate: float


@dataclass(frozen=True)
class MetaFitSummary:
    model_type: ModelTypeLiteral
    calibration: CalibrationLiteral
    feature_names: tuple[str, ...]
    oof_raw_metrics: CalibrationMetrics
    oof_calibrated_metrics: CalibrationMetrics
    n_train: int


class MetaProbabilityPredictor(Protocol):
    feature_names: tuple[str, ...]

    def predict_proba_vector(self, features: Mapping[str, float]) -> float: ...


def compute_ece(y_true: Sequence[int] | np.ndarray, y_prob: Sequence[float] | np.ndarray, *, n_bins: int = 10) -> float:
    """Expected Calibration Error (ECE) over equal-width probability bins."""
    yt = np.asarray(y_true, dtype=np.float64)
    yp = np.clip(np.asarray(y_prob, dtype=np.float64), 0.0, 1.0)
    if len(yt) == 0:
        return 0.0
    bins = np.linspace(0.0, 1.0, max(2, n_bins) + 1)
    ece = 0.0
    n = float(len(yt))
    for i in range(len(bins) - 1):
        lo, hi = bins[i], bins[i + 1]
        if i == len(bins) - 2:
            mask = (yp >= lo) & (yp <= hi)
        else:
            mask = (yp >= lo) & (yp < hi)
        count = int(np.sum(mask))
        if count == 0:
            continue
        acc = float(np.mean(yt[mask]))
        conf = float(np.mean(yp[mask]))
        ece += (count / n) * abs(acc - conf)
    return float(ece)


def evaluate_probabilities(
    y_true: Sequence[int] | np.ndarray,
    y_prob: Sequence[float] | np.ndarray,
    *,
    n_bins: int = 10,
) -> CalibrationMetrics:
    yt = np.asarray(y_true, dtype=np.float64)
    yp = np.clip(np.asarray(y_prob, dtype=np.float64), 1e-6, 1.0 - 1e-6)
    if len(yt) == 0:
        return CalibrationMetrics(0.0, 0.0, 0.0, None, 0, 0.0)
    brier = float(np.mean((yp - yt) ** 2))
    logloss = float(-np.mean(yt * np.log(yp) + (1.0 - yt) * np.log(1.0 - yp)))
    ece = compute_ece(yt, yp, n_bins=n_bins)
    auc: float | None = None
    if len(np.unique(yt)) == 2:
        from sklearn.metrics import roc_auc_score

        auc = float(roc_auc_score(yt, yp))
    return CalibrationMetrics(
        brier_score=brier,
        log_loss=logloss,
        ece=ece,
        roc_auc=auc,
        n_samples=len(yt),
        positive_rate=float(np.mean(yt)),
    )


def _apply_calibrator_dict(probs: np.ndarray, cal: Mapping[str, Any]) -> np.ndarray:
    p = np.clip(np.asarray(probs, dtype=np.float64), 1e-6, 1.0 - 1e-6)
    kind = cal.get("kind", "none")
    if kind == "platt":
        coef = float(cal["coef"])
        intercept = float(cal["intercept"])
        logits = np.log(p / (1.0 - p))
        z = np.clip(coef * logits + intercept, -30.0, 30.0)
        return 1.0 / (1.0 + np.exp(-z))
    if kind == "isotonic":
        xs = np.asarray(cal["x_thresholds"], dtype=np.float64)
        ys = np.asarray(cal["y_thresholds"], dtype=np.float64)
        return np.clip(np.interp(p, xs, ys), 0.0, 1.0)
    return p


def _fit_calibrator_dict(
    oof_probs: np.ndarray,
    y_true: np.ndarray,
    kind: CalibrationLiteral,
) -> dict[str, Any]:
    if kind == "none" or len(np.unique(y_true)) < 2 or len(y_true) < 10:
        return {"kind": "none"}
    p = np.clip(oof_probs, 1e-6, 1.0 - 1e-6)
    if kind == "platt":
        from sklearn.linear_model import LogisticRegression

        logits = np.log(p / (1.0 - p)).reshape(-1, 1)
        lr = LogisticRegression(solver="lbfgs")
        lr.fit(logits, y_true)
        return {
            "kind": "platt",
            "coef": float(lr.coef_[0, 0]),
            "intercept": float(lr.intercept_[0]),
        }
    from sklearn.isotonic import IsotonicRegression

    iso = IsotonicRegression(y_min=0.0, y_max=1.0, out_of_bounds="clip")
    iso.fit(p, y_true)
    return {
        "kind": "isotonic",
        "x_thresholds": [float(v) for v in iso.X_thresholds_],
        "y_thresholds": [float(v) for v in iso.y_thresholds_],
    }


def _make_lgbm_classifier(cfg: MetaLabelerConfig, *, seed: int) -> Any:
    import lightgbm as lgb

    return lgb.LGBMClassifier(
        objective="binary",
        n_estimators=cfg.n_estimators,
        learning_rate=cfg.learning_rate,
        num_leaves=cfg.num_leaves,
        max_depth=cfg.max_depth,
        min_child_samples=cfg.min_child_samples,
        subsample=cfg.subsample,
        subsample_freq=1,
        colsample_bytree=cfg.colsample_bytree,
        reg_alpha=cfg.reg_alpha,
        reg_lambda=cfg.reg_lambda,
        random_state=seed,
        n_jobs=1,
        verbose=-1,
    )


def _fit_single_or_ensemble(
    X: np.ndarray,
    y: np.ndarray,
    sample_weight: np.ndarray,
    cfg: MetaLabelerConfig,
    *,
    seed_offset: int = 0,
) -> tuple[list[Any], list[list[int]]]:
    """Fit either a single LightGBM or a Qlib-style DoubleEnsemble (SR + FS)."""
    n_samples, n_features = X.shape
    if cfg.model_type == "lightgbm":
        clf = _make_lgbm_classifier(cfg, seed=cfg.seed + seed_offset)
        clf.fit(X, y, sample_weight=sample_weight)
        return [clf], [list(range(n_features))]

    # Qlib DoubleEnsemble (Zhang et al., ICDM 2020): iterative Sample Reweighting + Feature Selection
    rng = np.random.default_rng(cfg.seed + seed_offset)
    models: list[Any] = []
    feat_subsets: list[list[int]] = []
    sr_weights = sample_weight.astype(np.float64).copy()
    all_cols = np.arange(n_features)
    k_cols = max(1, int(round(n_features * cfg.fs_ratio)))
    cum_probs = np.zeros(n_samples, dtype=np.float64)
    prev_loss = np.full(n_samples, math.log(2.0), dtype=np.float64)

    for r in range(cfg.ensemble_rounds):
        if r == 0 or not models:
            selected = sorted(all_cols.tolist())
        else:
            # Estimate feature importance from previous sub-model and sample subspace
            imp = np.zeros(n_features, dtype=np.float64)
            for m, cols in zip(models, feat_subsets):
                raw_imp = np.asarray(m.feature_importances_, dtype=np.float64)
                for c_idx, val in zip(cols, raw_imp):
                    imp[c_idx] += val
            imp_sum = float(np.sum(imp))
            if imp_sum <= 1e-9:
                probs = np.full(n_features, 1.0 / n_features, dtype=np.float64)
            else:
                # Smooth importance probabilities so lower-rank features remain explorable
                probs = 0.5 * (imp / imp_sum) + 0.5 * (1.0 / n_features)
                probs /= np.sum(probs)
            selected = sorted(rng.choice(all_cols, size=k_cols, replace=False, p=probs).tolist())

        # Normalize sample weights to unit mean for training stability
        w_mean = float(np.mean(sr_weights))
        fit_w = (sr_weights / w_mean) if w_mean > 1e-12 else np.ones(n_samples, dtype=np.float64)

        clf = _make_lgbm_classifier(cfg, seed=cfg.seed + seed_offset + r * 17)
        clf.fit(X[:, selected], y, sample_weight=fit_w)
        models.append(clf)
        feat_subsets.append(selected)

        # Update SR weights based on ensemble probability loss trajectory (down-weight extreme noise)
        pred_r = np.clip(clf.predict_proba(X[:, selected])[:, 1], 1e-6, 1.0 - 1e-6)
        cum_probs = (cum_probs * r + pred_r) / float(r + 1)
        curr_loss = -(y * np.log(cum_probs) + (1.0 - y) * np.log(1.0 - cum_probs))
        # High persistent loss ratio gets smoothly tempered (anti-label-noise)
        loss_norm = curr_loss / (float(np.mean(curr_loss)) + 1e-9)
        improvement = np.maximum(0.0, prev_loss - curr_loss)
        sr_weights = sample_weight * (1.0 / (1.0 + cfg.sr_decay * loss_norm)) * (1.0 + 0.25 * improvement)
        prev_loss = curr_loss

    return models, feat_subsets


def _predict_raw_ensemble(models: Sequence[Any], feat_subsets: Sequence[Sequence[int]], X: np.ndarray) -> np.ndarray:
    if not models:
        return np.full(len(X), 0.5, dtype=np.float64)
    acc = np.zeros(len(X), dtype=np.float64)
    for m, cols in zip(models, feat_subsets):
        acc += np.asarray(m.predict_proba(X[:, list(cols)])[:, 1], dtype=np.float64)
    return np.clip(acc / float(len(models)), 0.0, 1.0)


def _impute_with_medians(X: np.ndarray, medians: np.ndarray) -> np.ndarray:
    out = X.astype(np.float64, copy=True)
    bad = ~np.isfinite(out)
    if np.any(bad):
        rows, cols = np.where(bad)
        out[rows, cols] = medians[cols]
    return out


class MetaLabeler:
    """Calibrated LightGBM / Qlib DoubleEnsemble Meta-Labeler with ONNX export.

    Anti-leakage guarantees:
    - Feature medians and probability calibrators are fitted **strictly** inside CV training folds.
    - Final calibrator (Platt or Isotonic) is trained solely on purged/embargoed OOF predictions.
    """

    def __init__(
        self,
        config: MetaLabelerConfig | None = None,
        *,
        feature_names: Sequence[str] = ML_FEATURE_NAMES,
    ) -> None:
        self.config = config or MetaLabelerConfig()
        self.feature_names: tuple[str, ...] = tuple(feature_names)
        self._fitted = False
        self._medians = np.zeros(len(self.feature_names), dtype=np.float64)
        self._models: list[Any] = []
        self._feat_subsets: list[list[int]] = []
        self._calibrator: dict[str, Any] = {"kind": "none"}
        self._summary: MetaFitSummary | None = None

    @property
    def summary(self) -> MetaFitSummary | None:
        return self._summary

    def fit(
        self,
        X: np.ndarray | Sequence[Sequence[float]],
        y: np.ndarray | Sequence[int],
        *,
        label_spans: Sequence[tuple[int, int]] | None = None,
        sample_weight: np.ndarray | Sequence[float] | None = None,
    ) -> MetaFitSummary:
        X_arr = np.asarray(X, dtype=np.float64)
        y_arr = np.asarray(y, dtype=np.int64)
        if X_arr.ndim != 2:
            raise ValueError(f"Expected 2D feature matrix, got shape {X_arr.shape}")
        if X_arr.shape[1] != len(self.feature_names):
            raise ValueError(f"Feature width mismatch: got {X_arr.shape[1]}, expected {len(self.feature_names)}")
        if len(y_arr) != len(X_arr):
            raise ValueError("X and y length mismatch")
        if len(np.unique(y_arr)) < 2:
            raise ValueError("MetaLabeler requires both classes (0 and 1) in training labels")

        n = len(X_arr)
        w_arr = (
            np.asarray(sample_weight, dtype=np.float64)
            if sample_weight is not None
            else np.ones(n, dtype=np.float64)
        )
        if len(w_arr) != n:
            raise ValueError("sample_weight length mismatch")

        # 1. Purged & Embargoed OOF probability generation for leak-free calibration
        cv = PurgedKFold(
            n_splits=min(self.config.n_cv_splits, max(2, n // 10)),
            embargo_pct=self.config.embargo_pct,
            max_hold_bars=self.config.max_hold_bars,
        )
        splits = cv.split(n, label_spans=label_spans)
        oof_raw = np.full(n, np.nan, dtype=np.float64)

        for fold_idx, (tr_idx, te_idx) in enumerate(splits):
            if not tr_idx or not te_idx:
                continue
            y_tr = y_arr[tr_idx]
            if len(np.unique(y_tr)) < 2:
                oof_raw[te_idx] = float(np.mean(y_tr))
                continue
            med_tr = np.nanmedian(np.where(np.isfinite(X_arr[tr_idx]), X_arr[tr_idx], np.nan), axis=0)
            med_tr = np.where(np.isfinite(med_tr), med_tr, 0.0)
            X_tr = _impute_with_medians(X_arr[tr_idx], med_tr)
            X_te = _impute_with_medians(X_arr[te_idx], med_tr)
            fold_models, fold_subsets = _fit_single_or_ensemble(
                X_tr, y_tr, w_arr[tr_idx], self.config, seed_offset=fold_idx * 101
            )
            oof_raw[te_idx] = _predict_raw_ensemble(fold_models, fold_subsets, X_te)

        valid_mask = np.isfinite(oof_raw)
        if not np.any(valid_mask):
            raise RuntimeError("No valid out-of-fold predictions produced; check dataset size and embargo settings")
        oof_y = y_arr[valid_mask]
        oof_p = oof_raw[valid_mask]

        raw_metrics = evaluate_probabilities(oof_y, oof_p)
        calibrator = _fit_calibrator_dict(oof_p, oof_y, self.config.calibration)
        oof_cal = _apply_calibrator_dict(oof_p, calibrator)
        cal_metrics = evaluate_probabilities(oof_y, oof_cal)

        # 2. Refit production model(s) on full training set with train-only medians
        med_full = np.nanmedian(np.where(np.isfinite(X_arr), X_arr, np.nan), axis=0)
        self._medians = np.where(np.isfinite(med_full), med_full, 0.0)
        X_full = _impute_with_medians(X_arr, self._medians)
        self._models, self._feat_subsets = _fit_single_or_ensemble(X_full, y_arr, w_arr, self.config, seed_offset=0)
        self._calibrator = calibrator
        self._fitted = True
        self._summary = MetaFitSummary(
            model_type=self.config.model_type,
            calibration=self.config.calibration,
            feature_names=self.feature_names,
            oof_raw_metrics=raw_metrics,
            oof_calibrated_metrics=cal_metrics,
            n_train=n,
        )
        return self._summary

    def predict_proba(self, X: np.ndarray | Sequence[Sequence[float]]) -> np.ndarray:
        if not self._fitted:
            raise RuntimeError("MetaLabeler must be fitted before predict_proba")
        X_arr = np.asarray(X, dtype=np.float64)
        if X_arr.ndim == 1:
            X_arr = X_arr.reshape(1, -1)
        X_imp = _impute_with_medians(X_arr, self._medians)
        raw = _predict_raw_ensemble(self._models, self._feat_subsets, X_imp)
        return _apply_calibrator_dict(raw, self._calibrator)

    def predict_proba_vector(self, features: Mapping[str, float]) -> float:
        row = np.array([[float(features.get(name, float("nan"))) for name in self.feature_names]], dtype=np.float64)
        return float(self.predict_proba(row)[0])

    def should_trade(self, prob_net_win: float, *, expected_edge_bps: float, rt_cost_bps: float) -> bool:
        """Force CASH whenever calibrated probability or expected edge misses hurdle."""
        if prob_net_win < self.config.prob_threshold:
            return False
        if expected_edge_bps < self.config.min_cost_mult * rt_cost_bps:
            return False
        return True

    def export_onnx(self, output_dir: str | Path, *, model_prefix: str = "meta_labeler") -> Path:
        """Export fitted LightGBM / DoubleEnsemble models to ONNX + JSON metadata sidecar."""
        if not self._fitted:
            raise RuntimeError("MetaLabeler must be fitted before export_onnx")
        from onnxmltools import convert_lightgbm
        from onnxmltools.convert.common.data_types import FloatTensorType

        out_dir = Path(output_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        model_entries: list[dict[str, Any]] = []

        for idx, (clf, cols) in enumerate(zip(self._models, self._feat_subsets)):
            onnx_name = f"{model_prefix}_{idx}.onnx"
            onnx_path = out_dir / onnx_name
            initial_type = [("float_input", FloatTensorType([None, len(cols)]))]
            onnx_model = convert_lightgbm(
                clf.booster_,
                initial_types=initial_type,
                target_opset=15,
                zipmap=False,
            )
            onnx_path.write_bytes(onnx_model.SerializeToString())
            model_entries.append({"file": onnx_name, "feature_indices": [int(c) for c in cols]})

        meta_path = out_dir / f"{model_prefix}.meta.json"
        payload = {
            "feature_names": list(self.feature_names),
            "medians": [float(m) for m in self._medians],
            "calibrator": self._calibrator,
            "config": asdict(self.config),
            "models": model_entries,
        }
        meta_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        return meta_path


class OnnxMetaLabeler:
    """CPU ONNX Runtime serving wrapper preserving exact train/serve parity."""

    def __init__(self, metadata_path: str | Path) -> None:
        import onnxruntime as ort

        meta_file = Path(metadata_path)
        data = json.loads(meta_file.read_text(encoding="utf-8"))
        self.feature_names: tuple[str, ...] = tuple(data["feature_names"])
        self._medians = np.asarray(data["medians"], dtype=np.float64)
        self._calibrator: dict[str, Any] = dict(data["calibrator"])
        self.prob_threshold: float = float(data["config"]["prob_threshold"])
        self.min_cost_mult: float = float(data["config"]["min_cost_mult"])
        self.model_type: str = str(data["config"]["model_type"])

        base_dir = meta_file.parent
        self._sessions: list[tuple[Any, str, list[int]]] = []
        for entry in data["models"]:
            onnx_path = base_dir / str(entry["file"])
            sess = ort.InferenceSession(str(onnx_path), providers=["CPUExecutionProvider"])
            input_name = sess.get_inputs()[0].name
            self._sessions.append((sess, input_name, [int(i) for i in entry["feature_indices"]]))

    def predict_proba(self, X: np.ndarray | Sequence[Sequence[float]]) -> np.ndarray:
        X_arr = np.asarray(X, dtype=np.float64)
        if X_arr.ndim == 1:
            X_arr = X_arr.reshape(1, -1)
        if X_arr.shape[1] != len(self.feature_names):
            raise ValueError(f"Feature width mismatch: got {X_arr.shape[1]}, expected {len(self.feature_names)}")
        X_imp = _impute_with_medians(X_arr, self._medians).astype(np.float32)

        acc = np.zeros(len(X_imp), dtype=np.float64)
        for sess, input_name, cols in self._sessions:
            sub = np.ascontiguousarray(X_imp[:, cols], dtype=np.float32)
            outputs = sess.run(None, {input_name: sub})
            # LightGBM ONNX output[1] is float probability matrix [N, 2] when zipmap=False
            probs_mat = np.asarray(outputs[1], dtype=np.float64)
            acc += probs_mat[:, 1] if probs_mat.ndim == 2 and probs_mat.shape[1] >= 2 else probs_mat.reshape(-1)
        raw = np.clip(acc / float(max(1, len(self._sessions))), 0.0, 1.0)
        return _apply_calibrator_dict(raw, self._calibrator)

    def predict_proba_vector(self, features: Mapping[str, float]) -> float:
        row = np.array([[float(features.get(name, float("nan"))) for name in self.feature_names]], dtype=np.float64)
        return float(self.predict_proba(row)[0])

    def should_trade(self, prob_net_win: float, *, expected_edge_bps: float, rt_cost_bps: float) -> bool:
        return prob_net_win >= self.prob_threshold and expected_edge_bps >= self.min_cost_mult * rt_cost_bps


class MetaLabeledPolicy:
    """Non-invasive Policy wrapper that gates Stage 1 baseline intents with a Meta-Labeler."""

    def __init__(
        self,
        base_policy: Any,
        predictor: MetaProbabilityPredictor,
        *,
        prob_threshold: float = 0.55,
        primary_timeframe: str = "5m",
    ) -> None:
        self.base_policy = base_policy
        self.predictor = predictor
        self.prob_threshold = prob_threshold
        self.primary_timeframe = primary_timeframe
        self.last_probability: float | None = None
        self.total_signals = 0
        self.approved_signals = 0
        self.filtered_signals = 0

    def on_event(
        self,
        event: MarketEvent,
        features: FeatureSnapshot,
        portfolio: PortfolioView,
        regime: RegimeSnapshot | None,
    ) -> list[OrderIntent]:
        intents: list[OrderIntent] = self.base_policy.on_event(event, features, portfolio, regime)
        if not intents:
            return []
        vec = extract_ml_feature_vector(features, primary_timeframe=self.primary_timeframe)
        prob = self.predictor.predict_proba_vector(vec)
        self.last_probability = prob

        approved: list[OrderIntent] = []
        for intent in intents:
            self.total_signals += 1
            if intent.side == "SELL" or prob >= self.prob_threshold:
                # Never block defensive exits; gate only new long entries.
                self.approved_signals += 1
                approved.append(intent)
            else:
                self.filtered_signals += 1
        return approved


__all__ = [
    "CalibrationLiteral",
    "CalibrationMetrics",
    "MetaFitSummary",
    "MetaLabeledPolicy",
    "MetaLabeler",
    "MetaLabelerConfig",
    "MetaProbabilityPredictor",
    "ModelTypeLiteral",
    "OnnxMetaLabeler",
    "compute_ece",
    "evaluate_probabilities",
]
