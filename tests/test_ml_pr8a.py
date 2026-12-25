from __future__ import annotations

import math
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import numpy as np
import pytest

from app.harness.baselines import VWAPReversionPolicy, default_mvp_baseline_genomes
from app.harness.events import DecimalCandle, MarketEvent, OrderIntent, PortfolioView
from app.harness.features import ML_FEATURE_NAMES, OHLCVFeatureEngine, extract_ml_feature_vector
from app.ml import (
    REGIME_STATES,
    MetaLabeledPolicy,
    MetaLabeler,
    MetaLabelerConfig,
    OnnxMetaLabeler,
    RegimeVolEstimator,
    TripleBarrierConfig,
    build_triple_barrier_labels,
    compute_ece,
    compute_sample_uniqueness_weights,
)
from app.sim.costs import ZerodhaNSECostModel
from app.validation.cv import CombinatorialPurgedCV, PurgedKFold


def _make_bar(
    idx: int,
    *,
    open_p: float,
    high_p: float,
    low_p: float,
    close_p: float,
    volume: int = 1000,
    symbol: str = "RELIANCE",
    start_utc: datetime = datetime(2026, 12, 21, 3, 45, tzinfo=timezone.utc),
) -> DecimalCandle:
    ts = start_utc + timedelta(minutes=5 * idx)
    return DecimalCandle(
        symbol=symbol,
        instrument_token=738561,
        timeframe="5m",
        ts=ts,
        open=Decimal(f"{open_p:.2f}"),
        high=Decimal(f"{high_p:.2f}"),
        low=Decimal(f"{low_p:.2f}"),
        close=Decimal(f"{close_p:.2f}"),
        volume=volume,
    )


