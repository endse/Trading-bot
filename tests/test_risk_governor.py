from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4

import pytest
from hypothesis import given, settings, strategies as st

from app.harness.clock import SimClock
from app.harness.events import (
    DecimalCandle,
    DecimalMarketState,
    FeatureSnapshot,
    FillEvent,
    MarketEvent,
    OrderIntent,
    RegimeSnapshot,
    SessionState,
)
from app.harness.genome import RegimeFilter, SoftRiskParams
from app.harness.ledger import PortfolioLedger
from app.models import Tick
from app.risk import HardRiskLimits, KillSwitchController, RiskGovernor
from app.sim.broker_sim import SimulatedBroker
from app.sim.costs import ZerodhaNSECostModel


def _session(
    phase: str = "CONTINUOUS_ACTIVE",
    *,
    mis_in: bool = True,
    cnc_in: bool = True,
    exits: bool = True,
) -> SessionState:
    return SessionState(
        phase=phase,  # type: ignore[arg-type]
        trading_date_ist="2026-12-21",
        is_holiday=False,
        mis_entry_allowed=mis_in,
        cnc_entry_allowed=cnc_in,
        exits_allowed=exits,
        next_transition_ts=datetime(2026, 12, 21, 9, 35, tzinfo=timezone.utc),
    )


def _market(
    sym: str = "RELIANCE",
    ltp: str = "1500.00",
    *,
    status: str = "FRESH",
    uc: str | None = "1650.00",
    lc: str | None = "1350.00",
) -> DecimalMarketState:
    px = Decimal(ltp)
    return DecimalMarketState(
        symbol=sym,
        instrument_token=738561,
        ltp=px,
        bid=px - Decimal("0.10"),
        ask=px + Decimal("0.10"),
        spread=Decimal("0.20"),
        volume=100_000,
        market_data_status=status,  # type: ignore[arg-type]
        upper_circuit_limit=Decimal(uc) if uc is not None else None,
        lower_circuit_limit=Decimal(lc) if lc is not None else None,
        ts=datetime(2026, 12, 21, 4, 30, tzinfo=timezone.utc),
    )


def _features(
    sym: str = "RELIANCE",
    ltp: str = "1500.00",
    *,
    spread_bps: str = "2.00",
    median_spread_bps: str = "2.00",
    vol_zscore: float = 0.5,
    sigma_ann: float = 0.15,
) -> FeatureSnapshot:
    px = Decimal(ltp)
    return FeatureSnapshot(
        feature_schema="v1_ohlcv",
        ts=datetime(2026, 12, 21, 4, 30, tzinfo=timezone.utc),
        symbol=sym,
        ltp=px,
        bid=px - Decimal("0.10"),
        ask=px + Decimal("0.10"),
        spread_bps=Decimal(spread_bps),
        median_spread_bps=Decimal(median_spread_bps),
        tick_size=Decimal("0.10"),
        bars_ready={},
        atr_14={"5m": Decimal("5.00")},
        sigma_ann=sigma_ann,
        realized_vol_30m=0.003,
        vol_zscore=vol_zscore,
        vwap_intraday=px,
        vwap_zscore=0.2,
        rsi_norm=0.0,
        rel_vol=1.1,
    )


def _intent(
    *,
    sym: str = "RELIANCE",
    side: str = "BUY",
    product: str = "MIS",
    order_type: str = "LIMIT",
    qty: int = 10,
    limit_price: str | None = "1500.00",
    sl: str | None = "1490.00",
    tp: str | None = "1525.00",
    edge_bps: str = "80",
    ts: datetime | None = None,
) -> OrderIntent:
    return OrderIntent(
        bot_id="bot-1",
        genome_id=uuid4(),
        symbol=sym,
        instrument_token=738561,
        product=product,  # type: ignore[arg-type]
        side=side,  # type: ignore[arg-type]
        order_type=order_type,  # type: ignore[arg-type]
        tif="DAY",
        qty=qty,
        limit_price=Decimal(limit_price) if limit_price is not None else None,
        trigger_price=None,
        stop_loss_price=Decimal(sl) if sl is not None else None,
        take_profit_price=Decimal(tp) if tp is not None else None,
        expected_edge_bps=Decimal(edge_bps),
        reason="test",
        ts=ts or datetime(2026, 12, 21, 4, 30, tzinfo=timezone.utc),
    )


def _ledger(cash: str = "100000.00") -> PortfolioLedger:
    return PortfolioLedger(
        run_id=uuid4(),
        portfolio_id=uuid4(),
        genome_id=uuid4(),
        bot_id="bot-1",
        initial_cash=Decimal(cash),
    )


