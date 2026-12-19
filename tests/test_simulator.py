from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from uuid import UUID, uuid4

from app.harness.clock import SimClock
from app.harness.events import ApprovedOrder, DecimalCandle, FillEvent, MarketEvent, OrderIntent
from app.harness.ledger import PortfolioLedger
from app.models import Tick
from app.sim.broker_sim import SimulatedBroker
from app.sim.costs import ZerodhaNSECostModel


def _make_approved_order(
    *,
    symbol: str = "RELIANCE",
    side: str = "BUY",
    order_type: str = "LIMIT",
    tif: str = "DAY",
    qty: int = 10,
    limit_price: str = "2685.55",
    product: str = "MIS",
    stop_loss: str | None = "2670.00",
    take_profit: str | None = "2710.00",
    trigger_price: str | None = None,
    ts: datetime | None = None,
    genome_id: UUID | None = None,
) -> ApprovedOrder:
    t = ts or datetime(2026, 12, 21, 4, 0, tzinfo=timezone.utc)
    oid = uuid4()
    intent = OrderIntent(
        bot_id="sim-bot",
        genome_id=genome_id or UUID("00000000-0000-0000-0000-000000000001"),
        symbol=symbol,
        instrument_token=738561,
        product=product,  # type: ignore[arg-type]
        side=side,  # type: ignore[arg-type]
        order_type=order_type,  # type: ignore[arg-type]
        tif=tif,  # type: ignore[arg-type]
        qty=qty,
        limit_price=Decimal(limit_price),
        trigger_price=Decimal(trigger_price) if trigger_price else None,
        stop_loss_price=Decimal(stop_loss) if stop_loss else None,
        take_profit_price=Decimal(take_profit) if take_profit else None,
        expected_edge_bps=Decimal("45"),
        reason="test",
        ts=t,
    )
    return ApprovedOrder(
        order_id=oid,
        client_order_tag="TB-TEST-0001",
        intent=intent,
        approved_qty=qty,
        collared_limit_price=Decimal(limit_price),
        trigger_price=Decimal(trigger_price) if trigger_price else None,
        stop_loss_price=Decimal(stop_loss) if stop_loss else None,
        reserved_cash=Decimal("30000"),
        market_protection_pct=None,
        algo_id="ALGO1",
    )


def _run_seeded_sequence(run_id: UUID, portfolio_id: UUID, seed: int):
    t0 = datetime(2026, 12, 21, 4, 0, tzinfo=timezone.utc)
    clk = SimClock(t0)
    broker = SimulatedBroker(
        clock=clk,
        run_id=run_id,
        portfolio_id=portfolio_id,
        seed=seed,
        latency_profile="RETAIL_MUMBAI_DEFAULT",
    )
    order = _make_approved_order(ts=t0, limit_price="2685.55", qty=10)
    ack = broker.submit(order)
    fills = []
    for sec in range(1, 4):
        ts = t0 + timedelta(seconds=sec)
        clk.advance_to(ts)
        tick = Tick(
            symbol="RELIANCE",
            instrument_token=738561,
            ltp=2685.0,
            volume=1000 * sec,
            volume_delta=100,
            bid=2684.9,
            ask=2685.0,
            depth={"bids": [(2684.9, 50)], "asks": [(2685.0, 40)]},
            timestamp=ts,
        )
        for evt in broker.on_market_event(MarketEvent(kind="TICK", ts=ts, symbol="RELIANCE", payload=tick)):
            if isinstance(evt, FillEvent):
                fills.append((evt.fill_id, evt.fill_price, evt.total_fee, evt.ts))
    return ack.broker_order_id, fills, broker.reconcile().available_cash


def test_simclock_determinism_and_tick_quantization():
    rid = UUID("11111111-1111-1111-1111-111111111111")
    pid = UUID("22222222-2222-2222-2222-222222222222")
    r1 = _run_seeded_sequence(rid, pid, seed=99)
    r2 = _run_seeded_sequence(rid, pid, seed=99)
    assert r1 == r2
    assert len(r1[1]) == 1
    # Tick quantization on BUY: 2685.55 snaps down to 2685.50, fills against ask 2685.00
    assert r1[1][0][1] == Decimal("2685.0")


