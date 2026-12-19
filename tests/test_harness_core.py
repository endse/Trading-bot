from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from app.harness import (
    CircuitUpdate,
    DecimalCandle,
    DecimalMarketState,
    MarketEvent,
    RegimeSnapshot,
    SimClock,
    WallClock,
)
from app.models import Candle, MarketState


def test_sim_clock_monotonic_utc_and_wall_clock():
    start = datetime(2026, 12, 21, 9, 15, tzinfo=timezone(timedelta(hours=5, minutes=30)))
    clk = SimClock(start)
    assert clk.now() == datetime(2026, 12, 21, 3, 45, tzinfo=timezone.utc)
    assert clk.advance_by(timedelta(seconds=30)) == datetime(2026, 12, 21, 3, 45, 30, tzinfo=timezone.utc)
    assert clk.advance_to(datetime(2026, 12, 21, 3, 46, tzinfo=timezone.utc)) == datetime(
        2026, 12, 21, 3, 46, tzinfo=timezone.utc
    )

    with pytest.raises(ValueError, match="backwards"):
        clk.advance_to(datetime(2026, 12, 21, 3, 45, tzinfo=timezone.utc))
    with pytest.raises(ValueError, match="non-negative"):
        clk.advance_by(timedelta(seconds=-1))

    assert WallClock().now().tzinfo == timezone.utc


def test_decimal_candle_and_market_state_avoid_float_drift():
    candle = Candle(
        symbol="reliance",
        instrument_token=738561,
        timeframe="5m",
        ts=datetime(2026, 12, 21, 9, 15),
        open=2685.5,
        high=2685.9,
        low=2685.1,
        close=2685.6,
        volume=1500,
    )
    dc = DecimalCandle.from_candle(candle)
    assert dc.symbol == "RELIANCE"
    assert dc.open == Decimal("2685.5")
    assert dc.close == Decimal("2685.6")
    assert dc.ts.tzinfo == timezone.utc
    assert (dc.close - dc.open) == Decimal("0.1")

    ms = MarketState(
        symbol="tcs",
        instrument_token=2953217,
        ltp=4120.1,
        bid=4120.0,
        ask=4120.2,
        spread=0.2,
        volume=2000,
        market_data_status="FRESH",
    )
    dms = DecimalMarketState.from_market_state(ms)
    assert dms.symbol == "TCS"
    assert dms.ask - dms.bid == Decimal("0.2")
    assert MarketEvent(kind="BAR_CLOSE", ts=dc.ts, symbol="reliance", payload=dc).symbol == "RELIANCE"

    with pytest.raises(ValueError, match="lower_circuit_limit"):
        CircuitUpdate(symbol="TCS", instrument_token=1, lower_circuit_limit=Decimal("200"), upper_circuit_limit=Decimal("100"))
    with pytest.raises(ValueError, match="risk_scale"):
        RegimeSnapshot(
            regime="TREND_LOWVOL",
            confidence=0.8,
            vol_zscore=0.2,
            veto_active=False,
            risk_scale=1.5,
            valid_until=dc.ts,
        )


def test_strategy_genome_ast_safety_and_cash_only_sentinel():
    from uuid import uuid4

    from app.harness.genome import ASTNode, CompiledPolicy, NicheTarget, StrategyGenome, evaluate_ast

    ast = ASTNode(
        op="and",
        left=ASTNode(op="gt", left=ASTNode(op="feature", feature="vwap_zscore"), right=ASTNode(op="const", value=1.0)),
        right=ASTNode(op="lt", left=ASTNode(op="feature", feature="rsi_norm"), right=ASTNode(op="const", value=0.6)),
    )
    assert evaluate_ast(ast, {"vwap_zscore": 1.5, "rsi_norm": 0.2}) == 1.0
    assert evaluate_ast(ast, {"vwap_zscore": 0.5, "rsi_norm": 0.2}) == 0.0

    # Depth 4 must be rejected (max depth <= 3)
    with pytest.raises(ValueError, match="maximum allowed depth"):
        ASTNode(
            op="gt",
            left=ASTNode(
                op="add",
                left=ASTNode(
                    op="add",
                    left=ASTNode(op="add", left=ASTNode(op="const", value=1.0), right=ASTNode(op="const", value=1.0)),
                    right=ASTNode(op="const", value=1.0),
                ),
                right=ASTNode(op="const", value=1.0),
            ),
            right=ASTNode(op="const", value=0.0),
        )

    niche = NicheTarget(regime="TREND_LOWVOL", horizon_class="MIS_5M", turnover_bin="MEDIUM")
    with pytest.raises(ValueError, match="max 5 features"):
        StrategyGenome(
            genome_id=uuid4(),
            name="too_many",
            generation=0,
            niche_target=niche,
            symbols=("reliance",),
            primary_family="ema_pullback",
            feature_weights={"a": 0.2, "b": 0.2, "c": 0.2, "d": 0.2, "e": 0.1, "f": 0.1},
        )

    sentinel = StrategyGenome(
        genome_id=uuid4(),
        name="CASH_ONLY",
        generation=0,
        niche_target=niche,
        symbols=("reliance",),
        primary_family="cash_only",
        feature_weights={},
        signal_ast=ast,
    )
    assert sentinel.symbols == ("RELIANCE",)
    policy = CompiledPolicy(sentinel)
    assert policy.score({"vwap_zscore": 2.0, "rsi_norm": 0.0}) == 0.0