def test_hard_limits_tightening_only_and_fail_closed_kill_switch():
    hard = HardRiskLimits()
    loose = SoftRiskParams(min_edge_to_cost_ratio=2.5, max_trades_per_day=25, max_hold_bars=45, breakeven_lock_r=1.5)
    rf = RegimeFilter(allowed_regimes=("TREND_LOWVOL",), min_confidence=0.50)
    eff = hard.effective_for_genome(loose, rf)
    assert eff.min_edge_cost_ratio == Decimal("3.0")
    assert eff.max_trades_per_day == 20
    assert eff.max_hold_bars == 12
    assert eff.breakeven_trigger_r == Decimal("1.0")
    assert eff.min_regime_confidence == 0.65

    tight = SoftRiskParams(min_edge_to_cost_ratio=4.5, max_trades_per_day=5, max_hold_bars=6, breakeven_lock_r=0.7)
    eff_tight = hard.effective_for_genome(tight, RegimeFilter(min_confidence=0.80))
    assert eff_tight.min_edge_cost_ratio == Decimal("4.5")
    assert eff_tight.max_trades_per_day == 5
    assert eff_tight.max_hold_bars == 6
    assert eff_tight.breakeven_trigger_r == Decimal("0.7")
    assert eff_tight.min_regime_confidence == 0.80

    class BrokenRedis:
        def ping(self):
            raise RuntimeError("redis down")

        def get_raw(self, k):
            raise RuntimeError("redis down")

    ks = KillSwitchController(redis_store=BrokenRedis(), fail_closed_on_redis_error=True)  # type: ignore[arg-type]
    assert ks.is_active() is True
    assert ks.status()["fail_closed_triggered"] is True


