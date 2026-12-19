from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4
from zoneinfo import ZoneInfo

from app.candle_engine import CandleAggregator
from app.config import Settings
from app.harness import HarnessRunner, KiteLiveFeed, RunConfig, default_mvp_baseline_genomes
from app.harness.baselines import DEFAULT_TOKENS
from app.harness.events import DecimalMarketState, FillEvent, OrderIntent
from app.harness.shadow import ShadowSessionRunner
from app.models import Tick
from app.risk.limits import HardRiskLimits
from app.service import MarketDataService
from app.sim.session_fsm import SessionFSM
from app.state_manager import MarketStateManager

IST = ZoneInfo("Asia/Kolkata")


class _SoakRedis:
    def __init__(self) -> None:
        self.data: dict = {}

    def ping(self) -> bool:
        return True

    def set_state(self, k, v, *, ttl_seconds=None) -> bool:
        del ttl_seconds
        self.data[k] = v
        return True

    def get_state(self, k):
        return self.data.get(k)

    def delete(self, k) -> bool:
        self.data.pop(k, None)
        return True


def _ist_to_utc(hour: int, minute: int) -> datetime:
    return datetime(2026, 12, 21, hour, minute, 0, tzinfo=IST).astimezone(timezone.utc)


def test_full_session_0900_to_1550_ist_stability_soak():
    """End-to-end Monday Mode 3 shadow soak covering pre-open, disconnects, crash restart, 15:15 flatten & EOD purge."""
    symbols = ("RELIANCE", "HDFCBANK", "ICICIBANK", "INFY", "TCS")
    genome = default_mvp_baseline_genomes(symbols=symbols, product="MIS")[4]  # cash_only base + explicit probes
    redis = _SoakRedis()
    fsm = SessionFSM()
    now_ref = [_ist_to_utc(9, 0)]
    svc = MarketDataService(
        state_manager=MarketStateManager(stale_threshold_seconds=30, clock=lambda: now_ref[0]),
        candle_aggregator=CandleAggregator(("1m", "5m", "15m")),
    )
    feed = KiteLiveFeed(svc, symbols=symbols)
    run_id = uuid4()
    pid = uuid4()
    hard_limits = HardRiskLimits(max_orders_per_sec=10, exit_max_orders_per_sec=10)

    def _new_shadow() -> ShadowSessionRunner:
        runner = HarnessRunner(
            RunConfig(
                run_id=run_id,
                portfolio_id=pid,
                bot_id="monday-shadow",
                genome=genome,
                initial_cash=Decimal("100000.00"),
                hard_limits=hard_limits,
                fixed_latency_ms=10,
                mode="PAPER_LIVE",
                data_source="BROKER_EPHEMERAL",
            ),
            session_fsm=fsm,
        )
        return ShadowSessionRunner(
            runner=runner,
            live_feed=feed,
            market_data_service=svc,
            redis_store=redis,  # type: ignore[arg-type]
            session_fsm=fsm,
            stale_threshold_seconds=30,
        )

    shadow = _new_shadow()
    base_prices = {"RELIANCE": 1500.0, "HDFCBANK": 1700.0, "ICICIBANK": 1250.0, "INFY": 1900.0, "TCS": 4000.0}
    cum_vol = {s: 1000 for s in symbols}

    def _emit_ticks(ts: datetime, bump: float = 0.0) -> None:
        now_ref[0] = ts
        for s in symbols:
            cum_vol[s] += 200
            px = round(base_prices[s] + bump, 2)
            svc.ingest_tick(
                Tick(
                    symbol=s,
                    instrument_token=DEFAULT_TOKENS[s],
                    ltp=px,
                    volume=cum_vol[s],
                    volume_delta=200,
                    bid=round(px - 0.1, 2),
                    ask=round(px + 0.1, 2),
                    depth={"bids": [(round(px - 0.1, 2), 100)], "asks": [(round(px + 0.1, 2), 100)]},
                    timestamp=ts,
                )
            )

    # Assert Mode 4 stays hard-disabled by default
    assert Settings(_env_file=None).live_trading_enabled is False

    # 1. 09:00-09:14 IST PRE_OPEN: entries strictly blocked
    for m in range(0, 15, 5):
        ts = _ist_to_utc(9, m)
        _emit_ticks(ts)
        shadow.step_live_batch(now_utc=ts)
        intent = OrderIntent(
            bot_id="monday-shadow", genome_id=genome.genome_id, symbol="RELIANCE",
            instrument_token=DEFAULT_TOKENS["RELIANCE"], product="MIS", side="BUY",
            order_type="LIMIT", tif="DAY", qty=5, limit_price=Decimal("1500.00"),
            trigger_price=None, stop_loss_price=Decimal("1490.00"), take_profit_price=Decimal("1520.00"),
            expected_edge_bps=Decimal("80"), reason="preopen_probe", ts=ts,
        )
        dec = shadow.runner.governor.evaluate(
            intent=intent,
            market=shadow.runner._last_market["RELIANCE"],
            features=shadow.runner._last_features["RELIANCE"],
            session=fsm.evaluate(ts),
            portfolio=shadow.runner.ledger.view(shadow.runner._last_prices, ts),
        )
        assert dec.status == "REJECTED" and dec.rule_code == "SESSION_OR_STALE"

    # 2. 09:15-11:29 IST CONTINUOUS_ACTIVE: open a position and confirm +0.5R breakeven lock triggers
    t_open = _ist_to_utc(9, 20)
    _emit_ticks(t_open, bump=0.0)
    shadow.step_live_batch(now_utc=t_open)
    shadow.runner.ledger.apply_fill(
        FillEvent(
            fill_id=uuid4(), order_id=uuid4(), broker_order_id="SIM-OPEN-1", broker_trade_id="TR-OPEN-1",
            run_id=run_id, portfolio_id=pid, genome_id=genome.genome_id, bot_id="monday-shadow",
            symbol="RELIANCE", product="MIS", side="BUY", qty=10, fill_price=Decimal("1500.00"),
            ref_mid_price=Decimal("1500.00"), slippage_bps=Decimal("0"), fees_breakdown={"brokerage": Decimal("10")},
            total_fee=Decimal("10.00"), ts=t_open,
        ),
        stop_loss_price=Decimal("1490.00"),
    )
    t_be = _ist_to_utc(10, 0)
    _emit_ticks(t_be, bump=7.0)  # +0.7R and > 2x RT cost -> triggers breakeven lock
    shadow.step_live_batch(now_utc=t_be)
    assert shadow.runner.ledger.positions["RELIANCE"].breakeven_locked is True
    assert (shadow.runner.ledger.positions["RELIANCE"].stop_loss_price or Decimal("0")) > Decimal("1500.00")

    # 3. 11:30-11:35 IST simulated WebSocket disconnect / stale feed > 30s
    t_disc = _ist_to_utc(11, 35)
    disc_res = shadow.step_live_batch(now_utc=t_disc)
    assert "RELIANCE" in disc_res["stale_symbols"]
    stale_intent = OrderIntent(
        bot_id="monday-shadow", genome_id=genome.genome_id, symbol="HDFCBANK",
        instrument_token=DEFAULT_TOKENS["HDFCBANK"], product="MIS", side="BUY",
        order_type="LIMIT", tif="DAY", qty=5, limit_price=Decimal("1707.00"),
        trigger_price=None, stop_loss_price=Decimal("1695.00"), take_profit_price=Decimal("1730.00"),
        expected_edge_bps=Decimal("80"), reason="disconnect_probe", ts=t_disc,
    )
    stale_dec = shadow.runner.governor.evaluate(
        intent=stale_intent,
        market=shadow.runner._last_market["HDFCBANK"],
        features=shadow.runner._last_features["HDFCBANK"],
        session=fsm.evaluate(t_disc),
        portfolio=shadow.runner.ledger.view(shadow.runner._last_prices, t_disc),
    )
    assert stale_dec.status == "REJECTED" and stale_dec.rule_code == "SESSION_OR_STALE"

    # Reconnect cleanly at 11:35:30 IST
    t_rec = t_disc + timedelta(seconds=30)
    _emit_ticks(t_rec, bump=8.0)
    rec_res = shadow.step_live_batch(now_utc=t_rec)
    assert rec_res["stale_symbols"] == []

    # 4. 11:36 IST simulated mid-day process crash & restart via Redis checkpoint
    saved_cash = shadow.runner.ledger.cash
    saved_sl = shadow.runner.ledger.positions["RELIANCE"].stop_loss_price
    saved_hwm = shadow.runner.ledger.hwm
    shadow.save_checkpoint()

    shadow = _new_shadow()
    assert shadow.restore_checkpoint() is True
    assert shadow.runner.ledger.cash == saved_cash
    assert shadow.runner.ledger.hwm == saved_hwm
    assert shadow.runner.ledger.positions["RELIANCE"].qty == 10
    assert shadow.runner.ledger.positions["RELIANCE"].stop_loss_price == saved_sl
    assert shadow.runner.ledger.positions["RELIANCE"].breakeven_locked is True

    # Re-seed live market & feature state after restart
    t_post_restart = _ist_to_utc(11, 40)
    _emit_ticks(t_post_restart, bump=8.0)
    shadow.step_live_batch(now_utc=t_post_restart)

    # Assert minute-by-minute invariants through 15:50 IST
    t_cur = _ist_to_utc(12, 0)
    t_end = _ist_to_utc(15, 50)
    while t_cur <= t_end:
        _emit_ticks(t_cur, bump=8.0)
        batch = shadow.step_live_batch(now_utc=t_cur)
        snap = shadow.runner.ledger.mark_to_market(shadow.runner._last_prices, t_cur)
        assert snap.cash >= Decimal("500.00")
        assert snap.reserved_cash >= Decimal("0.00")
        assert snap.equity >= Decimal("0.00")
        for pos in shadow.runner.ledger.positions.values():
            assert pos.qty > 0

        # 5. 15:05-15:14 IST NO_NEW_MIS blocks new MIS entries
        if t_cur == _ist_to_utc(15, 10):
            late_intent = OrderIntent(
                bot_id="monday-shadow", genome_id=genome.genome_id, symbol="INFY",
                instrument_token=DEFAULT_TOKENS["INFY"], product="MIS", side="BUY",
                order_type="LIMIT", tif="DAY", qty=5, limit_price=Decimal("1908.00"),
                trigger_price=None, stop_loss_price=Decimal("1895.00"), take_profit_price=Decimal("1935.00"),
                expected_edge_bps=Decimal("80"), reason="late_mis_probe", ts=t_cur,
            )
            late_dec = shadow.runner.governor.evaluate(
                intent=late_intent,
                market=shadow.runner._last_market["INFY"],
                features=shadow.runner._last_features["INFY"],
                session=fsm.evaluate(t_cur),
                portfolio=shadow.runner.ledger.view(shadow.runner._last_prices, t_cur),
            )
            assert late_dec.status == "REJECTED" and late_dec.rule_code == "SESSION_OR_STALE"

        # 6. Post-15:25 IST RMS cutoff: zero unsquared MIS positions
        if t_cur >= _ist_to_utc(15, 25):
            assert all(p.product != "MIS" for p in shadow.runner.ledger.positions.values())

        # 7. Post-15:45 IST CLOSED_POST: ADR-003 EOD raw-tick purge cleared buffer
        if t_cur >= _ist_to_utc(15, 45):
            assert batch["session_phase"] == "CLOSED_POST"
            assert svc.ephemeral_tick_count() == 0

        t_cur += timedelta(minutes=5)

    assert len(shadow.runner.ledger.roundtrip_trades) == 1
    assert shadow.runner.ledger.positions == {}