def test_in_memory_postgres_and_kite_live_feeds():
    from app.harness.feeds import InMemoryEventFeed, KiteLiveFeed, PostgresBarFeed
    from app.models import Tick
    from app.service import MarketDataService
    from app.sim.session_fsm import SessionFSM

    t1 = datetime(2026, 12, 21, 3, 45, tzinfo=timezone.utc)
    t2 = datetime(2026, 12, 21, 3, 50, tzinfo=timezone.utc)
    c1 = DecimalCandle("RELIANCE", 738561, "5m", t1, Decimal("1300"), Decimal("1305"), Decimal("1298"), Decimal("1302"), 500)
    c2 = DecimalCandle("RELIANCE", 738561, "5m", t2, Decimal("1302"), Decimal("1308"), Decimal("1301"), Decimal("1307"), 600)

    # InMemoryEventFeed sorts chronologically
    mem_feed = InMemoryEventFeed(
        [
            MarketEvent(kind="BAR_CLOSE", ts=t2, symbol="RELIANCE", payload=c2),
            MarketEvent(kind="BAR_CLOSE", ts=t1, symbol="RELIANCE", payload=c1),
        ]
    )
    assert [e.ts for e in mem_feed.iter_events()] == [t1, t2]

    # PostgresBarFeed paginates using cursor and interleaves SessionFSM phases
    class StubStore:
        def __init__(self):
            self.calls = 0

        def query_candles(self, *, symbol, timeframe, start, end, limit, cursor, price_basis):
            self.calls += 1
            if cursor is None:
                return [
                    Candle(
                        symbol=symbol, instrument_token=738561, timeframe=timeframe, ts=t1,
                        open=1300, high=1305, low=1298, close=1302, volume=500, price_basis=price_basis,
                    )
                ], t1.isoformat(), True
            return [
                Candle(
                    symbol=symbol, instrument_token=738561, timeframe=timeframe, ts=t2,
                    open=1302, high=1308, low=1301, close=1307, volume=600, price_basis=price_basis,
                )
            ], None, False

    pg_store = StubStore()
    pg_feed = PostgresBarFeed(
        pg_store,  # type: ignore[arg-type]
        symbols=["reliance"],
        timeframes=("5m",),
        start=t1,
        end=t2,
        session_fsm=SessionFSM(),
    )
    pg_events = list(pg_feed.iter_events())
    assert pg_store.calls == 2
    assert [e.kind for e in pg_events] == ["SESSION_PHASE", "BAR_CLOSE", "BAR_CLOSE"]
    assert pg_events[0].payload.phase == "CONTINUOUS_ACTIVE"  # type: ignore[union-attr]

    # KiteLiveFeed reads ephemeral MarketDataService buffer & purges cleanly at EOD
    svc = MarketDataService()
    svc.ingest_tick(Tick(symbol="RELIANCE", instrument_token=738561, ltp=1305.0, volume=100, timestamp=t1))
    svc.ingest_tick(Tick(symbol="TCS", instrument_token=2953217, ltp=4100.0, volume=50, timestamp=t2))
    live_feed = KiteLiveFeed(svc, symbols=["RELIANCE"])
    drained = list(live_feed.iter_events())
    assert len(drained) == 1
    assert drained[0].symbol == "RELIANCE"
    assert list(live_feed.iter_events()) == []  # cursor advanced
    purged = live_feed.purge_session_buffer()
    assert purged == 2
    assert svc.ephemeral_tick_count() == 0