def _make_synthetic_bars(n: int = 240, *, seed: int = 7) -> list[DecimalCandle]:
    rng = np.random.default_rng(seed)
    bars: list[DecimalCandle] = []
    px = 1300.0
    for i in range(n):
        # Alternate calm, trending, and high-vol shock segments
        if i % 90 == 60:
            step = float(rng.choice([-1.0, 1.0]) * 35.0)
            rng_span = 22.0
        elif (i // 30) % 2 == 0:
            step = float(rng.normal(0.15, 1.8))
            rng_span = 2.5
        else:
            step = float(rng.normal(1.2, 4.5))
            rng_span = 8.0
        o = max(100.0, px)
        c = max(100.0, o + step)
        h = max(o, c) + abs(float(rng.normal(rng_span * 0.5, rng_span * 0.2)))
        lo = max(50.0, min(o, c) - abs(float(rng.normal(rng_span * 0.5, rng_span * 0.2))))
        bars.append(_make_bar(i, open_p=o, high_p=h, low_p=lo, close_p=c, volume=int(rng.integers(500, 3500))))
        px = c
    return bars


def test_feature_engine_ist_session_windows_parkinson_and_macro_context():
    eng = OHLCVFeatureEngine(primary_timeframe="5m")
    eng.update_macro_context(
        india_vix_zscore=1.25,
        usdinr_ret_bps=12.5,
        nifty_rel_strength_bps={"reliance": 34.0},
    )

    # 2026-12-21 IST windows mapped from UTC
    cases = [
        (datetime(2026, 12, 21, 3, 30, tzinfo=timezone.utc), 0),  # 09:00 IST pre-open
        (datetime(2026, 12, 21, 3, 45, tzinfo=timezone.utc), 1),  # 09:15 IST opening
        (datetime(2026, 12, 21, 4, 30, tzinfo=timezone.utc), 2),  # 10:00 IST morning
        (datetime(2026, 12, 21, 6, 30, tzinfo=timezone.utc), 3),  # 12:00 IST midday chop
        (datetime(2026, 12, 21, 8, 30, tzinfo=timezone.utc), 4),  # 14:00 IST afternoon
        (datetime(2026, 12, 21, 9, 30, tzinfo=timezone.utc), 5),  # 15:00 IST square-off flow
    ]
    last_snap = None
    for idx, (ts_utc, expected_win) in enumerate(cases):
        bar = _make_bar(0, open_p=1300 + idx, high_p=1306 + idx, low_p=1298 + idx, close_p=1302 + idx, start_utc=ts_utc)
        snap = eng.update(MarketEvent(kind="BAR_CLOSE", ts=ts_utc, symbol="RELIANCE", payload=bar))
        assert snap is not None
        assert snap.session_window_code == expected_win
        assert snap.parkinson_vol_30m > 0.0
        assert snap.india_vix_zscore == pytest.approx(1.25)
        assert snap.usdinr_ret_bps == pytest.approx(12.5)
        assert snap.nifty_rel_strength_bps == pytest.approx(34.0)
        if expected_win > 0:
            assert math.hypot(snap.ist_session_sin, snap.ist_session_cos) == pytest.approx(1.0, abs=1e-4)
        last_snap = snap

    assert last_snap is not None
    vec = extract_ml_feature_vector(last_snap)
    assert tuple(vec.keys()) == ML_FEATURE_NAMES
    assert "ltp" not in vec and "bid" not in vec and "ask" not in vec  # strictly stationary


def test_triple_barrier_cost_hurdle_pessimistic_tie_break_and_uniqueness():
    with pytest.raises(ValueError, match=">= 3.0"):
        TripleBarrierConfig(min_cost_mult=2.0)

    cm = ZerodhaNSECostModel(rounding_mode="exact", est_spread_plus_slip_bps=Decimal("6.0"))
    cfg = TripleBarrierConfig(
        pt_mult=1.5,
        sl_mult=1.0,
        max_hold_bars=4,
        min_cost_mult=3.0,
        min_vol_floor=0.0005,
    )

    # Bar 0: signal bar. Bar 1: entry at open=1000.00; low & high BOTH breach barriers -> MUST resolve SL first!
    bars = [
        _make_bar(0, open_p=1000.0, high_p=1000.5, low_p=999.5, close_p=1000.0),
        _make_bar(1, open_p=1000.0, high_p=1050.0, low_p=950.0, close_p=1010.0),
        _make_bar(2, open_p=1010.0, high_p=1012.0, low_p=1008.0, close_p=1011.0),
        _make_bar(3, open_p=1011.0, high_p=1012.0, low_p=1010.0, close_p=1011.0),
    ]
    ds = build_triple_barrier_labels(bars, signal_indices=[0], cost_model=cm, config=cfg)
    assert ds.signal_indices == (0,)
    assert ds.event_spans == ((1, 1),)
    assert ds.touch_reasons == ("SL",)
    assert ds.labels == (-1,)
    assert ds.meta_labels == (0,)
    # Upper barrier MUST be >= 3.0 * Zerodha RT friction bps even with tiny vol
    assert ds.upper_barrier_bps[0] >= 3.0 * ds.rt_cost_bps[0] - 1e-6

    # Next-open lookahead check: bar 0 close is 900, bar 1 open is 1000 -> entry must use 1000
    tp_bars = [
        _make_bar(0, open_p=900.0, high_p=901.0, low_p=899.0, close_p=900.0),
        _make_bar(1, open_p=1000.0, high_p=1000.5, low_p=999.8, close_p=1000.2),
        _make_bar(2, open_p=1000.2, high_p=1015.0, low_p=1000.0, close_p=1014.0),
    ]
    tp_ds = build_triple_barrier_labels(
        tp_bars,
        signal_indices=[0],
        vol_series=[0.001, 0.001, 0.001],
        cost_model=cm,
        config=cfg,
    )
    assert tp_ds.touch_reasons == ("TP",)
    assert tp_ds.labels == (1,)
    assert tp_ds.meta_labels == (1,)
    assert tp_ds.net_returns_bps[0] > 0.0

    # Sample uniqueness: overlapping events get lower weight than isolated event
    w = compute_sample_uniqueness_weights([(0, 2), (1, 3), (8, 8)])
    assert len(w) == 3
    assert sum(w) / 3.0 == pytest.approx(1.0)
    assert w[2] > w[0]

    # Integration with PurgedKFold & CombinatorialPurgedCV
    full_bars = _make_synthetic_bars(80)
    full_ds = build_triple_barrier_labels(full_bars, cost_model=cm, config=cfg)
    pkf = PurgedKFold(n_splits=5, embargo_pct=0.02, max_hold_bars=cfg.max_hold_bars)
    for tr, te in pkf.split(len(full_ds.meta_labels), label_spans=full_ds.event_spans):
        t0, t1 = min(te), max(te)
        for i in tr:
            s0, s1 = full_ds.event_spans[i]
            assert s1 < t0 or s0 > t1
    cpcv = CombinatorialPurgedCV(n_blocks=5, k_test=2, max_hold_bars=cfg.max_hold_bars)
    assert len(cpcv.split(len(full_ds.meta_labels), label_spans=full_ds.event_spans)) == 10


def test_regime_vol_estimator_causality_simplex_and_shock_veto():
    bars = _make_synthetic_bars(180, seed=13)
    train_bars = bars[:120]
    test_bars = bars[120:]

    est = RegimeVolEstimator(em_iters=10, seed=42).fit(train_bars)
    preds = est.predict_sequence(test_bars)
    assert len(preds) == len(test_bars)
    for fc in preds:
        assert fc.dominant_regime in REGIME_STATES
        assert set(fc.probabilities.keys()) == set(REGIME_STATES)
        assert sum(fc.probabilities.values()) == pytest.approx(1.0, abs=1e-6)
        assert 0.0 <= fc.confidence <= 1.0
        assert fc.pred_vol_30m > 0.0

    # Strict causality: corrupting future bars after index k must NOT alter forecast at k
    k = 15
    altered = list(test_bars)
    altered[k + 1] = _make_bar(k + 1, open_p=1300.0, high_p=1900.0, low_p=800.0, close_p=1750.0, start_utc=test_bars[0].ts)
    preds_alt = est.predict_sequence(altered)
    for idx in range(k + 1):
        assert preds_alt[idx].dominant_regime == preds[idx].dominant_regime
        assert preds_alt[idx].pred_vol_30m == pytest.approx(preds[idx].pred_vol_30m, abs=1e-12)
        assert preds_alt[idx].probabilities == preds[idx].probabilities

    # Extreme shock bar triggers SHOCK_EVENT + veto_active=True + risk_scale=0.0
    shock_seq = list(test_bars[:20])
    last_c = float(shock_seq[-1].close)
    shock_seq.append(_make_bar(20, open_p=last_c, high_p=last_c * 1.12, low_p=last_c * 0.88, close_p=last_c * 1.09, start_utc=test_bars[0].ts))
    shock_fc = est.predict_sequence(shock_seq)[-1]
    assert shock_fc.dominant_regime == "SHOCK_EVENT"
    assert shock_fc.shock_detected is True
    snap = shock_fc.to_regime_snapshot(shock_seq[-1].ts)
    assert snap.veto_active is True
    assert snap.risk_scale == 0.0


@pytest.mark.parametrize("model_type,cal", [("lightgbm", "platt"), ("double_ensemble", "isotonic")])
def test_meta_labeler_oof_calibration_onnx_parity_and_policy_wrapper(
    tmp_path: Path,
    model_type: str,
    cal: str,
):
    rng = np.random.default_rng(123)
    n_samples = 280
    n_feats = len(ML_FEATURE_NAMES)
    X = rng.normal(0.0, 1.0, size=(n_samples, n_feats))
    # Inject genuine linear + nonlinear signal in 2 features (spread & vwap_zscore)
    score = 1.6 * X[:, 8] - 1.2 * np.abs(X[:, 0]) + 0.8 * X[:, 9] + rng.normal(0.0, 0.5, size=n_samples)
    y = (score > 0.0).astype(np.int64)
    spans = [(i, min(i + 2, n_samples - 1)) for i in range(n_samples)]
    # Insert a few missing values to verify train-only median imputation
    X[5, 3] = np.nan
    X[220, 4] = np.inf

    X_tr, y_tr, spans_tr = X[:200], y[:200], spans[:200]
    X_te, y_te = X[200:], y[200:]

    cfg = MetaLabelerConfig(
        model_type=model_type,  # type: ignore[arg-type]
        calibration=cal,  # type: ignore[arg-type]
        n_cv_splits=4,
        max_hold_bars=2,
        n_estimators=40,
        min_child_samples=10,
        ensemble_rounds=3,
        prob_threshold=0.55,
    )
    labeler = MetaLabeler(cfg)
    summary = labeler.fit(X_tr, y_tr, label_spans=spans_tr)
    assert summary.oof_raw_metrics.roc_auc is not None and summary.oof_raw_metrics.roc_auc > 0.70
    assert summary.oof_calibrated_metrics.ece <= 0.25

    probs_py = labeler.predict_proba(X_te)
    assert np.all((probs_py >= 0.0) & (probs_py <= 1.0))
    assert compute_ece(y_te, probs_py) <= 0.30

    # Cost-hurdle abstention enforcement
    assert labeler.should_trade(0.80, expected_edge_bps=40.0, rt_cost_bps=12.0) is True
    assert labeler.should_trade(0.40, expected_edge_bps=60.0, rt_cost_bps=12.0) is False
    assert labeler.should_trade(0.90, expected_edge_bps=30.0, rt_cost_bps=12.0) is False

    # ONNX export & serving parity check
    meta_path = labeler.export_onnx(tmp_path / f"onnx_{model_type}", model_prefix="ml")
    onnx_labeler = OnnxMetaLabeler(meta_path)
    probs_onnx = onnx_labeler.predict_proba(X_te)
    assert np.max(np.abs(probs_py - probs_onnx)) < 1e-3

    # Warmed single-sample CPU latency smoke check
    sample_row = X_te[:1]
    _ = onnx_labeler.predict_proba(sample_row)
    t0 = time.perf_counter()
    for _ in range(50):
        _ = onnx_labeler.predict_proba(sample_row)
    avg_ms = ((time.perf_counter() - t0) / 50.0) * 1000.0
    assert avg_ms < 10.0

    # MetaLabeledPolicy wrapper filters weak long entries without blocking SELL exits
    genome = default_mvp_baseline_genomes(symbols=("RELIANCE",), product="MIS")[0]
    base = VWAPReversionPolicy(genome)

    class _ConstantPredictor:
        feature_names = ML_FEATURE_NAMES

        def __init__(self, p: float) -> None:
            self.p = p

        def predict_proba_vector(self, features) -> float:
            return self.p

    eng = OHLCVFeatureEngine(primary_timeframe="5m")
    bar = _make_bar(0, open_p=1300.0, high_p=1305.0, low_p=1295.0, close_p=1296.0)
    snap = eng.update(MarketEvent(kind="BAR_CLOSE", ts=bar.ts, symbol="RELIANCE", payload=bar))
    assert snap is not None
    port = PortfolioView(
        run_id=uuid4(),
        portfolio_id=uuid4(),
        bot_id="test",
        genome_id=genome.genome_id,
        cash=Decimal("100000"),
        reserved_cash=Decimal("0"),
        equity=Decimal("100000"),
        day_start_equity=Decimal("100000"),
        hwm=Decimal("100000"),
        cppi_floor=Decimal("95000"),
        positions={},
        open_order_ids=(),
        trades_today=0,
        consecutive_losses=0,
        realized_pnl_today=Decimal("0"),
        unrealized_pnl=Decimal("0"),
        size_multiplier=Decimal("1"),
        risk_state="ACTIVE",
        cooldown_until=None,
    )

    class _SellBase:
        def on_event(self, event, features, portfolio, regime):
            return [
                OrderIntent(
                    bot_id="test",
                    genome_id=genome.genome_id,
                    symbol="RELIANCE",
                    instrument_token=738561,
                    product="MIS",
                    side="SELL",
                    order_type="LIMIT",
                    tif="DAY",
                    qty=1,
                    limit_price=Decimal("1300"),
                    trigger_price=None,
                    stop_loss_price=None,
                    take_profit_price=None,
                    expected_edge_bps=Decimal("0"),
                    reason="exit",
                    ts=bar.ts,
                )
            ]

    sell_wrapped = MetaLabeledPolicy(_SellBase(), _ConstantPredictor(0.01), prob_threshold=0.90)
    assert len(sell_wrapped.on_event(MarketEvent(kind="BAR_CLOSE", ts=bar.ts, symbol="RELIANCE", payload=bar), snap, port, None)) == 1
    buy_wrapped = MetaLabeledPolicy(base, _ConstantPredictor(0.10), prob_threshold=0.55)
    assert buy_wrapped.on_event(MarketEvent(kind="BAR_CLOSE", ts=bar.ts, symbol="RELIANCE", payload=bar), snap, port, None) == []


def test_end_to_end_pr8a_pipeline_with_harness_runner(tmp_path: Path):
    """End-to-end smoke: FeatureEngine -> TripleBarrier -> Regime -> MetaLabeler -> ONNX -> HarnessRunner."""
    from app.harness.feeds import InMemoryEventFeed
    from app.harness.runner import HarnessRunner, RunConfig

    bars = _make_synthetic_bars(160, seed=99)
    eng = OHLCVFeatureEngine(primary_timeframe="5m")
    feat_rows: list[list[float]] = []
    for bar in bars:
        snap = eng.update(MarketEvent(kind="BAR_CLOSE", ts=bar.ts, symbol=bar.symbol, payload=bar))
        assert snap is not None
        vec = extract_ml_feature_vector(snap)
        feat_rows.append([vec[name] for name in ML_FEATURE_NAMES])

    ds = build_triple_barrier_labels(
        bars,
        config=TripleBarrierConfig(pt_mult=1.5, sl_mult=1.0, max_hold_bars=6, min_cost_mult=3.0),
    )
    assert len(ds.signal_indices) > 100
    X = np.array([feat_rows[i] for i in ds.signal_indices], dtype=np.float64)
    y = np.array(ds.meta_labels, dtype=np.int64)
    if len(np.unique(y)) < 2:
        pytest.skip("Synthetic series produced single class")

    regime_est = RegimeVolEstimator(em_iters=8, seed=7).fit(bars[:100])
    regime_fcs = regime_est.predict_sequence(bars[100:])
    assert len(regime_fcs) == 60

    labeler = MetaLabeler(MetaLabelerConfig(model_type="lightgbm", n_cv_splits=3, max_hold_bars=6, n_estimators=25))
    labeler.fit(X, y, label_spans=ds.event_spans, sample_weight=ds.sample_weights)
    meta_path = labeler.export_onnx(tmp_path / "e2e_onnx", model_prefix="e2e")
    onnx_pred = OnnxMetaLabeler(meta_path)

    genome = default_mvp_baseline_genomes(symbols=("RELIANCE",), product="MIS")[0]
    base = VWAPReversionPolicy(genome, bot_id="e2e-meta")
    wrapped = MetaLabeledPolicy(base, onnx_pred, prob_threshold=0.55)
    events = [MarketEvent(kind="BAR_CLOSE", ts=b.ts, symbol=b.symbol, payload=b) for b in bars[100:]]
    cfg = RunConfig(
        run_id=uuid4(),
        portfolio_id=uuid4(),
        bot_id="e2e-meta",
        genome=genome,
        initial_cash=Decimal("100000"),
        mode="BACKTEST",
        data_source="SYNTHETIC",
    )
    runner = HarnessRunner(config=cfg, policy=wrapped)
    summary = runner.run(InMemoryEventFeed(events))
    assert summary.final_equity >= Decimal("500")
    assert summary.status in {"COMPLETED", "HALTED", "STOPPED"}
    assert summary.events_processed == len(events)