def test_governor_blocks_l1_through_l10_and_approves_valid_entry():
    ks = KillSwitchController()
    gov = RiskGovernor(kill_switch=ks)
    ledger = _ledger("100000.00")
    ts = datetime(2026, 12, 21, 4, 30, tzinfo=timezone.utc)

    # Valid entry -> APPROVED (<= 20-char tag)
    ok = gov.evaluate(
        intent=_intent(qty=10, edge_bps="80", ts=ts),
        market=_market(),
        features=_features(),
        session=_session(),
        portfolio=ledger.view({}, ts),
    )
    assert ok.status in {"APPROVED", "CLIPPED"}
    assert ok.approved_order is not None
    assert len(ok.approved_order.client_order_tag) <= 20

    # L1: missing SL -> DEBT_INVARIANT
    no_sl = gov.evaluate(intent=_intent(sl=None), market=_market(), features=_features(), session=_session(), portfolio=ledger.view({}, ts))
    assert no_sl.status == "REJECTED" and no_sl.rule_code == "DEBT_INVARIANT"

    # L1: SL > 1.0% -> DEBT_INVARIANT
    wide_sl = gov.evaluate(intent=_intent(sl="1400.00"), market=_market(), features=_features(), session=_session(), portfolio=ledger.view({}, ts))
    assert wide_sl.status == "REJECTED" and wide_sl.rule_code == "DEBT_INVARIANT"

    # L1: SELL without position -> net-short blocked
    short_sell = gov.evaluate(intent=_intent(side="SELL", sl=None, qty=5), market=_market(), features=_features(), session=_session(), portfolio=ledger.view({}, ts))
    assert short_sell.status == "REJECTED" and short_sell.rule_code == "DEBT_INVARIANT"

    # L2: STALE feed & NO_NEW_MIS & near UC
    assert gov.evaluate(intent=_intent(), market=_market(status="STALE"), features=_features(), session=_session(), portfolio=ledger.view({}, ts)).rule_code == "SESSION_OR_STALE"
    assert gov.evaluate(intent=_intent(), market=_market(), features=_features(), session=_session("NO_NEW_MIS", mis_in=False), portfolio=ledger.view({}, ts)).rule_code == "SESSION_OR_STALE"
    assert gov.evaluate(intent=_intent(), market=_market(ltp="1640.00", uc="1650.00"), features=_features(ltp="1640.00"), session=_session(), portfolio=ledger.view({}, ts)).rule_code == "SESSION_OR_STALE"

    # L3: high vol_zscore, wide spread, low confidence, active veto
    assert gov.evaluate(intent=_intent(), market=_market(), features=_features(vol_zscore=3.5), session=_session(), portfolio=ledger.view({}, ts)).rule_code == "LOW_CONFIDENCE"
    assert gov.evaluate(intent=_intent(), market=_market(), features=_features(spread_bps="6.00", median_spread_bps="2.00"), session=_session(), portfolio=ledger.view({}, ts)).rule_code == "LOW_CONFIDENCE"
    veto_regime = RegimeSnapshot(regime="SHOCK_EVENT", confidence=0.90, vol_zscore=1.0, veto_active=True, risk_scale=1.0, valid_until=ts + timedelta(minutes=5))
    assert gov.evaluate(intent=_intent(), market=_market(), features=_features(), session=_session(), portfolio=ledger.view({}, ts), regime=veto_regime).rule_code == "LOW_CONFIDENCE"
    # Expired Tier-2 regime fails open to local quant guards
    expired_veto = RegimeSnapshot(regime="SHOCK_EVENT", confidence=0.10, vol_zscore=1.0, veto_active=True, risk_scale=0.0, valid_until=ts - timedelta(minutes=5))
    assert gov.evaluate(intent=_intent(ts=ts + timedelta(seconds=2)), market=_market(), features=_features(), session=_session(), portfolio=ledger.view({}, ts), regime=expired_veto).status in {"APPROVED", "CLIPPED"}

    # L4: insufficient edge
    assert gov.evaluate(intent=_intent(edge_bps="10"), market=_market(), features=_features(), session=_session(), portfolio=ledger.view({}, ts)).rule_code == "INSUFFICIENT_EDGE"

    # L5: CPPI cushion exhausted -> HALT
    cppi_gov = RiskGovernor(hard_limits=HardRiskLimits(cppi_enabled=True))
    ledger.cash = Decimal("90000.00")
    ledger.cppi_floor = Decimal("95000.00")
    cppi_dec = cppi_gov.evaluate(intent=_intent(ts=ts + timedelta(seconds=5)), market=_market(), features=_features(), session=_session(), portfolio=ledger.view({}, ts))
    assert cppi_dec.status == "HALT" and cppi_dec.rule_code == "CPPI_FLOOR_CAP"

    # L6: sector cap (max 2 banks)
    bank_ledger = _ledger("200000.00")
    for idx, bsym in enumerate(("HDFCBANK", "ICICIBANK")):
        bank_ledger.apply_fill(
            FillEvent(
                fill_id=uuid4(), order_id=uuid4(), broker_order_id=f"B{idx}", broker_trade_id=f"T{idx}",
                run_id=bank_ledger.run_id, portfolio_id=bank_ledger.portfolio_id, genome_id=bank_ledger.genome_id,
                bot_id="bot-1", symbol=bsym, product="MIS", side="BUY", qty=5, fill_price=Decimal("1200.00"),
                ref_mid_price=Decimal("1200.00"), slippage_bps=Decimal("0"), fees_breakdown={"brokerage": Decimal("1")},
                total_fee=Decimal("1.00"), ts=ts,
            ),
            stop_loss_price=Decimal("1190.00"),
        )
    sec_rej = gov.evaluate(intent=_intent(sym="SBIN", limit_price="800.00", sl="795.00", ts=ts + timedelta(seconds=10)), market=_market("SBIN", "800.00", uc="900.00", lc="700.00"), features=_features("SBIN", "800.00"), session=_session(), portfolio=bank_ledger.view({}, ts))
    assert sec_rej.status == "REJECTED" and sec_rej.rule_code == "POSITION_SIZER"

    # L10: mods/order cap & 3/5 reject circuit breakers
    mod_oid = uuid4()
    for _ in range(20):
        assert gov.record_modification(mod_oid, ts=ts) is True
    assert gov.record_modification(mod_oid, ts=ts) is False

    assert gov.record_broker_rejection("INFY", ts) is None
    assert gov.record_broker_rejection("INFY", ts) is None
    assert gov.record_broker_rejection("INFY", ts) == "SYMBOL_DISABLED"
    assert gov.record_broker_rejection("TCS", ts) is None
    assert gov.record_broker_rejection("TCS", ts) == "HARD_HALT"
    assert ks.is_active() is True


