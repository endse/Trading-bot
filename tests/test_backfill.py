from __future__ import annotations

import gzip
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

import pytest

from app.sim.session_fsm import MarketHoliday, SessionFSM
from scripts.backfill import (
    TokenBucketRateLimiter,
    build_sample_history,
    fetch_kite_session_warmup,
    load_corporate_actions_csv,
    load_market_holidays_csv,
    load_ohlcv_csv,
    load_universe_membership_csv,
    sync_instruments_master,
)

IST = ZoneInfo("Asia/Kolkata")


class _StubHarnessStore:
    def __init__(self) -> None:
        self.instruments: list[dict] = []
        self.candles: list = []
        self.cas: list[dict] = []
        self.universe: list[dict] = []
        self.holidays: list[dict] = []

    def upsert_instrument(self, **kw) -> None:
        self.instruments.append(kw)

    def save_candles_bulk(self, candles) -> int:
        self.candles.extend(candles)
        return len(candles)

    def upsert_corporate_action(self, **kw) -> None:
        self.cas.append(kw)

    def upsert_universe_membership(self, **kw) -> None:
        self.universe.append(kw)

    def upsert_market_holiday(self, **kw) -> None:
        self.holidays.append(kw)


class _StubRedis:
    def __init__(self) -> None:
        self.data: dict = {}

    def set_state(self, k, v, *, ttl_seconds=None) -> bool:
        del ttl_seconds
        self.data[k] = v
        return True


def test_build_sample_history_preserved():
    ticks = build_sample_history()
    assert len(ticks) == 10
    assert ticks[0].symbol == "RELIANCE"


def test_sync_instruments_master_gzip_and_kite_client_keyed_by_exchange_symbol():
    csv_text = (
        "instrument_token,tradingsymbol,exchange,segment,instrument_type,lot_size,tick_size\n"
        "738561,RELIANCE,NSE,NSE,EQ,1,0.10\n"
        "779521,SBIN,NSE,NSE,EQ,1,0.05\n"
        "999999,RELIANCE,BSE,BSE,EQ,1,0.05\n"
    )
    gz_bytes = gzip.compress(csv_text.encode("utf-8"))
    store = _StubHarnessStore()
    redis = _StubRedis()

    master = sync_instruments_master(
        source_csv=gz_bytes,
        exchange="NSE",
        harness_store=store,  # type: ignore[arg-type]
        redis_store=redis,  # type: ignore[arg-type]
        fno_symbols=["RELIANCE"],
    )
    assert set(master.keys()) == {"NSE:RELIANCE", "NSE:SBIN"}
    assert master["NSE:RELIANCE"]["tick_size"] == 0.10
    assert master["NSE:RELIANCE"]["cas_eligible"] is True
    assert master["NSE:SBIN"]["tick_size"] == 0.05
    assert "instrument:master:NSE" in redis.data
    assert redis.data["instrument:lookup:NSE"]["ticks"]["RELIANCE"] == 0.10
    assert len(store.instruments) == 2

    class _FakeKite:
        def instruments(self, exch):
            assert exch == "NSE"
            return [
                {"instrument_token": 408065, "tradingsymbol": "INFY", "exchange": "NSE", "segment": "NSE", "instrument_type": "EQ", "lot_size": 1, "tick_size": 0.10}
            ]

    m2 = sync_instruments_master(kite_client=_FakeKite(), exchange="NSE")
    assert "NSE:INFY" in m2


