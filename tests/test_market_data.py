from datetime import datetime, timedelta, timezone
from queue import Full

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from app.adapters import KiteMarketDataAdapter, MockZerodhaAdapter
from app.candle_engine import CandleAggregator
from app.config import Settings
from app.kite_auth import KiteAuthClient, KiteAuthError, decrypt_session, encrypt_session
from app.main import app, market_data_service, redis_store
from app.models import Tick
from app.state_manager import MarketStateManager
from app.time_utils import IST, ensure_utc, seconds_until_next_kite_flush


def test_health_endpoint():
    with TestClient(app) as client:
        response = client.get("/health")
        assert response.status_code == 200
        assert response.json()["status"] == "ok"


def test_market_state_manager_tracks_latest_tick():
    ts = datetime(2024, 1, 2, 9, 15, 0, tzinfo=timezone.utc)
    manager = MarketStateManager(clock=lambda: ts)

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

    assert state is not None
    assert state.symbol == "RELIANCE"
    assert state.ltp == 101.5
    assert state.volume == 750
    assert state.market_data_status == "FRESH"
    assert state.spread == pytest.approx(0.2)


def test_market_state_manager_rejects_seven_day_bypass_and_copies_state():
    now = datetime(2026, 12, 18, 5, 0, 0, tzinfo=timezone.utc)
    manager = MarketStateManager(stale_threshold_seconds=30, clock=lambda: now)

    old_tick = Tick(
        symbol="reliance",
        instrument_token=123456,
        ltp=2500.0,
        volume=100,
        timestamp=now - timedelta(days=10),
        bid=2499.9,
        ask=2500.1,
    )
    manager.apply_tick(old_tick)
    state = manager.get_state("RELIANCE")
    assert state is not None
    assert state.market_data_status == "DISCONNECTED"

    # Caller mutation must not mutate internal store
    state.ltp = 1.0
    assert manager.get_state("reliance").ltp == 2500.0


def test_market_state_manager_handles_circuit_locks():
    now = datetime(2026, 12, 18, 5, 0, 0, tzinfo=timezone.utc)
    manager = MarketStateManager(clock=lambda: now)

    # First normal tick establishes non-zero bid/ask
    manager.apply_tick(
        Tick(
            symbol="TATASTEEL",
            instrument_token=895745,
            ltp=150.0,
            volume=100,
            timestamp=now,
            bid=149.9,
            ask=150.1,
        )
    )
    # Lower circuit lock: bid becomes 0.0 -> must NOT keep stale bid=149.9 or report spread=150.0
    lc_state = manager.apply_tick(
        Tick(
            symbol="TATASTEEL",
            instrument_token=895745,
            ltp=135.0,
            volume=200,
            timestamp=now + timedelta(seconds=1),
            bid=0.0,
            ask=135.0,
        )
    )
    assert lc_state.bid == 0.0
    assert lc_state.ask == 135.0
    assert lc_state.spread == 0.0
    assert lc_state.is_circuit_locked is True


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
    assert candles[0].is_closed is True
    assert candles[1].close == 101.0
    assert candles[1].volume == 11
    assert candles[4].is_closed is False


def test_candle_aggregator_forming_closed_bounds_and_ist_buckets():
    agg = CandleAggregator(timeframes=("15m",), max_candles=3)
    # 09:15 IST = 03:45 UTC (15m bucket in IST must start at 03:45 UTC, NOT 03:30/03:45 confusion)
    t0 = datetime(2026, 12, 18, 9, 15, 0)  # naive IST

    for idx in range(5):
        ts = t0 + timedelta(minutes=15 * idx)
        forming, closed = agg.apply_tick_with_closed(
            Tick(
                symbol="infy",
                instrument_token=408065,
                ltp=1500.0 + idx,
                volume=10,
                volume_delta=10,
                timestamp=ts,
            )
        )
        assert len(forming) == 1
        assert forming[0].instrument_token == 408065
        if idx == 0:
            assert closed == []
        else:
            assert len(closed) == 1
            assert closed[0].is_closed is True

    # Bounded RAM: 3 closed + 1 forming max
    only_closed = agg.get_candles("INFY", "15m", ensure_utc(t0), ensure_utc(t0) + timedelta(hours=2), include_forming=False)
    assert len(only_closed) == 3
    assert only_closed[0].ts == datetime(2026, 12, 18, 4, 0, 0, tzinfo=timezone.utc)

    with pytest.raises(ValueError):
        agg.build_candle("INFY", "3m", t0, 1.0, 1.0, 1.0, 1.0, 1)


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

    duplicate = agg.build_candle("RELIANCE", "1m", base, 100.0, 100.0, 100.0, 100.0, 200, source="broker", instrument_token=123456)
    assert duplicate is None


