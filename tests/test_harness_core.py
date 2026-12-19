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