def test_load_ohlcv_csv_session_hygiene_cas_pilot_and_split_adjustment():
    holidays = {date(2026, 12, 25): MarketHoliday(session_date=date(2026, 12, 25), kind="HOLIDAY", description="Christmas")}
    fsm = SessionFSM(holidays=holidays, is_fno_eligible=True, enable_cas_pilot_replay=True)
    csv_text = (
        "timestamp,symbol,instrument_token,open,high,low,close,volume\n"
        "2026-10-12 09:05:00,RELIANCE,738561,1500,1505,1498,1502,1000\n"  # Pre-open -> filtered
        "2026-10-12 09:20:00,RELIANCE,738561,1500,1510,1495,1505,5000\n"  # Valid + pre-split
        "2026-10-12 15:20:00,RELIANCE,738561,1505,1508,1502,1506,2000\n"  # Aug-Dec 2026 pilot CAS -> filtered!
        "2026-12-21 15:20:00,RELIANCE,738561,750,755,748,752,3000\n"     # Post Dec-7 CAS (15:30 start) -> valid + post-split
        "2026-12-25 10:00:00,RELIANCE,738561,750,755,748,752,3000\n"     # Holiday -> filtered
    )
    store = _StubHarnessStore()
    raw_c, adj_c = load_ohlcv_csv(
        csv_text,
        timeframe="5m",
        corporate_actions=[{"symbol": "RELIANCE", "ex_date": date(2026, 11, 1), "cum_price_factor": 0.5}],
        session_fsm=fsm,
        harness_store=store,  # type: ignore[arg-type]
    )
    assert len(raw_c) == 2
    assert len(adj_c) == 2
    # Naive IST 09:20 -> 03:50 UTC
    assert raw_c[0].ts == datetime(2026, 10, 12, 3, 50, tzinfo=timezone.utc)
    assert raw_c[0].open == 1500.0 and raw_c[0].price_basis == "RAW"
    assert adj_c[0].open == 750.0 and adj_c[0].price_basis == "ADJUSTED"
    # Post-ex-date bar stays unadjusted
    assert adj_c[1].open == 750.0
    assert len(store.candles) == 4


def test_reference_loaders_and_kite_warmup_throttle():
    store = _StubHarnessStore()
    cas = load_corporate_actions_csv(
        "symbol,ex_date,action_type,cum_price_factor\nRELIANCE,2026-11-01,SPLIT,0.5\n",
        harness_store=store,  # type: ignore[arg-type]
    )
    assert len(cas) == 1 and len(store.cas) == 1

    uni = load_universe_membership_csv(
        "as_of_date,index_name,symbol,is_active,liquidity_rank\n2026-12-01,NIFTY50,RELIANCE,true,1\n",
        harness_store=store,  # type: ignore[arg-type]
    )
    assert len(uni) == 1 and len(store.universe) == 1

    hols = load_market_holidays_csv(
        "holiday_date,kind,description\n2026-12-25,HOLIDAY,Christmas\n",
        harness_store=store,  # type: ignore[arg-type]
    )
    assert hols[0]["kind"] == "HOLIDAY_WEEKEND" and len(store.holidays) == 1

    # Rate limiter rejects > 3 req/s and sleeps deterministically at 2 req/s
    with pytest.raises(ValueError):
        TokenBucketRateLimiter(rate_per_sec=4.0)
    sleeps: list[float] = []
    t_now = [100.0]
    limiter = TokenBucketRateLimiter(
        rate_per_sec=2.0,
        clock=lambda: t_now[0],
        sleep_fn=lambda d: (sleeps.append(d), t_now.__setitem__(0, t_now[0] + d)),
    )
    limiter.acquire()
    limiter.acquire()
    assert sleeps and abs(sleeps[0] - 0.5) < 1e-6

    class _FakeKiteHist:
        def historical_data(self, tok, start, end, interval):
            assert tok == 738561 and interval == "5minute"
            return [
                {"date": datetime(2026, 12, 21, 9, 20, tzinfo=IST), "open": 1500, "high": 1505, "low": 1499, "close": 1504, "volume": 1000},
                {"date": datetime(2026, 12, 21, 15, 50, tzinfo=IST), "open": 1504, "high": 1505, "low": 1500, "close": 1502, "volume": 500},
            ]

    bars = fetch_kite_session_warmup(
        _FakeKiteHist(),
        instrument_token=738561,
        symbol="RELIANCE",
        interval="5minute",
        from_dt=datetime(2026, 12, 18, 0, 0, tzinfo=timezone.utc),
        to_dt=datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc),
        rate_limiter=limiter,
    )
    assert len(bars) == 1
    assert bars[0].timeframe == "5m"
    assert bars[0].ts == datetime(2026, 12, 21, 3, 50, tzinfo=timezone.utc)

    # Exceeding Kite 100d 5m cap raises ValueError
    with pytest.raises(ValueError, match="exceeds Kite cap"):
        fetch_kite_session_warmup(
            _FakeKiteHist(),
            instrument_token=738561,
            symbol="RELIANCE",
            interval="5minute",
            from_dt=datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc),
            to_dt=datetime(2026, 12, 21, 0, 0, tzinfo=timezone.utc),
            rate_limiter=limiter,
        )