def test_kite_tick_normalization_delta_volume_tz_and_none_guards():
    adapter = KiteMarketDataAdapter(
        api_key="demo_key",
        access_token="demo_token",
        instrument_lookup={738561: "RELIANCE"},
    )

    # Naive IST datetime (09:15:30 IST = 03:45:30 UTC), cumulative volume_traded progression
    payload1 = {
        "instrument_token": 738561,
        "last_price": 2685.5,
        "last_traded_quantity": 500,
        "volume_traded": 15420,
        "total_volume_traded": 99999,  # Kite uses volume_traded first
        "exchange_timestamp": datetime(2026, 12, 18, 9, 15, 30),
        "depth": {
            "buy": [{"price": 2685.4, "quantity": 120}, {"price": 0.0, "quantity": 0}],
            "sell": [{"price": 2685.6, "quantity": 80}, {"price": None, "quantity": None}],
        },
    }
    t1 = adapter.normalize_tick(payload1)
    assert t1.symbol == "RELIANCE"
    assert t1.instrument_token == 738561
    assert t1.ltp == 2685.5
    assert t1.volume == 15420
    assert t1.volume_delta == 0
    assert t1.timestamp == datetime(2026, 12, 18, 3, 45, 30, tzinfo=timezone.utc)
    assert t1.bid == 2685.4
    assert t1.ask == 2685.6
    assert t1.ask - t1.bid == pytest.approx(0.2)
    assert t1.depth == {"bids": [(2685.4, 120)], "asks": [(2685.6, 80)]}

    # Cumulative tick 2 (+250 shares) then negative glitch then next IST session day
    t2 = adapter.normalize_tick(
        {
            "instrument_token": 738561,
            "last_price": 2686.0,
            "volume_traded": 15670,
            "exchange_timestamp": datetime(2026, 12, 18, 9, 15, 31),
        }
    )
    assert t2.volume_delta == 250

    t3 = adapter.normalize_tick(
        {
            "instrument_token": 738561,
            "last_price": None,  # None crash guard
            "volume_traded": 15000,  # out-of-order lower value clamped
            "exchange_timestamp": datetime(2026, 12, 18, 9, 15, 32),
        }
    )
    assert t3.ltp == 0.0
    assert t3.volume_delta == 0

    t4 = adapter.normalize_tick(
        {
            "instrument_token": 738561,
            "last_price": 2690.0,
            "volume_traded": 500,  # new trading day resets baseline cleanly
            "exchange_timestamp": datetime(2026, 12, 19, 9, 15, 0),
        }
    )
    assert t4.volume_delta == 0


def test_kite_adapter_token_subscription_queue_and_sandbox():
    class FakeWS:
        MODE_FULL = "full"

        def __init__(self):
            self.subscribed = []
            self.modes = []

        def subscribe(self, tokens):
            self.subscribed.append(list(tokens))

        def set_mode(self, mode, tokens):
            self.modes.append((mode, list(tokens)))

    adapter = KiteMarketDataAdapter(
        api_key="demo",
        access_token="tok",
        instrument_lookup={738561: "RELIANCE", 408065: "INFY"},
        sandbox_mode=True,
        sandbox_user_id="USR123",
        max_queue_size=2,
    )
    fake_ws = FakeWS()
    adapter.ws = fake_ws
    adapter.subscribe(["reliance", "UNKNOWN_SYM"])
    assert fake_ws.subscribed[-1] == [738561]
    assert fake_ws.modes[-1] == ("full", [738561])

    adapter.symbol_names = ["RELIANCE", "INFY"]
    adapter._on_connect(fake_ws, {})
    assert fake_ws.subscribed[-1] == [738561, 408065]
    assert fake_ws.modes[-1] == ("full", [738561, 408065])

    # Non-blocking bounded tick queue
    adapter._on_ticks(fake_ws, [{"instrument_token": 738561, "last_price": 100.0}, {"instrument_token": 408065, "last_price": 200.0}])
    drained = adapter.drain_ticks()
    assert len(drained) == 2
    assert drained[0].symbol == "RELIANCE"

    # Deterministic mock tokens via crc32
    mock1 = MockZerodhaAdapter(["RELIANCE"]).stream_ticks()[0]
    mock2 = MockZerodhaAdapter(["RELIANCE"]).stream_ticks()[0]
    assert mock1.instrument_token == mock2.instrument_token