def test_ohlcv_feature_engine_ist_vwap_rollover_and_circuit_spread():
    from app.harness.features import OHLCVFeatureEngine
    from app.models import Tick

    eng = OHLCVFeatureEngine(primary_timeframe="5m")
    # Day 1 IST session: 2026-12-21 09:15 IST == 03:45 UTC
    t1 = datetime(2026, 12, 21, 3, 45, tzinfo=timezone.utc)
    t2 = datetime(2026, 12, 21, 3, 50, tzinfo=timezone.utc)
    t_next_day = datetime(2026, 12, 22, 3, 45, tzinfo=timezone.utc)

    b1 = DecimalCandle("RELIANCE", 738561, "5m", t1, Decimal("1300"), Decimal("1310"), Decimal("1295"), Decimal("1305"), 1000)
    b2 = DecimalCandle("RELIANCE", 738561, "5m", t2, Decimal("1305"), Decimal("1320"), Decimal("1302"), Decimal("1318"), 2000)
    snap1 = eng.update(MarketEvent(kind="BAR_CLOSE", ts=t1, symbol="RELIANCE", payload=b1))
    assert snap1 is not None
    assert snap1.feature_schema == "v1_ohlcv"
    assert snap1.obi_1 is None and snap1.ofi_delta is None and snap1.micro_price is None
    assert snap1.tick_size == Decimal("0.10")
    assert snap1.atr_14["5m"] == Decimal("15.0000")

    snap2 = eng.update(MarketEvent(kind="BAR_CLOSE", ts=t2, symbol="RELIANCE", payload=b2))
    assert snap2 is not None
    assert snap2.rsi_norm == 1.0  # pure up move
    assert snap2.rel_vol == pytest.approx(2.0)

    # Lower circuit lock tick (bid=0.0) must report spread_bps == 0 (never 200% spread)
    lc_tick = Tick(symbol="RELIANCE", instrument_token=738561, ltp=1200.0, volume=3000, volume_delta=100, bid=0.0, ask=1200.0, timestamp=t2)
    snap_lc = eng.update(MarketEvent(kind="TICK", ts=t2, symbol="RELIANCE", payload=lc_tick))
    assert snap_lc is not None
    assert snap_lc.spread_bps == Decimal("0")

    # Next IST day resets intraday VWAP cleanly
    b_day2 = DecimalCandle("RELIANCE", 738561, "5m", t_next_day, Decimal("1400"), Decimal("1403"), Decimal("1397"), Decimal("1400"), 1000)
    snap_day2 = eng.update(MarketEvent(kind="BAR_CLOSE", ts=t_next_day, symbol="RELIANCE", payload=b_day2))
    assert snap_day2 is not None
    assert snap_day2.vwap_intraday == Decimal("1400.0000")


