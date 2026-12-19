from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4

from app.candle_engine import CandleAggregator
from app.harness import HarnessRunner, KiteLiveFeed, RunConfig, default_mvp_baseline_genomes
from app.harness.events import FillEvent
from app.harness.promotion import (
    CanaryRampManager,
    OneSidedCUSUM,
    PromotionEvidence,
    evaluate_promotion_proof,
)
from app.harness.shadow import ShadowSessionRunner
from app.models import Tick
from app.service import MarketDataService
from app.state_manager import MarketStateManager


class _FakeRedis:
    def __init__(self) -> None:
        self.data: dict = {}

    def ping(self) -> bool:
        return True

    def set_state(self, k, v, *, ttl_seconds=None) -> bool:
        self.data[k] = v
        return True

    def get_state(self, k):
        return self.data.get(k)

    def delete(self, k) -> bool:
        self.data.pop(k, None)
        return True


def _good_evidence() -> PromotionEvidence:
    return PromotionEvidence(
        genome_id=uuid4(),
        backtest_run_id=uuid4(),
        paper_run_ids=(uuid4(),),
        cpcv_median_sharpe_15x=1.5,
        cpcv_losing_paths=0,
        dsr=0.98,
        pbo=0.10,
        spa_p_value=0.01,
        wfe=0.72,
        shadow_data_sources=("BROKER_EPHEMERAL",),
        shadow_sessions=22,
        shadow_trades_count=65,
        shadow_distinct_regimes=3,
        shadow_hard_breaches=0,
        shadow_net_pnl_inr=Decimal("4200.00"),
        shadow_max_dd_pct=0.012,
        shadow_avg_slippage_bps=3.0,
        backtest_modeled_slippage_bps=2.5,
        shadow_trade_returns_bps=(18.0, 22.0, -5.0, 15.0, 12.0),
        backtest_trade_returns_bps=(20.0, 24.0, -4.0, 16.0, 10.0),
    )


def test_promotion_proof_accepts_valid_and_rejects_every_failure():
    ok = evaluate_promotion_proof(_good_evidence())
    assert ok.passed is True
    assert ok.failed_checks == ()

    base = _good_evidence()
    # Check each individual failure gate
    cases = [
        ("offline_7_stage_passed", dict(cpcv_losing_paths=1)),
        ("offline_7_stage_passed", dict(dsr=0.80)),
        ("non_synthetic_shadow", dict(shadow_data_sources=("SYNTHETIC",))),
        ("shadow_duration", dict(shadow_sessions=10)),
        ("sample_and_regimes", dict(shadow_trades_count=20)),
        ("sample_and_regimes", dict(shadow_distinct_regimes=1)),
        ("zero_hard_breaches", dict(shadow_hard_breaches=1)),
        ("shadow_pnl_and_drawdown", dict(shadow_net_pnl_inr=Decimal("-10.00"))),
        ("shadow_pnl_and_drawdown", dict(shadow_max_dd_pct=0.04)),
        ("execution_fidelity_slippage", dict(shadow_avg_slippage_bps=6.0)),
    ]
    for expected_fail, overrides in cases:
        ev = PromotionEvidence(**{**base.__dict__, **overrides})
        res = evaluate_promotion_proof(ev)
        assert res.passed is False
        assert expected_fail in res.failed_checks