def test_zero_same_tick_lookahead_and_cancel_race():
    t0 = datetime(2026, 12, 21, 4, 0, tzinfo=timezone.utc)
    clk = SimClock(t0)
    broker = SimulatedBroker(
        clock=clk,
        run_id=uuid4(),
        portfolio_id=uuid4(),
        latency_profile="FIXED",
        fixed_latency_ms=180,
    )
    order = _make_approved_order(ts=t0, limit_price="2500.00", qty=10)
    ack = broker.submit(order)

    # Same tick (t0) and t0 + 100ms MUST NOT fill
    for offset_ms in (0, 100):
        ts = t0 + timedelta(milliseconds=offset_ms)
        clk.advance_to(ts)
        tick = Tick(
            symbol="RELIANCE", instrument_token=738561, ltp=2499.0, volume=100, volume_delta=50,
            bid=2498.9, ask=2499.0, depth={"bids": [(2498.9, 50)], "asks": [(2499.0, 100)]}, timestamp=ts,
        )
        evts = broker.on_market_event(MarketEvent(kind="TICK", ts=ts, symbol="RELIANCE", payload=tick))
        assert not any(isinstance(e, FillEvent) for e in evts)

    # Activate at t0 + 200ms (passive LIMIT resting at 2500.00)
    t_act = t0 + timedelta(milliseconds=200)
    clk.advance_to(t_act)
    rest_tick = Tick(
        symbol="RELIANCE", instrument_token=738561, ltp=2501.0, volume=150, volume_delta=10,
        bid=2500.9, ask=2501.0, depth={"bids": [(2500.9, 50)], "asks": [(2501.0, 100)]}, timestamp=t_act,
    )
    broker.on_market_event(MarketEvent(kind="TICK", ts=t_act, symbol="RELIANCE", payload=rest_tick))

    # Issue cancel at t0 + 250ms (effective at t0 + 430ms)
    t_cancel = t0 + timedelta(milliseconds=250)
    clk.advance_to(t_cancel)
    c_ack = broker.cancel(ack.broker_order_id)
    assert c_ack.status == "CANCEL_PENDING"

    # Market crashes through limit at t0 + 300ms BEFORE cancel lands -> MUST FILL!
    t_race = t0 + timedelta(milliseconds=300)
    clk.advance_to(t_race)
    race_tick = Tick(
        symbol="RELIANCE", instrument_token=738561, ltp=2499.5, volume=200, volume_delta=50,
        bid=2499.4, ask=2499.5, depth={"bids": [(2499.4, 50)], "asks": [(2499.5, 100)]}, timestamp=t_race,
    )
    race_evts = broker.on_market_event(MarketEvent(kind="TICK", ts=t_race, symbol="RELIANCE", payload=race_tick))
    fills = [e for e in race_evts if isinstance(e, FillEvent)]
    assert len(fills) == 1
    assert fills[0].qty == 10


