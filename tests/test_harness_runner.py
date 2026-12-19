from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4

from app.harness import (
    DecimalCandle,
    HarnessRunner,
    InMemoryEventFeed,
    MarketEvent,
    RunConfig,
    default_mvp_baseline_genomes,
)
from app.harness.events import FillEvent, OrderIntent, OrderUpdate
from app.models import Tick


def _build_bar_events(n_bars: int = 40, *, start_utc: datetime | None = None) -> list[MarketEvent]:
    base = start_utc or datetime(2026, 12, 21, 3, 45, tzinfo=timezone.utc)  # 09:15 IST
    events: list[MarketEvent] = []
    px = Decimal("1500.00")
    for idx in range(n_bars):
        ts = base + timedelta(minutes=5 * idx)
        # Alternate gentle dip then rally to trigger baseline signals naturally
        delta = Decimal("-3.00") if idx in {4, 5, 6, 12, 13} else Decimal("2.50") if idx % 3 == 0 else Decimal("0.50")
        open_px = px
        close_px = max(Decimal("100.00"), open_px + delta)
        high_px = max(open_px, close_px) + Decimal("2.00")
        low_px = min(open_px, close_px) - Decimal("2.00")
        px = close_px
        bar = DecimalCandle(
            symbol="RELIANCE",
            instrument_token=738561,
            timeframe="5m",
            ts=ts,
            open=open_px,
            high=high_px,
            low=low_px,
            close=close_px,
            volume=50_000 + (idx % 4) * 15_000,
        )
        events.append(MarketEvent(kind="BAR_CLOSE", ts=ts, symbol="RELIANCE", payload=bar))
    return events


def test_harness_runner_bit_identical_determinism_and_all_5_baselines():
    events = _build_bar_events(45)
    genomes = default_mvp_baseline_genomes(symbols=("RELIANCE",), product="MIS")
    assert len(genomes) == 5

    run_id = uuid4()
    pid = uuid4()
    for genome in genomes:
        cfg = RunConfig(run_id=run_id, portfolio_id=pid, bot_id=genome.primary_family, genome=genome, seed=123)
        s1 = HarnessRunner(cfg).run(InMemoryEventFeed(events))
        s2 = HarnessRunner(cfg).run(InMemoryEventFeed(events))
        assert s1.status == "COMPLETED"
        assert s1.final_equity == s2.final_equity
        assert s1.trades_count == s2.trades_count
        assert s1.daily_returns == s2.daily_returns
        assert s1.risk_events_count == s2.risk_events_count
        if genome.primary_family == "cash_only":
            assert s1.trades_count == 0
            assert s1.total_costs_inr == Decimal("0.00")
            assert s1.final_equity == Decimal("100000.00")

    # CNC baseline runs cleanly as well
    cnc_genome = default_mvp_baseline_genomes(symbols=("RELIANCE",), product="CNC")[0]
    cnc_sum = HarnessRunner(RunConfig(run_id=uuid4(), portfolio_id=uuid4(), bot_id="cnc-vwap", genome=cnc_genome)).run(
        InMemoryEventFeed(events)
    )
    assert cnc_sum.status == "COMPLETED"
    assert cnc_sum.final_cash >= Decimal("500.00")


