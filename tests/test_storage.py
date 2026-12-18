from datetime import datetime, timezone
from uuid import uuid4

import pytest
from cryptography.fernet import Fernet

from app.models import Candle
from app.storage import PostgresCandleStore, PostgresHarnessStore, RedisStateStore


class FakeRedisClient:
    def __init__(self):
        self.store = {}
        self.ttls = {}

    def set(self, key, value, ex=None):
        self.store[key] = value
        if ex is not None:
            self.ttls[key] = ex
        return True

    def get(self, key):
        return self.store.get(key)


class FakeCursor:
    def __init__(self, rows=None):
        self.executed = []
        self._rows = rows or []

    def execute(self, query, params=None):
        self.executed.append((query, params))

    def executemany(self, query, params_seq):
        self.executed.append((query, list(params_seq)))

    def fetchall(self):
        return self._rows

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        return False


class FakeConnection:
    def __init__(self, rows=None):
        self.cursor_obj = FakeCursor(rows=rows)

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


def test_redis_state_store_ttl_error_handling_and_encrypted_session():
    class FlakyRedis(FakeRedisClient):
        def get(self, key):
            raise ConnectionError("redis down")

    store = RedisStateStore(redis_url="redis://localhost:6379/0")
    fake = FakeRedisClient()
    store._client = fake

    key = Fernet.generate_key().decode("ascii")
    store.set_encrypted_json("kite:session:active", {"access_token": "tok"}, enc_key=key, ttl_seconds=3600)
    assert fake.ttls["kite:session:active"] == 3600
    assert store.get_encrypted_json("kite:session:active", enc_key=key) == {"access_token": "tok"}

    store._client = FlakyRedis()
    assert store.get_state("market:RELIANCE") is None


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


def test_postgres_candle_store_rejects_bad_timeframe_and_missing_psycopg(monkeypatch):
    store = PostgresCandleStore("postgresql://user:pass@localhost:5432/tradingbot")
    with pytest.raises(ValueError):
        store._table_name("1m; DROP TABLE runs")

    monkeypatch.setattr("app.storage.psycopg", None)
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
    )
    assert store.save_candle(candle) is False


def test_postgres_harness_store_pooled_upserts():
    fake_conn = FakeConnection()

    class FakePool:
        def __init__(self, conn):
            self.conn = conn

        def open(self):
            pass

        def close(self):
            pass

        def connection(self):
            conn = self.conn

            class Ctx:
                def __enter__(self):
                    return conn

                def __exit__(self, exc_type, exc, tb):
                    return False

            return Ctx()

        def get_stats(self):
            return {"pool_size": 1}

    store = PostgresHarnessStore("postgresql://user:pass@localhost:5432/tradingbot", open_pool=False)
    store._pool = FakePool(fake_conn)

    assert store.healthcheck() is True
    assert store.pool_stats() == {"pool_size": 1}

    saved = store.save_candles_bulk(
        [
            Candle(
                symbol="TCS",
                instrument_token=2953217,
                timeframe="5m",
                ts=datetime(2026, 12, 18, 3, 45, 0, tzinfo=timezone.utc),
                open=3900.0,
                high=3910.0,
                low=3895.0,
                close=3905.0,
                volume=500,
                price_basis="RAW",
                volume_basis="DELTA",
            )
        ]
    )
    assert saved == 1
    store.log_risk_event(
        run_id=str(uuid4()),
        portfolio_id=None,
        genome_id=None,
        symbol="TCS",
        severity="BLOCK",
        rule_code="DEBT_INVARIANT",
        decision="REJECTED",
        detail={"reason": "test"},
        event_ts=datetime(2026, 12, 18, 4, 0, 0, tzinfo=timezone.utc),
    )
    assert len(fake_conn.cursor_obj.executed) >= 3