def test_governor_breakeven_lock_trail_flatten_and_drawdown_halt():
    gov = RiskGovernor()
    ledger = _ledger("200000.00")
    t0 = datetime(2026, 12, 21, 4, 30, tzinfo=timezone.utc)
    oid = uuid4()
    ledger.apply_fill(
        FillEvent(
            fill_id=uuid4(), order_id=oid, broker_order_id="SIM-1", broker_trade_id="TRD-1",
            run_id=ledger.run_id, portfolio_id=ledger.portfolio_id, genome_id=ledger.genome_id,
            bot_id="bot-1", symbol="RELIANCE", product="MIS", side="BUY", qty=100, fill_price=Decimal("1500.00"),
            ref_mid_price=Decimal("1500.00"), slippage_bps=Decimal("0"), fees_breakdown={"brokerage": Decimal("20")},
            total_fee=Decimal("20.00"), ts=t0,
        ),
        stop_loss_price=Decimal("1488.00"),
    )

    # +0.5R is +6.00/sh (+600), and >= 2x RT explicit (~100 -> 200) -> lock BE rounded UP (side="SELL")
    actions = gov.on_market_event(
        ts=t0 + timedelta(minutes=5),
        ledger=ledger,
        prices={"RELIANCE": Decimal("1507.00")},
        session=_session(),
        atr_by_symbol={"RELIANCE": Decimal("4.00")},
        resting_stop_order_ids={"RELIANCE": oid},
    )
    be_actions = [a for a in actions if a.reason == "BREAKEVEN_LOCK_0_5R"]
    assert len(be_actions) == 1
    assert be_actions[0].new_stop_price is not None
    assert be_actions[0].new_stop_price > Decimal("1500.00")
    assert ledger.positions["RELIANCE"].breakeven_locked is True

    # +1.0R+ -> ATR/peak profit trail ratchets higher
    trail_actions = gov.on_market_event(
        ts=t0 + timedelta(minutes=10),
        ledger=ledger,
        prices={"RELIANCE": Decimal("1520.00")},
        session=_session(),
        atr_by_symbol={"RELIANCE": Decimal("4.00")},
        resting_stop_order_ids={"RELIANCE": oid},
    )
    assert any(a.reason == "ATR_TRAIL_LOCK" for a in trail_actions)
    assert ledger.positions["RELIANCE"].stop_loss_price is not None
    assert ledger.positions["RELIANCE"].stop_loss_price > be_actions[0].new_stop_price

    # 15:15 IST MIS_FORCE_SQUAREOFF triggers CANCEL_AND_FLATTEN
    sq_actions = gov.on_market_event(
        ts=t0 + timedelta(hours=5),
        ledger=ledger,
        prices={"RELIANCE": Decimal("1519.00")},
        session=_session("MIS_FORCE_SQUAREOFF", mis_in=False, cnc_in=False, exits=True),
        resting_stop_order_ids={"RELIANCE": oid},
    )
    assert any(a.action == "CANCEL_AND_FLATTEN" and a.symbol == "RELIANCE" for a in sq_actions)

    # -5% HWM drawdown triggers HARD_HALT
    dd_ledger = _ledger("100000.00")
    dd_ledger.hwm = Decimal("100000.00")
    dd_ledger.cash = Decimal("94000.00")
    dd_actions = gov.on_market_event(ts=t0 + timedelta(minutes=1), ledger=dd_ledger, prices={}, session=_session())
    assert dd_ledger.risk_state == "HARD_HALT"
    assert any(a.action == "HARD_HALT" for a in dd_actions)