def test_portfolio_ledger_rs500_reserve_floor_and_same_day_cnc_refund():
    from uuid import uuid4

    from app.harness.events import FillEvent
    from app.harness.ledger import PortfolioLedger
    from app.sim.costs import ZerodhaNSECostModel

    run_id, port_id, genome_id = uuid4(), uuid4(), uuid4()
    ts = datetime(2026, 12, 21, 4, 0, tzinfo=timezone.utc)

    # 1. Exact Rs 500 account balance CANNOT trade into the Rs 500 reserve floor
    floor_ledger = PortfolioLedger(
        run_id=run_id,
        portfolio_id=port_id,
        genome_id=genome_id,
        bot_id="floor-bot",
        initial_cash=Decimal("500.00"),
        min_cash_reserve_inr=Decimal("500.00"),
    )
    assert floor_ledger.spendable_cash == Decimal("0.00")
    assert floor_ledger.reserve_for_order(uuid4(), Decimal("1.00")) is False
    assert floor_ledger.reserve_for_order(uuid4(), Decimal("250.00")) is False
    assert floor_ledger.mark_to_market({}, ts).equity == Decimal("500.00")

    # 2. Above Rs 500 reserve: partial fill adjustment + cancel release conservation
    cm = ZerodhaNSECostModel(rounding_mode="exact")
    ledger = PortfolioLedger(
        run_id=run_id,
        portfolio_id=port_id,
        genome_id=genome_id,
        bot_id="main-bot",
        initial_cash=Decimal("101000.00"),
        min_cash_reserve_inr=Decimal("500.00"),
        cost_model=cm,
    )
    # Cannot reserve Rs 100,600 (would leave only Rs 400 < Rs 500 reserve)
    assert ledger.reserve_for_order(uuid4(), Decimal("100600.00")) is False

    # Same-day CNC buy (40 @ Rs 2500 = Rs 1,00,000) then partial/full sell on same IST day
    buy_ord = uuid4()
    buy_fees = cm.estimate_leg("RELIANCE", "CNC", "BUY", 40, Decimal("2500"))
    needed = Decimal("100000.00") + buy_fees["total"]
    assert ledger.reserve_for_order(buy_ord, needed) is True

    partial_buy = FillEvent(
        fill_id=uuid4(), order_id=buy_ord, broker_order_id="B1", broker_trade_id="T1",
        run_id=run_id, portfolio_id=port_id, genome_id=genome_id, bot_id="main-bot",
        symbol="RELIANCE", product="CNC", side="BUY", qty=20,
        fill_price=Decimal("2500"), ref_mid_price=Decimal("2500"), slippage_bps=Decimal("0"),
        fees_breakdown={k: v / Decimal("2") for k, v in buy_fees.items()},
        total_fee=buy_fees["total"] / Decimal("2"),
        ts=ts,
    )
    assert ledger.apply_fill(partial_buy) is None
    # Duplicate exchange trade ID must be ignored idempotently
    assert ledger.apply_fill(partial_buy) is None
    assert ledger.reserved_cash > Decimal("0.00")

    rem_buy = FillEvent(
        fill_id=uuid4(), order_id=buy_ord, broker_order_id="B1", broker_trade_id="T2",
        run_id=run_id, portfolio_id=port_id, genome_id=genome_id, bot_id="main-bot",
        symbol="RELIANCE", product="CNC", side="BUY", qty=20,
        fill_price=Decimal("2500"), ref_mid_price=Decimal("2500"), slippage_bps=Decimal("0"),
        fees_breakdown={k: v / Decimal("2") for k, v in buy_fees.items()},
        total_fee=buy_fees["total"] / Decimal("2"),
        ts=ts + timedelta(seconds=1),
    )
    ledger.apply_fill(rem_buy)
    assert ledger.reserved_cash == Decimal("0.00")

    # Oversell (net-short flip) must raise ValueError
    bad_sell = FillEvent(
        fill_id=uuid4(), order_id=uuid4(), broker_order_id="S-BAD", broker_trade_id="T-BAD",
        run_id=run_id, portfolio_id=port_id, genome_id=genome_id, bot_id="main-bot",
        symbol="RELIANCE", product="CNC", side="SELL", qty=41,
        fill_price=Decimal("2510"), ref_mid_price=Decimal("2510"), slippage_bps=Decimal("0"),
        fees_breakdown={}, total_fee=Decimal("0"), ts=ts + timedelta(minutes=5),
    )
    with pytest.raises(ValueError, match="Net-short flip blocked"):
        ledger.apply_fill(bad_sell)

    # Full same-day CNC sell triggers Rs 112.00 statutory tax credit refund
    sell_fees = cm.estimate_leg("RELIANCE", "CNC", "SELL", 40, Decimal("2500"), is_same_day_cnc=True)
    sell_fill = FillEvent(
        fill_id=uuid4(), order_id=uuid4(), broker_order_id="S1", broker_trade_id="T3",
        run_id=run_id, portfolio_id=port_id, genome_id=genome_id, bot_id="main-bot",
        symbol="RELIANCE", product="CNC", side="SELL", qty=40,
        fill_price=Decimal("2500"), ref_mid_price=Decimal("2500"), slippage_bps=Decimal("0"),
        fees_breakdown=sell_fees, total_fee=sell_fees["total"], ts=ts + timedelta(minutes=10),
    )
    rt = ledger.apply_fill(sell_fill)
    assert rt is not None
    assert rt.tax_bucket == "SPECULATIVE_INTRADAY"
    assert rt.gross_pnl == Decimal("0.00")
    # Net cash = initial - total same-day CNC costs (0 brok + 25 STT + 6.14 exch + 0.20 SEBI + 3 stamp + 1.14 GST = 35.48)
    expected_cost = cm.estimate_roundtrip("RELIANCE", "CNC", 40, Decimal("2500"), is_same_day_cnc=True).total_explicit_cost
    assert abs(rt.total_cost - expected_cost) <= Decimal("0.02")
    assert ledger.positions == {}
