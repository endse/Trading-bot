from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Iterable, Optional

try:
    import redis  # type: ignore
except Exception:  # pragma: no cover
    redis = None

try:
    import psycopg  # type: ignore
except Exception:  # pragma: no cover
    psycopg = None


class RedisStateStore:
    def __init__(self, redis_url: str = "redis://localhost:6379/0"):
        self.redis_url = redis_url
        self._client = None
        if redis is not None:
            try:
                self._client = redis.Redis.from_url(redis_url, decode_responses=True)
            except Exception:  # pragma: no cover - runtime can be without Redis
                self._client = None

    def ping(self) -> bool:
        if self._client is None:
            return False
        try:
            return bool(self._client.ping())
        except Exception:
            return False

    def set_state(self, key: str, value: Dict[str, Any]) -> None:
        if self._client is None:
            return
        try:
            self._client.set(key, json.dumps(value, default=str))
        except Exception:
            return

    def get_state(self, key: str) -> Optional[Dict[str, Any]]:
        if self._client is None:
            return None
        raw = self._client.get(key)
        if raw is None:
            return None
        try:
            return json.loads(raw)
        except Exception:
            return {"raw": raw}


class PostgresCandleStore:
    def __init__(self, dsn: str):
        self.dsn = dsn

    def _connect(self):
        if psycopg is None:
            return None
        try:
            return psycopg.connect(self.dsn, connect_timeout=5)
        except Exception:
            return None

    def create_schema(self) -> bool:
        conn = self._connect()
        if conn is None:
            return False
        try:
            schema_path = Path(__file__).resolve().parents[1] / "storage" / "postgres" / "schema.sql"
            sql = schema_path.read_text(encoding="utf-8")
            with conn.cursor() as cur:
                cur.execute(sql)
            conn.commit()
            return True
        except Exception:
            return False
        finally:
            conn.close()

    def healthcheck(self) -> bool:
        conn = self._connect()
        if conn is None:
            return False
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT 1")
            return True
        except Exception:
            return False
        finally:
            conn.close()

    def _table_name(self, timeframe: str) -> str:
        return f"candles_{timeframe}"

    def save_candle(self, candle: Any) -> bool:
        if psycopg is None:
            return True
        conn = self._connect()
        if conn is None:
            return False
        table = self._table_name(getattr(candle, "timeframe", "1m"))
        query = (
            f"INSERT INTO {table} (instrument_token, symbol, timeframe, ts, open, high, low, close, volume, source, created_at) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
            "ON CONFLICT (instrument_token, timeframe, ts) DO UPDATE SET "
            "symbol = EXCLUDED.symbol, open = EXCLUDED.open, high = EXCLUDED.high, low = EXCLUDED.low, close = EXCLUDED.close, "
            "volume = EXCLUDED.volume, source = EXCLUDED.source, created_at = EXCLUDED.created_at"
        )
        params = (
            getattr(candle, "instrument_token", 0),
            getattr(candle, "symbol", "UNKNOWN"),
            getattr(candle, "timeframe", "1m"),
            getattr(candle, "ts", None),
            getattr(candle, "open", 0.0),
            getattr(candle, "high", 0.0),
            getattr(candle, "low", 0.0),
            getattr(candle, "close", 0.0),
            getattr(candle, "volume", 0),
            getattr(candle, "source", "broker"),
            getattr(candle, "created_at", None),
        )
        try:
            with conn.cursor() as cur:
                cur.execute(query, params)
            conn.commit()
            return True
        except Exception:
            return False
        finally:
            conn.close()

    def save_many(self, candles: Iterable[Any]) -> int:
        saved = 0
        for candle in candles:
            if self.save_candle(candle):
                saved += 1
        return saved