def test_canary_ramp_and_cusum_auto_demotion():
    gid = uuid4()
    mgr = CanaryRampManager()
    st = mgr.state_for(gid, capital_cap_inr=Decimal("100000.00"))
    assert st.current_stage == 1 and st.allocation_pct == Decimal("0.10")
    assert st.max_positions == 1 and st.daily_loss_cap_inr == Decimal("500.00")

    for target_stage in (2, 3, 4):
        for _ in range(5):
            mgr.record_session_and_maybe_promote(gid, session_profitable=True, live_trades=4)
        assert mgr.state_for(gid).current_stage == target_stage

    cusum = OneSidedCUSUM(mu_0=1.0, delta=0.0, h_alarm=4.0)
    assert cusum.update(-1.0) is False  # g = 2.0
    assert cusum.update(-1.0) is False  # g = 4.0
    assert cusum.update(-0.5) is True   # g = 5.5 > 4.0

    assert mgr.check_demotion(gid, cusum_alarm=True) is True
    assert mgr.state_for(gid).current_stage == 0
    assert "CUSUM_DRIFT_ALARM" in (mgr.state_for(gid).demotion_reason or "")


def test_shadow_runner_eod_purge_and_checkpoint_recovery():
    genome = default_mvp_baseline_genomes(symbols=("RELIANCE",), product="MIS")[4]
    redis = _FakeRedis()
    svc = MarketDataService(state_manager=MarketStateManager(stale_threshold_seconds=30), candle_aggregator=CandleAggregator(("1m", "5m", "15m")))
    feed = KiteLiveFeed(svc, symbols=("RELIANCE",))

    run_id = uuid4()
    pid = uuid4()
    runner = HarnessRunner(RunConfig(run_id=run_id, portfolio_id=pid, bot_id="shadow-1", genome=genome))
    shadow = ShadowSessionRunner(
        runner=runner, live_feed=feed, market_data_service=svc, redis_store=redis  # type: ignore[arg-type]
    )

    t_mid = datetime(2026, 12, 21, 5, 30, tzinfo=timezone.utc)  # 11:00 IST
    svc.ingest_tick(Tick(symbol="RELIANCE", instrument_token=738561, ltp=1500.0, volume=1000, volume_delta=100, bid=1499.9, ask=1500.1, timestamp=t_mid))
    batch = shadow.step_live_batch(now_utc=t_mid)
    assert batch["events_drained"] == 1
    assert batch["ephemeral_ticks"] == 1

    # Seed open position + stop-loss -> checkpoint -> restart fresh ShadowSessionRunner
    runner.ledger.apply_fill(
        FillEvent(
            fill_id=uuid4(), order_id=uuid4(), broker_order_id="E1", broker_trade_id="T1",
            run_id=run_id, portfolio_id=pid, genome_id=genome.genome_id, bot_id="shadow-1",
            symbol="RELIANCE", product="MIS", side="BUY", qty=10, fill_price=Decimal("1500.00"),
            ref_mid_price=Decimal("1500.00"), slippage_bps=Decimal("0"), fees_breakdown={"brokerage": Decimal("1")},
            total_fee=Decimal("1.00"), ts=t_mid,
        ),
        stop_loss_price=Decimal("1490.00"),
    )
    shadow.save_checkpoint()

    runner2 = HarnessRunner(RunConfig(run_id=run_id, portfolio_id=pid, bot_id="shadow-1", genome=genome))
    shadow2 = ShadowSessionRunner(
        runner=runner2, live_feed=feed, market_data_service=svc, redis_store=redis  # type: ignore[arg-type]
    )
    assert shadow2.restore_checkpoint() is True
    assert runner2.ledger.cash == runner.ledger.cash
    assert runner2.ledger.positions["RELIANCE"].qty == 10
    assert runner2.ledger.positions["RELIANCE"].stop_loss_price == Decimal("1490.00")

    # 15:46 IST CLOSED_POST automatically purges ephemeral raw ticks (ADR-003)
    t_eod = datetime(2026, 12, 21, 10, 16, tzinfo=timezone.utc)
    eod = shadow2.step_live_batch(now_utc=t_eod)
    assert eod["session_phase"] == "CLOSED_POST"
    assert eod["purged_ticks"] == 1
    assert svc.ephemeral_tick_count() == 0
    # Second call on same date does not double-purge
    assert shadow2.step_live_batch(now_utc=t_eod + timedelta(minutes=1))["purged_ticks"] == 0