def test_cancel_before_flatten_oco_barrier_and_cancel_race():
    genome = default_mvp_baseline_genomes(symbols=("RELIANCE",), product="MIS")[4]  # cash_only
    t0 = datetime(2026, 12, 21, 9, 30, tzinfo=timezone.utc)  # 15:00 IST

    # Scenario A: resting SL cancels cleanly -> flatten SELL fires strictly AFTER CANCELLED
    runner_a = HarnessRunner(RunConfig(run_id=uuid4(), portfolio_id=uuid4(), bot_id="oco-a", genome=genome))
    stop_oid = uuid4()
    runner_a.ledger.apply_fill(
        FillEvent(
            fill_id=uuid4(), order_id=uuid4(), broker_order_id="ENTRY-1", broker_trade_id="T-1",
            run_id=runner_a.config.run_id, portfolio_id=runner_a.config.portfolio_id, genome_id=genome.genome_id,
            bot_id="oco-a", symbol="RELIANCE", product="MIS", side="BUY", qty=10, fill_price=Decimal("1500.00"),
            ref_mid_price=Decimal("1500.00"), slippage_bps=Decimal("0"), fees_breakdown={"brokerage": Decimal("1")},
            total_fee=Decimal("1.00"), ts=t0,
        ),
        stop_loss_price=Decimal("1490.00"),
    )
    # Seed feature snapshot & price before 15:15 IST squareoff
    runner_a.step_event(MarketEvent(kind="TICK", ts=t0, symbol="RELIANCE", payload=Tick(symbol="RELIANCE", instrument_token=738561, ltp=1500.0, volume=1000, volume_delta=100, bid=1499.9, ask=1500.1, timestamp=t0)))
    runner_a._active_stops["RELIANCE"] = (stop_oid, "SIM-STOP-1")
    runner_a._order_meta[stop_oid] = {"symbol": "RELIANCE", "side": "SELL", "broker_order_id": "SIM-STOP-1", "is_stop": True, "exit_reason": "SL"}
    runner_a._open_sells["RELIANCE"] = {stop_oid: 10}

    submitted: list = []
    cancelled: list = []
    orig_submit = runner_a.broker.submit
    runner_a.broker.submit = lambda o: (submitted.append(o), orig_submit(o))[1]  # type: ignore[method-assign]
    def _fake_cancel(bid: str):
        cancelled.append(bid)
        return type("Ack", (), {"accepted": True, "broker_order_id": bid})()
    runner_a.broker.cancel = _fake_cancel  # type: ignore[method-assign]

    t_sq = datetime(2026, 12, 21, 9, 46, tzinfo=timezone.utc)  # 15:16 IST -> MIS_FORCE_SQUAREOFF
    runner_a.step_event(MarketEvent(kind="TICK", ts=t_sq, symbol="RELIANCE", payload=Tick(symbol="RELIANCE", instrument_token=738561, ltp=1500.0, volume=1200, volume_delta=200, bid=1499.9, ask=1500.1, timestamp=t_sq)))
    assert cancelled == ["SIM-STOP-1"]
    assert submitted == []  # Flatten must WAIT for CANCELLED ack!

    # Now deliver CANCELLED ack -> flatten SELL dispatches cleanly
    runner_a._handle_broker_output(
        OrderUpdate(broker_order_id="SIM-STOP-1", order_id=stop_oid, status="CANCELLED", filled_qty=0, remaining_qty=10, avg_price=Decimal("0"), ts=t_sq),
        t_sq,
    )
    assert len(submitted) == 1
    assert submitted[0].intent.side == "SELL"
    assert submitted[0].intent.qty == 10

    # Scenario B: cancel-race lost (SL fills BEFORE cancel lands) -> flatten MUST abort (zero net-short!)
    runner_b = HarnessRunner(RunConfig(run_id=uuid4(), portfolio_id=uuid4(), bot_id="oco-b", genome=genome))
    stop_oid_b = uuid4()
    runner_b.ledger.apply_fill(
        FillEvent(
            fill_id=uuid4(), order_id=uuid4(), broker_order_id="ENTRY-2", broker_trade_id="T-2",
            run_id=runner_b.config.run_id, portfolio_id=runner_b.config.portfolio_id, genome_id=genome.genome_id,
            bot_id="oco-b", symbol="RELIANCE", product="MIS", side="BUY", qty=10, fill_price=Decimal("1500.00"),
            ref_mid_price=Decimal("1500.00"), slippage_bps=Decimal("0"), fees_breakdown={"brokerage": Decimal("1")},
            total_fee=Decimal("1.00"), ts=t0,
        ),
        stop_loss_price=Decimal("1490.00"),
    )
    runner_b._active_stops["RELIANCE"] = (stop_oid_b, "SIM-STOP-2")
    runner_b._order_meta[stop_oid_b] = {"symbol": "RELIANCE", "side": "SELL", "broker_order_id": "SIM-STOP-2", "is_stop": True, "exit_reason": "SL"}
    runner_b._open_sells["RELIANCE"] = {stop_oid_b: 10}
    runner_b._pending_flatten["RELIANCE"] = ("STOP_AND_LOCK", "MIS force squareoff")

    submitted_b: list = []
    runner_b.broker.submit = lambda o: submitted_b.append(o)  # type: ignore[method-assign]
    runner_b._handle_broker_output(
        FillEvent(
            fill_id=uuid4(), order_id=stop_oid_b, broker_order_id="SIM-STOP-2", broker_trade_id="T-SL",
            run_id=runner_b.config.run_id, portfolio_id=runner_b.config.portfolio_id, genome_id=genome.genome_id,
            bot_id="oco-b", symbol="RELIANCE", product="MIS", side="SELL", qty=10, fill_price=Decimal("1490.00"),
            ref_mid_price=Decimal("1490.00"), slippage_bps=Decimal("0"), fees_breakdown={"brokerage": Decimal("1")},
            total_fee=Decimal("1.00"), ts=t_sq,
        ),
        t_sq,
    )
    assert "RELIANCE" not in runner_b.ledger.positions
    assert "RELIANCE" not in runner_b._pending_flatten
    assert submitted_b == []