def test_bar_mode_partial_fill_and_pessimistic_sl_before_tp():
    t0 = datetime(2026, 12, 21, 4, 0, tzinfo=timezone.utc)
    clk = SimClock(t0)
    broker = SimulatedBroker(
        clock=clk, run_id=uuid4(), portfolio_id=uuid4(),
        latency_profile="FIXED", fixed_latency_ms=100, bar_participation_cap=0.05,
    )
    order = _make_approved_order(ts=t0, side="BUY", order_type="LIMIT", limit_price="1300.00", qty=10)
    broker.submit(order)

    # Bar 1 activates order at t0+1s (bar.ts > active_ts? active_ts is t0+100ms) -> 5% of 100 = 5 shares partial fill
    t1 = t0 + timedelta(seconds=1)
    clk.advance_to(t1)
    b1 = DecimalCandle("RELIANCE", 738561, "5m", t1, Decimal("1300"), Decimal("1305"), Decimal("1298"), Decimal("1302"), 100)
    e1 = broker.on_market_event(MarketEvent(kind="BAR_CLOSE", ts=t1, symbol="RELIANCE", payload=b1))
    # First bar only pops SUBMIT at t0+100ms -> matches ONLY after active_ts (t1 > t0+100ms)
    # Note: because SUBMIT pops strictly before t1, Bar 1 fills 5 shares (5% cap)
    f1 = [e for e in e1 if isinstance(e, FillEvent)]
    assert len(f1) == 1 and f1[0].qty == 5

    # Bar 2 fills remaining 5 shares
    t2 = t1 + timedelta(minutes=5)
    clk.advance_to(t2)
    b2 = DecimalCandle("RELIANCE", 738561, "5m", t2, Decimal("1299"), Decimal("1303"), Decimal("1297"), Decimal("1301"), 100)
    f2 = [e for e in broker.on_market_event(MarketEvent(kind="BAR_CLOSE", ts=t2, symbol="RELIANCE", payload=b2)) if isinstance(e, FillEvent)]
    assert len(f2) == 1 and f2[0].qty == 5

    # Bracketed SELL facing bar touching BOTH SL (1290) and TP (1315) -> SL MUST win
    sell = _make_approved_order(
        ts=t2, side="SELL", order_type="LIMIT", limit_price="1280.00", qty=10,
        stop_loss="1290.00", take_profit="1315.00",
    )
    broker.submit(sell)
    t3 = t2 + timedelta(minutes=5)
    clk.advance_to(t3)
    b_tie = DecimalCandle("RELIANCE", 738561, "5m", t3, Decimal("1300"), Decimal("1320"), Decimal("1285"), Decimal("1310"), 500)
    e3 = broker.on_market_event(MarketEvent(kind="BAR_CLOSE", ts=t3, symbol="RELIANCE", payload=b_tie))
    f3 = [e for e in e3 if isinstance(e, FillEvent)]
    assert len(f3) == 1
    assert f3[0].fill_price < Decimal("1290.00")  # adversarial SL fill, not TP 1315


def test_l2_depth_sweep_ioc_market_collar_and_circuit_lock_refusal():
    t0 = datetime(2026, 12, 21, 4, 0, tzinfo=timezone.utc)
    clk = SimClock(t0)
    broker = SimulatedBroker(
        clock=clk, run_id=uuid4(), portfolio_id=uuid4(),
        latency_profile="FIXED", fixed_latency_ms=50, l2_participation_cap=0.35,
    )

    # 1. MARKET_COLLAR buy sweeps visible 5 levels (35% cap) + Level-6 impact curve
    mc = _make_approved_order(ts=t0, side="BUY", order_type="MARKET_COLLAR", tif="IOC", qty=100, limit_price="2510.00")
    broker.submit(mc)

    t1 = t0 + timedelta(milliseconds=100)
    clk.advance_to(t1)
    depth_tick = Tick(
        symbol="RELIANCE", instrument_token=738561, ltp=2500.0, volume=500, volume_delta=100,
        bid=2499.9, ask=2500.0,
        depth={"bids": [(2499.9, 100)], "asks": [(2500.0, 40), (2500.1, 40)]},
        timestamp=t1,
    )
    evts = broker.on_market_event(MarketEvent(kind="TICK", ts=t1, symbol="RELIANCE", payload=depth_tick))
    fills = [e for e in evts if isinstance(e, FillEvent)]
    # 35% of 40 = 14 @ 2500.0, 14 @ 2500.1, remainder 72 @ synthetic L6+ impact > 2500.1 and <= 2510.0
    assert [f.qty for f in fills] == [14, 14, 72]
    assert fills[2].fill_price > Decimal("2500.1")
    assert fills[2].fill_price <= Decimal("2510.0")

    t2 = t1 + timedelta(milliseconds=100)
    clk.advance_to(t2)

    # 2. Lower Circuit SELL stop-loss MUST stay OPEN (unfilled) while bids == []
    sell = _make_approved_order(ts=t2, side="SELL", order_type="LIMIT", limit_price="2200.00", qty=10)
    s_ack = broker.submit(sell)
    t3 = t2 + timedelta(milliseconds=100)
    clk.advance_to(t3)
    lc_tick = Tick(
        symbol="RELIANCE", instrument_token=738561, ltp=2250.0, volume=600, volume_delta=0,
        bid=0.0, ask=2250.0, lower_circuit=2250.0,
        depth={"bids": [], "asks": [(2250.0, 5000)]},
        timestamp=t3,
    )
    lc_evts = broker.on_market_event(MarketEvent(kind="TICK", ts=t3, symbol="RELIANCE", payload=lc_tick))
    assert not any(isinstance(e, FillEvent) for e in lc_evts)
    assert s_ack.broker_order_id in broker.reconcile().open_order_ids

    # Liquidity returns -> SELL fills cleanly
    t4 = t3 + timedelta(seconds=1)
    clk.advance_to(t4)
    reopen_tick = Tick(
        symbol="RELIANCE", instrument_token=738561, ltp=2260.0, volume=700, volume_delta=100,
        bid=2259.9, ask=2260.0, lower_circuit=2250.0,
        depth={"bids": [(2259.9, 100)], "asks": [(2260.0, 100)]},
        timestamp=t4,
    )
    reopen_evts = broker.on_market_event(MarketEvent(kind="TICK", ts=t4, symbol="RELIANCE", payload=reopen_tick))
    assert any(isinstance(e, FillEvent) and e.side == "SELL" for e in reopen_evts)


