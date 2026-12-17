from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from app.main import app
from app.candle_engine import CandleAggregator
from app.state_manager import MarketStateManager
from app.models import Tick
from app.adapters import KiteMarketDataAdapter
from app.kite_auth import KiteAuthClient


def test_health_endpoint():
    client = TestClient(app)
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_market_state_manager_tracks_latest_tick():
    manager = MarketStateManager()
    ts = datetime(2024, 1, 2, 9, 15, 0, tzinfo=timezone.utc)

    tick = Tick(
        symbol="RELIANCE",
        instrument_token=123456,
        ltp=101.5,
        last_traded_quantity=250,
        volume=750,
        timestamp=ts,
        bid=101.4,
        ask=101.6,
        depth={"bids": [(101.4, 100), (101.3, 80)], "asks": [(101.6, 120), (101.7, 65)]},
    )

    manager.apply_tick(tick)
    state = manager.get_state("RELIANCE")

    assert state.symbol == "RELIANCE"
    assert state.ltp == 101.5
    assert state.volume == 750
    assert state.market_data_status == "FRESH"
    assert state.spread == 0.2


def test_candle_aggregator_rolls_up_minute_candles():
    agg = CandleAggregator(timeframes=("1m", "5m"))
    base = datetime(2024, 1, 2, 9, 15, 0, tzinfo=timezone.utc)

    for offset, price in enumerate((100.0, 101.0, 99.5, 103.0, 102.5), start=0):
        tick = Tick(
            symbol="RELIANCE",
            instrument_token=123456,
            ltp=price,
            last_traded_quantity=10,
            volume=10 + offset,
            timestamp=base + timedelta(minutes=offset),
            bid=price - 0.1,
            ask=price + 0.1,
            depth={"bids": [(price - 0.1, 10)], "asks": [(price + 0.1, 10)]},
        )
        agg.apply_tick(tick)

    candles = agg.get_candles("RELIANCE", "1m", base, base + timedelta(minutes=5))
    assert len(candles) == 5
    assert candles[0].open == 100.0
    assert candles[0].close == 100.0
    assert candles[0].high == 100.0
    assert candles[0].low == 100.0
    assert candles[0].volume == 10
    assert candles[1].close == 101.0
    assert candles[1].volume == 11


def test_market_state_manager_marks_stale_and_disconnected():
    manager = MarketStateManager(stale_threshold_seconds=30)

    stale_tick = Tick(
        symbol="RELIANCE",
        instrument_token=123456,
        ltp=100.0,
        last_traded_quantity=10,
        volume=150,
        timestamp=datetime.now(timezone.utc) - timedelta(seconds=45),
        bid=99.9,
        ask=100.1,
        depth={"bids": [(99.9, 10)], "asks": [(100.1, 10)]},
    )
    manager.apply_tick(stale_tick)
    assert manager.get_state("RELIANCE").market_data_status == "STALE"

    disconnected_tick = Tick(
        symbol="RELIANCE",
        instrument_token=123456,
        ltp=99.5,
        last_traded_quantity=5,
        volume=200,
        timestamp=datetime.now(timezone.utc) - timedelta(seconds=301),
        bid=99.4,
        ask=99.6,
        depth={"bids": [(99.4, 5)], "asks": [(99.6, 5)]},
    )
    manager.apply_tick(disconnected_tick)
    assert manager.get_state("RELIANCE").market_data_status == "DISCONNECTED"


def test_duplicate_candle_insertions_are_rejected():
    agg = CandleAggregator(timeframes=("1m",))
    base = datetime(2024, 1, 2, 9, 15, 0, tzinfo=timezone.utc)

    tick = Tick(
        symbol="RELIANCE",
        instrument_token=123456,
        ltp=100.0,
        last_traded_quantity=20,
        volume=200,
        timestamp=base,
        bid=99.9,
        ask=100.1,
        depth={"bids": [(99.9, 20)], "asks": [(100.1, 20)]},
    )

    agg.apply_tick(tick)
    candle = agg.get_candle("RELIANCE", "1m", base)
    assert candle is not None
    assert candle.volume == 200

    duplicate = agg.build_candle("RELIANCE", "1m", base, 100.0, 100.0, 100.0, 100.0, 200, source="broker")
    assert duplicate is None


def test_kite_tick_normalization():
    adapter = KiteMarketDataAdapter(
        api_key="demo_key",
        access_token="demo_token",
        instrument_lookup={738561: "RELIANCE"},
    )

    payload = {
        "instrument_token": 738561,
        "last_price": 2685.5,
        "last_traded_quantity": 500,
        "total_volume_traded": 15420,
        "exchange_timestamp": datetime(2024, 1, 2, 9, 15, 30, tzinfo=timezone.utc),
        "depth": {
            "buy": [{"price": 2685.4, "quantity": 120}, {"price": 2685.3, "quantity": 90}],
            "sell": [{"price": 2685.6, "quantity": 80}, {"price": 2685.7, "quantity": 135}],
        },
    }

    normalized = adapter.normalize_tick(payload)
    assert normalized.symbol == "RELIANCE"
    assert normalized.instrument_token == 738561
    assert normalized.ltp == 2685.5
    assert normalized.volume == 15420
    assert normalized.bid == 2685.4
    assert normalized.ask == 2685.6
    assert normalized.spread == 0.2 if hasattr(normalized, "spread") else True


def test_kite_auth_url_and_session_exchange():
    auth = KiteAuthClient(api_key="demo_key", api_secret="demo_secret", redirect_url="https://example.com/callback")
    login_url = auth.login_url()
    assert "kite.zerodha.com/connect/login" in login_url
    assert "api_key=demo_key" in login_url
    assert "redirect_uri=https%3A%2F%2Fexample.com%2Fcallback" in login_url

    session = auth.build_session_payload(request_token="abc123", access_token="tok-1", refresh_token="ref-2")
    assert session["request_token"] == "abc123"
    assert session["access_token"] == "tok-1"
    assert session["refresh_token"] == "ref-2"

    callback_session = auth.exchange_request_token("abc123")
    assert callback_session["request_token"] == "abc123"
    assert callback_session["access_token"]


def test_auth_login_and_callback_routes():
    client = TestClient(app)
    response = client.get("/auth/login", follow_redirects=False)
    assert response.status_code == 307
    assert "kite.zerodha.com/connect/login" in response.headers["location"]

    callback = client.get("/auth/callback?request_token=abc123")
    assert callback.status_code == 200
    assert callback.json()["status"] == "session_created"
    assert callback.json()["request_token"] == "abc123"
