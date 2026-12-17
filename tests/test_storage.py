import json
from datetime import datetime, timezone

from app.models import Candle
from app.storage import PostgresCandleStore, RedisStateStore


class FakeRedisClient:
    def __init__(self):
        self.store = {}

    def set(self, key, value):
        self.store[key] = value
        return True

    def get(self, key):
        return self.store.get(key)


class FakeCursor:
    def __init__(self):
        self.executed = []

    def execute(self, query, params):
        self.executed.append((query, params))

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        return False


class FakeConnection:
    def __init__(self):
        self.cursor_obj = FakeCursor()

    def cursor(self):
        return self.cursor_obj

    def commit(self):
        pass

    def close(self):
        pass


def test_redis_state_store_round_trip_uses_json():
    store = RedisStateStore(redis_url="redis://localhost:6379/0")
    store._client = FakeRedisClient()

    payload = {"symbol": "RELIANCE", "ltp": 101.5, "status": "FRESH"}
    store.set_state("market:RELIANCE", payload)
    loaded = store.get_state("market:RELIANCE")

    assert loaded == payload


def test_postgres_candle_store_executes_upsert(monkeypatch):
    fake_conn = FakeConnection()

    def fake_connect(dsn, *args, **kwargs):
        assert dsn
        assert kwargs.get("connect_timeout") is not None
        return fake_conn

    monkeypatch.setattr("app.storage.psycopg.connect", fake_connect)

    store = PostgresCandleStore("postgresql://user:pass@localhost:5432/tradingbot")
    candle = Candle(
        symbol="RELIANCE",
        instrument_token=123456,
        timeframe="1m",
        ts=datetime(2024, 1, 2, 9, 15, 0, tzinfo=timezone.utc),
        open=100.0,
        high=101.0,
        low=99.5,
        close=100.5,
        volume=120,
        source="broker",
        created_at=datetime(2024, 1, 2, 9, 15, tzinfo=timezone.utc),
    )

    assert store.save_candle(candle) is True
    assert fake_conn.cursor_obj.executed