def test_broker_ledger_cost_model_integration_and_rs500_guard():
    rid, pid, gid = uuid4(), uuid4(), uuid4()
    t0 = datetime(2026, 12, 21, 4, 0, tzinfo=timezone.utc)
    clk = SimClock(t0)
    cm = ZerodhaNSECostModel(rounding_mode="exact")
    ledger = PortfolioLedger(
        run_id=rid, portfolio_id=pid, genome_id=gid, bot_id="e2e-bot",
        initial_cash=Decimal("100500.00"), min_cash_reserve_inr=Decimal("500.00"), cost_model=cm,
    )
    broker = SimulatedBroker(
        clock=clk, run_id=rid, portfolio_id=pid, seed=7, cost_model=cm,
        latency_profile="FIXED", fixed_latency_ms=50, initial_cash=Decimal("100500.00"),
    )

    # Buy Rs 1,00,000 would leave < Rs 500 after fees -> ledger blocks reservation
    buy_full = _make_approved_order(ts=t0, qty=40, limit_price="2500.00", genome_id=gid)
    assert ledger.reserve_for_order(buy_full.order_id, Decimal("100040.00")) is False

    # Smaller Rs 25,000 MIS round-trip succeeds and matches canonical Rs 26.57 explicit cost
    buy_25k = _make_approved_order(ts=t0, qty=10, limit_price="2500.00", genome_id=gid)
    buy_fees = cm.estimate_leg("RELIANCE", "MIS", "BUY", 10, Decimal("2500.00"))
    assert ledger.reserve_for_order(buy_25k.order_id, Decimal("25000.00") + buy_fees["total"]) is True
    broker.submit(buy_25k)

    t1 = t0 + timedelta(seconds=1)
    clk.advance_to(t1)
    tick1 = Tick(
        symbol="RELIANCE", instrument_token=738561, ltp=2500.0, volume=100, volume_delta=50,
        bid=2499.9, ask=2500.0, depth={"bids": [(2499.9, 100)], "asks": [(2500.0, 100)]}, timestamp=t1,
    )
    for evt in broker.on_market_event(MarketEvent(kind="TICK", ts=t1, symbol="RELIANCE", payload=tick1)):
        if isinstance(evt, FillEvent):
            ledger.apply_fill(evt)

    sell_25k = _make_approved_order(ts=t1, side="SELL", qty=10, limit_price="2500.00", genome_id=gid, stop_loss=None, take_profit=None)
    broker.submit(sell_25k)
    t2 = t1 + timedelta(seconds=1)
    clk.advance_to(t2)
    tick2 = Tick(
        symbol="RELIANCE", instrument_token=738561, ltp=2500.0, volume=200, volume_delta=50,
        bid=2500.0, ask=2500.1, depth={"bids": [(2500.0, 100)], "asks": [(2500.1, 100)]}, timestamp=t2,
    )
    for evt in broker.on_market_event(MarketEvent(kind="TICK", ts=t2, symbol="RELIANCE", payload=tick2)):
        if isinstance(evt, FillEvent):
            rt = ledger.apply_fill(evt)
            if rt is not None:
                # Per-leg rounded sum (10.54 + 16.04 = 26.58) vs exact unrounded RT (26.57) differs by at most 1 paisa
                assert abs(rt.total_cost - Decimal("26.57")) <= Decimal("0.01")
                assert rt.net_pnl == -rt.total_cost
                assert ledger.cash == Decimal("100500.00") - rt.total_cost
    assert ledger.cash == broker.reconcile().available_cash