def test_kite_auth_url_security_and_fernet_encryption():
    auth_strict = KiteAuthClient(api_key="", api_secret="", redirect_url="https://example.com/callback")
    with pytest.raises(KiteAuthError):
        auth_strict.exchange_request_token("abc123")

    auth = KiteAuthClient(
        api_key="demo_key",
        api_secret="demo_secret",
        redirect_url="https://example.com/callback",
        allow_mock_auth=True,
    )
    login_url = auth.login_url()
    assert "kite.zerodha.com/connect/login" in login_url
    assert "api_key=demo_key" in login_url
    assert "redirect_uri=https%3A%2F%2Fexample.com%2Fcallback" in login_url

    session = auth.build_session_payload(request_token="abc123", access_token="tok-1", refresh_token="ref-2", user_id="ZY1234")
    assert session["request_token"] == "abc123"
    assert session["access_token"] == "tok-1"
    assert session["refresh_token"] == "ref-2"
    assert "api_secret" not in session

    callback_session = auth.exchange_request_token("abc123")
    assert callback_session["request_token"] == "abc123"
    assert callback_session["access_token"]
    assert "api_secret" not in callback_session

    key = Fernet.generate_key().decode("ascii")
    sealed = encrypt_session(callback_session, key)
    assert "demo_access_token" not in sealed
    assert decrypt_session(sealed, key) == callback_session


def test_settings_env_loading_and_ist_flush_ttl(monkeypatch):
    monkeypatch.setenv("STALE_THRESHOLD_SECONDS", "45")
    monkeypatch.setenv("INSTRUMENTS", "RELIANCE, TCS ,infy")
    monkeypatch.setenv("APP_ENV", "prod")
    monkeypatch.setenv("LIVE_TRADING_ENABLED", "false")
    loaded = Settings.from_env()
    assert loaded.stale_threshold_seconds == 45
    assert loaded.instruments == ["RELIANCE", "TCS", "INFY"]
    assert loaded.app_env == "prod"
    assert loaded.live_trading_enabled is False

    # 04:00 IST -> flush at 05:55 IST same day = 6900s
    t_before = datetime(2026, 12, 18, 4, 0, 0, tzinfo=IST).astimezone(timezone.utc)
    assert seconds_until_next_kite_flush(t_before) == 6900
    # 09:00 IST -> flush at 05:55 IST next day = (24h - 3h05m) = 75300s
    t_after = datetime(2026, 12, 18, 9, 0, 0, tzinfo=IST).astimezone(timezone.utc)
    assert seconds_until_next_kite_flush(t_after) == 75300

    # Default local settings avoid Windows IPv6 localhost fallback stalls
    monkeypatch.delenv("REDIS_URL", raising=False)
    monkeypatch.delenv("POSTGRES_URL", raising=False)
    monkeypatch.delenv("KITE_REDIRECT_URL", raising=False)
    defaults = Settings(_env_file=None)
    assert "127.0.0.1" in defaults.redis_url
    assert "127.0.0.1" in defaults.postgres_url
    assert "127.0.0.1" in defaults.kite_redirect_url


def test_auth_login_and_callback_routes(monkeypatch):
    fake_store = {}

    class MemRedis:
        def set(self, k, v, ex=None):
            fake_store[k] = (v, ex)
            return True

        def get(self, k):
            row = fake_store.get(k)
            return row[0] if row else None

        def ping(self):
            return True

    monkeypatch.setattr(redis_store, "_client", MemRedis())
    from app import main as main_mod

    monkeypatch.setattr(main_mod.settings, "allow_mock_auth", True)
    monkeypatch.setattr(main_mod.settings, "kite_session_enc_key", Fernet.generate_key().decode("ascii"))

    with TestClient(app) as client:
        # Startup lifespan must NEVER write stub {"status": "ready"} to market:{symbol}
        assert "market:RELIANCE" not in fake_store

        response = client.get("/auth/login", follow_redirects=False)
        assert response.status_code == 307
        assert "kite.zerodha.com/connect/login" in response.headers["location"]

        callback = client.get("/auth/callback?request_token=abc123")
        assert callback.status_code == 200
        body = callback.json()
        assert body["status"] == "session_created"
        assert body["request_token"] == "abc123"
        assert body["session_persisted"] is True
        # Zero secrets or tokens leaked in HTTP JSON
        assert "access_token" not in body
        assert "refresh_token" not in body
        assert "api_secret" not in body
        assert "kite:session:active" in fake_store

    # Lowercase symbol works in MarketDataService and ephemeral buffer purges cleanly
    market_data_service.ingest_tick(
        Tick(
            symbol="sbin",
            instrument_token=779521,
            ltp=800.0,
            volume=50,
            timestamp=datetime.now(timezone.utc),
        )
    )
    assert market_data_service.get_state("SBIN") is not None
    assert market_data_service.ephemeral_tick_count() >= 1
    purged = market_data_service.purge_ephemeral_buffer()
    assert purged >= 1
    assert market_data_service.ephemeral_tick_count() == 0