@settings(max_examples=10_000, deadline=None, derandomize=True)
@given(
    steps=st.lists(
        st.tuples(
            st.sampled_from(["BUY", "SELL", "LC_SELL"]),
            st.integers(min_value=1, max_value=25),
            st.integers(min_value=800, max_value=1800),
            st.booleans(),
            st.booleans(),
        ),
        min_size=3,
        max_size=6,
    )
)
def test_hypothesis_10000_zero_debt_fuzz(steps):
    """Property-based fuzz verifying cash >= Rs 500, equity >= 0, reserved >= 0, zero net shorts."""
    base_ts = datetime(2026, 12, 21, 4, 0, tzinfo=timezone.utc)
    clock = SimClock(base_ts)
    run_id = uuid4()
    pid = uuid4()
    ledger = PortfolioLedger(run_id=run_id, portfolio_id=pid, genome_id=uuid4(), bot_id="fuzz", initial_cash=Decimal("100000.00"))
    cost_model = ZerodhaNSECostModel(rounding_mode="exact")
    broker = SimulatedBroker(clock=clock, run_id=run_id, portfolio_id=pid, seed=7, latency_profile="FIXED", fixed_latency_ms=100, initial_cash=Decimal("100000.00"))
    gov = RiskGovernor(hard_limits=HardRiskLimits(max_orders_per_sec=10, exit_max_orders_per_sec=10, max_trades_per_day=25), cost_model=cost_model)

    open_sell_qty: dict[str, int] = {}
    order_meta: dict = {}
    last_px = Decimal("1200.00")
    session = _session()
    cur_ts = base_ts

    for idx, (action, qty, price_int, is_gap, cancel_race) in enumerate(steps):
        cur_ts = cur_ts + timedelta(seconds=2)
        clock.advance_to(cur_ts)
        px = Decimal(price_int)
        last_px = px
        lc = px if action == "LC_SELL" else Decimal("500.00")
        uc = Decimal("2500.00")
        tick = Tick(
            symbol="RELIANCE",
            instrument_token=738561,
            ltp=float(px),
            volume=10_000 + idx * 500,
            volume_delta=500,
            bid=float(px - Decimal("0.10")) if action != "LC_SELL" else 0.0,
            ask=float(px + Decimal("0.10")),
            lower_circuit=float(lc),
            upper_circuit=float(uc),
            depth={"bids": [] if action == "LC_SELL" else [(float(px - Decimal("0.10")), 50)], "asks": [(float(px + Decimal("0.10")), 50)]},
            timestamp=cur_ts,
        )

        # Deliver fills/updates from prior tick
        for evt in broker.on_market_event(MarketEvent(kind="TICK", ts=cur_ts, symbol="RELIANCE", payload=tick)):
            if isinstance(evt, FillEvent):
                meta = order_meta.get(evt.order_id, {})
                if evt.side == "SELL":
                    open_sell_qty["RELIANCE"] = max(0, open_sell_qty.get("RELIANCE", 0) - evt.qty)
                    if evt.order_id in order_meta:
                        order_meta[evt.order_id]["rem"] = max(0, order_meta[evt.order_id]["rem"] - evt.qty)
                ledger.apply_fill(evt, stop_loss_price=meta.get("sl"))
            else:
                if evt.status in {"CANCELLED", "REJECTED"}:
                    ledger.release_reservation(evt.order_id)
                    if evt.order_id in order_meta and order_meta[evt.order_id].get("side") == "SELL":
                        open_sell_qty["RELIANCE"] = max(0, open_sell_qty.get("RELIANCE", 0) - order_meta[evt.order_id]["rem"])
                        order_meta[evt.order_id]["rem"] = 0

        side = "BUY" if action == "BUY" else "SELL"
        sl = (px * Decimal("0.992")) if side == "BUY" else None
        limit_px = px if not is_gap else (px + Decimal("1.00") if side == "BUY" else max(Decimal("10.00"), px - Decimal("1.00")))
        intent = OrderIntent(
            bot_id="fuzz",
            genome_id=ledger.genome_id,
            symbol="RELIANCE",
            instrument_token=738561,
            product="MIS",
            side=side,  # type: ignore[arg-type]
            order_type="LIMIT",
            tif="DAY",
            qty=qty,
            limit_price=limit_px,
            trigger_price=None,
            stop_loss_price=sl,
            take_profit_price=px * Decimal("1.02") if side == "BUY" else None,
            expected_edge_bps=Decimal("100"),
            reason="fuzz",
            ts=cur_ts,
        )
        m_state = DecimalMarketState(
            symbol="RELIANCE", instrument_token=738561, ltp=px, bid=max(Decimal("0"), px - Decimal("0.10")),
            ask=px + Decimal("0.10"), spread=Decimal("0.20"), volume=10000, market_data_status="FRESH",
            upper_circuit_limit=uc, lower_circuit_limit=lc, ts=cur_ts,
        )
        feat = _features("RELIANCE", str(px))
        dec = gov.evaluate(
            intent=intent, market=m_state, features=feat, session=session,
            portfolio=ledger.view({"RELIANCE": px}, cur_ts), open_sell_qty_by_symbol=open_sell_qty,
        )
        if dec.status in {"APPROVED", "CLIPPED"} and dec.approved_order is not None:
            app_ord = dec.approved_order
            if ledger.reserve_for_order(app_ord.order_id, app_ord.reserved_cash):
                ack = broker.submit(app_ord)
                order_meta[app_ord.order_id] = {"side": side, "sl": app_ord.stop_loss_price, "rem": app_ord.approved_qty}
                if side == "SELL":
                    open_sell_qty["RELIANCE"] = open_sell_qty.get("RELIANCE", 0) + app_ord.approved_qty
                if cancel_race and ack.accepted:
                    broker.cancel(ack.broker_order_id)

        snap = ledger.mark_to_market({"RELIANCE": last_px}, cur_ts)
        assert snap.cash >= Decimal("500.00")
        assert snap.reserved_cash >= Decimal("0")
        assert snap.equity >= Decimal("0")
        for pos in ledger.positions.values():
            assert pos.qty > 0