def test_1515_ist_mis_force_squareoff_flattens_position():
    genome = default_mvp_baseline_genomes(symbols=("RELIANCE",), product="MIS")[4]
    runner = HarnessRunner(RunConfig(run_id=uuid4(), portfolio_id=uuid4(), bot_id="sq-bot", genome=genome, fixed_latency_ms=10))
    t_open = datetime(2026, 12, 21, 9, 30, tzinfo=timezone.utc)  # 15:00 IST
    runner.ledger.apply_fill(
        FillEvent(
            fill_id=uuid4(), order_id=uuid4(), broker_order_id="E1", broker_trade_id="TR1",
            run_id=runner.config.run_id, portfolio_id=runner.config.portfolio_id, genome_id=genome.genome_id,
            bot_id="sq-bot", symbol="RELIANCE", product="MIS", side="BUY", qty=10, fill_price=Decimal("1500.00"),
            ref_mid_price=Decimal("1500.00"), slippage_bps=Decimal("0"), fees_breakdown={"brokerage": Decimal("1")},
            total_fee=Decimal("1.00"), ts=t_open,
        ),
        stop_loss_price=Decimal("1488.00"),
    )
    ticks = [
        MarketEvent(kind="TICK", ts=t_open, symbol="RELIANCE", payload=Tick(symbol="RELIANCE", instrument_token=738561, ltp=1500.0, volume=1000, volume_delta=100, bid=1499.9, ask=1500.1, depth={"bids": [(1499.9, 50)], "asks": [(1500.1, 50)]}, timestamp=t_open)),
        # 15:16 IST -> triggers MIS_FORCE_SQUAREOFF flatten submission
        MarketEvent(kind="TICK", ts=datetime(2026, 12, 21, 9, 46, tzinfo=timezone.utc), symbol="RELIANCE", payload=Tick(symbol="RELIANCE", instrument_token=738561, ltp=1501.0, volume=1200, volume_delta=200, bid=1500.9, ask=1501.1, depth={"bids": [(1500.9, 50)], "asks": [(1501.1, 50)]}, timestamp=datetime(2026, 12, 21, 9, 46, tzinfo=timezone.utc))),
        # 15:17 IST -> flatten fills cleanly
        MarketEvent(kind="TICK", ts=datetime(2026, 12, 21, 9, 47, tzinfo=timezone.utc), symbol="RELIANCE", payload=Tick(symbol="RELIANCE", instrument_token=738561, ltp=1501.0, volume=1400, volume_delta=200, bid=1500.9, ask=1501.1, depth={"bids": [(1500.9, 50)], "asks": [(1501.1, 50)]}, timestamp=datetime(2026, 12, 21, 9, 47, tzinfo=timezone.utc))),
    ]
    summary = runner.run(InMemoryEventFeed(ticks))
    assert "RELIANCE" not in runner.ledger.positions
    assert summary.trades_count == 1
