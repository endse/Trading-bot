from __future__ import annotations

import json
import logging
from contextlib import contextmanager
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Literal, Optional, Tuple

try:
    import redis  # type: ignore
except Exception:  # pragma: no cover
    redis = None

try:
    import psycopg  # type: ignore
except Exception:  # pragma: no cover
    psycopg = None

try:
    from psycopg_pool import ConnectionPool  # type: ignore
except Exception:  # pragma: no cover
    ConnectionPool = None  # type: ignore[assignment]

from app.kite_auth import decrypt_session, encrypt_session
from app.models import Candle
from app.time_utils import ensure_utc

logger = logging.getLogger(__name__)

VALID_TIMEFRAMES = frozenset({"1m", "5m", "15m"})


class RedisStateStore:
    def __init__(self, redis_url: str = "redis://localhost:6379/0"):
        self.redis_url = redis_url
        self._client = None
        if redis is not None:
            try:
                self._client = redis.Redis.from_url(redis_url, decode_responses=True, socket_connect_timeout=2)
            except Exception as exc:  # pragma: no cover
                logger.warning("Failed initializing Redis client: %s", exc)
                self._client = None

    def ping(self) -> bool:
        if self._client is None:
            return False
        try:
            return bool(self._client.ping())
        except Exception as exc:
            logger.debug("Redis ping failed: %s", exc)
            return False

    def set_state(self, key: str, value: Dict[str, Any], *, ttl_seconds: int | None = None) -> bool:
        if self._client is None:
            return False
        try:
            serialized = json.dumps(value, default=str)
            if ttl_seconds is not None:
                self._client.set(key, serialized, ex=ttl_seconds)
            else:
                self._client.set(key, serialized)
            return True
        except Exception as exc:
            logger.warning("Redis set_state failed for key=%s: %s", key, exc)
            return False

    def get_state(self, key: str) -> Optional[Dict[str, Any]]:
        if self._client is None:
            return None
        try:
            raw = self._client.get(key)
        except Exception as exc:
            logger.warning("Redis get_state failed for key=%s: %s", key, exc)
            return None
        if raw is None:
            return None
        try:
            return json.loads(raw)
        except Exception:
            return {"raw": raw}

    def set_raw(self, cache_key: str, value: str, *, ttl_seconds: int | None = None) -> bool:
        if self._client is None:
            return False
        try:
            if ttl_seconds is not None:
                self._client.set(cache_key, value, ex=ttl_seconds)
            else:
                self._client.set(cache_key, value)
            return True
        except Exception as exc:
            logger.warning("Redis set_raw failed for key=%s: %s", cache_key, exc)
            return False

    def get_raw(self, cache_key: str) -> Optional[str]:
        if self._client is None:
            return None
        try:
            raw = self._client.get(cache_key)
            return str(raw) if raw is not None else None
        except Exception as exc:
            logger.warning("Redis get_raw failed for key=%s: %s", cache_key, exc)
            return None

    def set_encrypted_json(
        self,
        cache_key: str,
        value: Dict[str, Any],
        *,
        enc_key: str,
        ttl_seconds: int | None = None,
    ) -> bool:
        if self._client is None or not enc_key:
            return False
        try:
            sealed = encrypt_session(value, enc_key)
            if ttl_seconds is not None:
                self._client.set(cache_key, sealed, ex=ttl_seconds)
            else:
                self._client.set(cache_key, sealed)
            return True
        except Exception as exc:
            logger.warning("Redis set_encrypted_json failed for key=%s: %s", cache_key, exc)
            return False

    def get_encrypted_json(
        self,
        cache_key: str,
        *,
        enc_key: str,
    ) -> Optional[Dict[str, Any]]:
        if self._client is None or not enc_key:
            return None
        try:
            raw = self._client.get(cache_key)
        except Exception as exc:
            logger.warning("Redis get_encrypted_json failed for key=%s: %s", cache_key, exc)
            return None
        if raw is None:
            return None
        return decrypt_session(str(raw), enc_key)

    def ttl(self, cache_key: str) -> Optional[int]:
        if self._client is None or not hasattr(self._client, "ttl"):
            return None
        try:
            remaining = int(self._client.ttl(cache_key))
            return remaining if remaining > 0 else None
        except Exception as exc:
            logger.debug("Redis ttl failed for key=%s: %s", cache_key, exc)
            return None

    def delete(self, cache_key: str) -> bool:
        if self._client is None or not hasattr(self._client, "delete"):
            return False
        try:
            self._client.delete(cache_key)
            return True
        except Exception as exc:
            logger.warning("Redis delete failed for key=%s: %s", cache_key, exc)
            return False


class PostgresCandleStore:
    def __init__(self, dsn: str):
        self.dsn = dsn

    def _connect(self):
        if psycopg is None:
            return None
        try:
            return psycopg.connect(self.dsn, connect_timeout=5)
        except Exception as exc:
            logger.warning("Postgres connection failed: %s", exc)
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
        except Exception as exc:
            logger.exception("create_schema failed: %s", exc)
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
        except Exception as exc:
            logger.warning("Postgres healthcheck failed: %s", exc)
            return False
        finally:
            conn.close()

    def _table_name(self, timeframe: str) -> str:
        if timeframe not in VALID_TIMEFRAMES:
            raise ValueError(f"Unsupported candle timeframe: {timeframe}")
        return f"candles_{timeframe}"

    def save_candle(self, candle: Any) -> bool:
        if psycopg is None:
            return False
        tf = getattr(candle, "timeframe", "1m")
        table = self._table_name(tf)
        conn = self._connect()
        if conn is None:
            return False
        query = (
            f"INSERT INTO {table} "
            "(instrument_token, symbol, timeframe, ts, open, high, low, close, volume, price_basis, volume_basis, source, created_at) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
            "ON CONFLICT (instrument_token, timeframe, ts, price_basis) DO UPDATE SET "
            "symbol = EXCLUDED.symbol, open = EXCLUDED.open, high = EXCLUDED.high, low = EXCLUDED.low, close = EXCLUDED.close, "
            "volume = EXCLUDED.volume, volume_basis = EXCLUDED.volume_basis, source = EXCLUDED.source, created_at = EXCLUDED.created_at"
        )
        params = (
            getattr(candle, "instrument_token", 0),
            str(getattr(candle, "symbol", "UNKNOWN")).upper(),
            tf,
            getattr(candle, "ts", None),
            getattr(candle, "open", 0.0),
            getattr(candle, "high", 0.0),
            getattr(candle, "low", 0.0),
            getattr(candle, "close", 0.0),
            getattr(candle, "volume", 0),
            getattr(candle, "price_basis", "ADJUSTED"),
            getattr(candle, "volume_basis", "DELTA"),
            getattr(candle, "source", "broker"),
            getattr(candle, "created_at", None) or datetime.now(timezone.utc),
        )
        try:
            with conn.cursor() as cur:
                cur.execute(query, params)
            conn.commit()
            return True
        except Exception as exc:
            logger.exception("save_candle failed on %s: %s", table, exc)
            return False
        finally:
            conn.close()

    def save_many(self, candles: Iterable[Any]) -> int:
        saved = 0
        for candle in candles:
            if self.save_candle(candle):
                saved += 1
        return saved


class PostgresHarnessStore:
    """Pooled PostgreSQL repository covering all 20 Stage 1 MVP tables."""

    def __init__(
        self,
        dsn: str,
        *,
        min_size: int = 1,
        max_size: int = 10,
        open_pool: bool = False,
    ):
        self.dsn = dsn
        self.min_size = min_size
        self.max_size = max_size
        self._pool: Any = None
        if open_pool:
            self.open()

    def open(self) -> None:
        if self._pool is not None:
            return
        if ConnectionPool is None:
            raise RuntimeError("psycopg_pool is not installed")
        self._pool = ConnectionPool(
            self.dsn,
            min_size=self.min_size,
            max_size=self.max_size,
            open=True,
            kwargs={"connect_timeout": 5},
        )

    def close(self) -> None:
        if self._pool is not None:
            try:
                self._pool.close()
            finally:
                self._pool = None

    def pool_stats(self) -> Dict[str, Any]:
        if self._pool is None:
            return {"status": "closed"}
        try:
            return dict(self._pool.get_stats())
        except Exception:
            return {"status": "open"}

    @contextmanager
    def _connection(self):
        if self._pool is None:
            self.open()
        with self._pool.connection() as conn:
            yield conn

    def healthcheck(self) -> bool:
        if self._pool is None and ConnectionPool is None:
            return False
        try:
            with self._connection() as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT 1")
            return True
        except Exception as exc:
            logger.warning("PostgresHarnessStore healthcheck failed: %s", exc)
            return False

    def apply_migrations(self, *, include_stage2: bool = False) -> None:
        base_dir = Path(__file__).resolve().parents[1] / "storage" / "postgres"
        mvp_sql = (base_dir / "001_phase1_mvp.sql").read_text(encoding="utf-8")
        with self._connection() as conn:
            conn.execute(mvp_sql)
            if include_stage2:
                stage2_sql = (base_dir / "002_stage2_prism_qd.sql").read_text(encoding="utf-8")
                conn.execute(stage2_sql)
            conn.commit()

    def _candle_table(self, timeframe: str) -> str:
        if timeframe not in VALID_TIMEFRAMES:
            raise ValueError(f"Unsupported candle timeframe: {timeframe}")
        return f"candles_{timeframe}"

    def upsert_instrument(
        self,
        *,
        instrument_token: int,
        symbol: str,
        exchange: str = "NSE",
        segment: str = "NSE",
        instrument_type: str = "EQ",
        lot_size: int = 1,
        tick_size: float = 0.05,
        cas_eligible: bool = False,
        expiry: date | None = None,
        strike: float | None = None,
    ) -> None:
        sql = (
            "INSERT INTO instruments "
            "(instrument_token, symbol, exchange, segment, instrument_type, lot_size, tick_size, cas_eligible, expiry, strike, last_synced_at) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, NOW()) "
            "ON CONFLICT (instrument_token) DO UPDATE SET "
            "symbol = EXCLUDED.symbol, exchange = EXCLUDED.exchange, segment = EXCLUDED.segment, "
            "instrument_type = EXCLUDED.instrument_type, lot_size = EXCLUDED.lot_size, tick_size = EXCLUDED.tick_size, "
            "cas_eligible = EXCLUDED.cas_eligible, expiry = EXCLUDED.expiry, strike = EXCLUDED.strike, last_synced_at = NOW()"
        )
        with self._connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    sql,
                    (
                        instrument_token,
                        symbol.strip().upper(),
                        exchange.upper(),
                        segment.upper(),
                        instrument_type.upper(),
                        lot_size,
                        tick_size,
                        cas_eligible,
                        expiry,
                        strike,
                    ),
                )
            conn.commit()

    def save_candles_bulk(self, candles: Iterable[Candle]) -> int:
        grouped: Dict[str, List[Tuple[Any, ...]]] = {}
        now_utc = datetime.now(timezone.utc)
        for c in candles:
            table = self._candle_table(c.timeframe)
            grouped.setdefault(table, []).append(
                (
                    c.instrument_token,
                    c.symbol.upper(),
                    c.timeframe,
                    ensure_utc(c.ts),
                    c.open,
                    c.high,
                    c.low,
                    c.close,
                    c.volume,
                    c.price_basis,
                    c.volume_basis,
                    c.source,
                    c.created_at or now_utc,
                )
            )
        if not grouped:
            return 0
        total = 0
        with self._connection() as conn:
            with conn.cursor() as cur:
                for table, rows in grouped.items():
                    sql = (
                        f"INSERT INTO {table} "
                        "(instrument_token, symbol, timeframe, ts, open, high, low, close, volume, price_basis, volume_basis, source, created_at) "
                        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
                        "ON CONFLICT (instrument_token, timeframe, ts, price_basis) DO UPDATE SET "
                        "symbol = EXCLUDED.symbol, open = EXCLUDED.open, high = EXCLUDED.high, low = EXCLUDED.low, "
                        "close = EXCLUDED.close, volume = EXCLUDED.volume, volume_basis = EXCLUDED.volume_basis, "
                        "source = EXCLUDED.source, created_at = EXCLUDED.created_at"
                    )
                    cur.executemany(sql, rows)
                    total += len(rows)
            conn.commit()
        return total

    def query_candles(
        self,
        *,
        symbol: str,
        timeframe: str = "5m",
        start: datetime,
        end: datetime,
        limit: int = 200,
        cursor: datetime | None = None,
        price_basis: Literal["RAW", "ADJUSTED"] = "ADJUSTED",
    ) -> Tuple[List[Candle], Optional[str], bool]:
        table = self._candle_table(timeframe)
        sym = symbol.strip().upper()
        start_utc = ensure_utc(start)
        end_utc = ensure_utc(end)
        bounded_limit = max(1, min(limit, 1000))

        params: List[Any] = [sym, timeframe, price_basis, start_utc, end_utc]
        cursor_clause = ""
        if cursor is not None:
            cursor_clause = " AND ts > %s"
            params.append(ensure_utc(cursor))
        params.append(bounded_limit + 1)

        sql = (
            f"SELECT instrument_token, symbol, timeframe, ts, open, high, low, close, volume, price_basis, volume_basis, source, created_at "
            f"FROM {table} "
            "WHERE symbol = %s AND timeframe = %s AND price_basis = %s AND ts >= %s AND ts <= %s"
            f"{cursor_clause} "
            "ORDER BY ts ASC LIMIT %s"
        )
        with self._connection() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, tuple(params))
                rows = cur.fetchall()

        has_more = len(rows) > bounded_limit
        slice_rows = rows[:bounded_limit]
        candles = [
            Candle(
                instrument_token=int(r[0]),
                symbol=str(r[1]),
                timeframe=str(r[2]),
                ts=r[3],
                open=float(r[4]),
                high=float(r[5]),
                low=float(r[6]),
                close=float(r[7]),
                volume=int(r[8]),
                price_basis=r[9],
                volume_basis=r[10],
                is_closed=True,
                source=str(r[11]),
                created_at=r[12],
            )
            for r in slice_rows
        ]
        next_cursor = candles[-1].ts.isoformat().replace("+00:00", "Z") if has_more and candles else None
        return candles, next_cursor, has_more

    def upsert_corporate_action(
        self,
        *,
        action_id: str,
        symbol: str,
        ex_date: date,
        action_type: str,
        cum_price_factor: float,
        exchange: str = "NSE",
        ratio_num: float | None = None,
        ratio_den: float | None = None,
        cash_amount: float = 0.0,
    ) -> None:
        sql = (
            "INSERT INTO corporate_actions "
            "(action_id, exchange, symbol, ex_date, action_type, ratio_num, ratio_den, cash_amount, cum_price_factor) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) "
            "ON CONFLICT (exchange, symbol, ex_date, action_type) DO UPDATE SET "
            "ratio_num = EXCLUDED.ratio_num, ratio_den = EXCLUDED.ratio_den, "
            "cash_amount = EXCLUDED.cash_amount, cum_price_factor = EXCLUDED.cum_price_factor"
        )
        with self._connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    sql,
                    (action_id, exchange.upper(), symbol.upper(), ex_date, action_type.upper(), ratio_num, ratio_den, cash_amount, cum_price_factor),
                )
            conn.commit()

    def upsert_universe_membership(
        self,
        *,
        as_of_date: date,
        index_name: str,
        symbol: str,
        is_active: bool = True,
        liquidity_rank: int | None = None,
        exchange: str = "NSE",
    ) -> None:
        sql = (
            "INSERT INTO universe_membership (as_of_date, index_name, exchange, symbol, is_active, liquidity_rank) "
            "VALUES (%s, %s, %s, %s, %s, %s) "
            "ON CONFLICT (as_of_date, index_name, exchange, symbol) DO UPDATE SET "
            "is_active = EXCLUDED.is_active, liquidity_rank = EXCLUDED.liquidity_rank"
        )
        with self._connection() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, (as_of_date, index_name.upper(), exchange.upper(), symbol.upper(), is_active, liquidity_rank))
            conn.commit()

    def upsert_market_holiday(
        self,
        *,
        holiday_date: date,
        kind: str,
        exchange: str = "NSE",
        open_time: Any = None,
        close_time: Any = None,
        mis_squareoff_time: Any = None,
        description: str | None = None,
    ) -> None:
        sql = (
            "INSERT INTO market_holidays (exchange, holiday_date, kind, open_time, close_time, mis_squareoff_time, description) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s) "
            "ON CONFLICT (exchange, holiday_date) DO UPDATE SET "
            "kind = EXCLUDED.kind, open_time = EXCLUDED.open_time, close_time = EXCLUDED.close_time, "
            "mis_squareoff_time = EXCLUDED.mis_squareoff_time, description = EXCLUDED.description"
        )
        with self._connection() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, (exchange.upper(), holiday_date, kind, open_time, close_time, mis_squareoff_time, description))
            conn.commit()

    def upsert_genome(
        self,
        *,
        genome_id: str,
        name: str,
        generation: int,
        compiled_policy_version: str,
        niche_cell: str,
        product: str,
        config_json: Dict[str, Any],
        config_hash: str,
        status: str,
        created_by: str,
    ) -> None:
        sql = (
            "INSERT INTO genomes (genome_id, name, generation, compiled_policy_version, niche_cell, product, config_json, config_hash, status, created_by) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s) "
            "ON CONFLICT (genome_id) DO UPDATE SET status = EXCLUDED.status, niche_cell = EXCLUDED.niche_cell"
        )
        with self._connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    sql,
                    (genome_id, name, generation, compiled_policy_version, niche_cell, product, json.dumps(config_json), config_hash, status, created_by),
                )
            conn.commit()

    def upsert_run(
        self,
        *,
        run_id: str,
        mode: str,
        status: str,
        data_source: str,
        seed: int,
        sim_config_json: Dict[str, Any],
        hard_limits_json: Dict[str, Any],
        data_start: datetime | None = None,
        data_end: datetime | None = None,
        summary_json: Dict[str, Any] | None = None,
    ) -> None:
        sql = (
            "INSERT INTO runs (run_id, mode, status, data_source, data_start, data_end, seed, sim_config_json, hard_limits_json, summary_json) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s::jsonb) "
            "ON CONFLICT (run_id) DO UPDATE SET status = EXCLUDED.status, ended_at = NOW(), summary_json = EXCLUDED.summary_json"
        )
        with self._connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    sql,
                    (
                        run_id,
                        mode,
                        status,
                        data_source,
                        data_start,
                        data_end,
                        seed,
                        json.dumps(sim_config_json),
                        json.dumps(hard_limits_json),
                        json.dumps(summary_json) if summary_json is not None else None,
                    ),
                )
            conn.commit()

    def upsert_portfolio(
        self,
        *,
        portfolio_id: str,
        run_id: str,
        bot_id: str,
        genome_id: str,
        initial_cash: float,
        cash: float,
        reserved_cash: float,
        equity: float,
        high_water_mark: float,
        principal_floor: float,
        day_start_equity: float = 0.0,
        risk_state: str = "ACTIVE",
    ) -> None:
        sql = (
            "INSERT INTO virtual_portfolios "
            "(portfolio_id, run_id, bot_id, genome_id, initial_cash, cash, reserved_cash, equity, day_start_equity, high_water_mark, principal_floor, risk_state) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
            "ON CONFLICT (portfolio_id) DO UPDATE SET "
            "cash = EXCLUDED.cash, reserved_cash = EXCLUDED.reserved_cash, equity = EXCLUDED.equity, "
            "day_start_equity = EXCLUDED.day_start_equity, high_water_mark = EXCLUDED.high_water_mark, "
            "principal_floor = EXCLUDED.principal_floor, risk_state = EXCLUDED.risk_state, updated_at = NOW()"
        )
        with self._connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    sql,
                    (
                        portfolio_id,
                        run_id,
                        bot_id,
                        genome_id,
                        initial_cash,
                        cash,
                        reserved_cash,
                        equity,
                        day_start_equity,
                        high_water_mark,
                        principal_floor,
                        risk_state,
                    ),
                )
            conn.commit()

    def upsert_position(
        self,
        *,
        portfolio_id: str,
        run_id: str,
        symbol: str,
        product: str,
        qty: int,
        avg_entry_price: float,
        stop_loss_price: float | None = None,
        take_profit_price: float | None = None,
        opened_ts: datetime | None = None,
    ) -> None:
        sql = (
            "INSERT INTO positions (portfolio_id, run_id, symbol, product, qty, avg_entry_price, stop_loss_price, take_profit_price, opened_ts) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) "
            "ON CONFLICT (portfolio_id, symbol, product) DO UPDATE SET "
            "qty = EXCLUDED.qty, avg_entry_price = EXCLUDED.avg_entry_price, "
            "stop_loss_price = EXCLUDED.stop_loss_price, take_profit_price = EXCLUDED.take_profit_price, updated_at = NOW()"
        )
        with self._connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    sql,
                    (
                        portfolio_id,
                        run_id,
                        symbol.upper(),
                        product.upper(),
                        qty,
                        avg_entry_price,
                        stop_loss_price,
                        take_profit_price,
                        opened_ts or datetime.now(timezone.utc),
                    ),
                )
            conn.commit()

    def upsert_order(
        self,
        *,
        order_id: str,
        run_id: str,
        portfolio_id: str,
        genome_id: str,
        client_order_tag: str,
        symbol: str,
        instrument_token: int,
        product: str,
        side: str,
        order_type: str,
        qty: int,
        status: str,
        submitted_ts: datetime,
        broker_order_id: str | None = None,
        limit_price: float | None = None,
        trigger_price: float | None = None,
    ) -> None:
        sql = (
            "INSERT INTO simulated_orders "
            "(order_id, run_id, portfolio_id, genome_id, client_order_tag, broker_order_id, symbol, instrument_token, product, side, order_type, qty, limit_price, trigger_price, status, submitted_ts) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
            "ON CONFLICT (order_id) DO UPDATE SET "
            "broker_order_id = COALESCE(EXCLUDED.broker_order_id, simulated_orders.broker_order_id), "
            "status = EXCLUDED.status, updated_at = NOW()"
        )
        with self._connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    sql,
                    (
                        order_id,
                        run_id,
                        portfolio_id,
                        genome_id,
                        client_order_tag,
                        broker_order_id,
                        symbol.upper(),
                        instrument_token,
                        product.upper(),
                        side.upper(),
                        order_type.upper(),
                        qty,
                        limit_price,
                        trigger_price,
                        status.upper(),
                        ensure_utc(submitted_ts),
                    ),
                )
            conn.commit()

    def insert_fill(
        self,
        *,
        fill_id: str,
        run_id: str,
        portfolio_id: str,
        genome_id: str,
        order_id: str,
        symbol: str,
        product: str,
        side: str,
        qty: int,
        exec_price: float,
        total_cost: float,
        executed_ts: datetime,
        broker_trade_id: str | None = None,
    ) -> bool:
        """Insert a fill idempotently (deduplicating on `(order_id, broker_trade_id)`)."""
        sql = (
            "INSERT INTO fills "
            "(fill_id, run_id, portfolio_id, genome_id, order_id, broker_trade_id, symbol, product, side, qty, exec_price, total_cost, executed_ts) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
            "ON CONFLICT DO NOTHING"
        )
        with self._connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    sql,
                    (
                        fill_id,
                        run_id,
                        portfolio_id,
                        genome_id,
                        order_id,
                        broker_trade_id,
                        symbol.upper(),
                        product.upper(),
                        side.upper(),
                        qty,
                        exec_price,
                        total_cost,
                        ensure_utc(executed_ts),
                    ),
                )
                inserted = getattr(cur, "rowcount", 1) != 0
            conn.commit()
        return inserted

    def log_risk_event(
        self,
        *,
        run_id: str,
        portfolio_id: str | None,
        genome_id: str | None,
        symbol: str | None,
        severity: str,
        rule_code: str,
        decision: str,
        detail: Dict[str, Any],
        event_ts: datetime,
    ) -> None:
        sql = (
            "INSERT INTO risk_events (run_id, portfolio_id, genome_id, symbol, severity, rule_code, decision, detail, event_ts) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s)"
        )
        with self._connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    sql,
                    (
                        run_id,
                        portfolio_id,
                        genome_id,
                        symbol.upper() if symbol else None,
                        severity.upper(),
                        rule_code.upper(),
                        decision,
                        json.dumps(detail, default=str),
                        ensure_utc(event_ts),
                    ),
                )
            conn.commit()

    def upsert_promotion_proof(
        self,
        *,
        proof_id: str,
        genome_id: str,
        backtest_run_id: str,
        paper_run_ids: Iterable[str],
        checks_json: Dict[str, Any],
        passed: bool,
        expires_at: datetime,
        approved_by: str | None = None,
        approved_at: datetime | None = None,
    ) -> None:
        sql = (
            "INSERT INTO promotion_proofs "
            "(proof_id, genome_id, backtest_run_id, paper_run_ids, checks_json, passed, approved_by, approved_at, expires_at) "
            "VALUES (%s, %s, %s, %s::uuid[], %s::jsonb, %s, %s, %s, %s) "
            "ON CONFLICT (proof_id) DO UPDATE SET "
            "checks_json = EXCLUDED.checks_json, passed = EXCLUDED.passed, "
            "approved_by = EXCLUDED.approved_by, approved_at = EXCLUDED.approved_at, expires_at = EXCLUDED.expires_at"
        )
        with self._connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    sql,
                    (
                        proof_id,
                        genome_id,
                        backtest_run_id,
                        list(paper_run_ids),
                        json.dumps(checks_json, default=str),
                        bool(passed),
                        approved_by,
                        ensure_utc(approved_at) if approved_at is not None else None,
                        ensure_utc(expires_at),
                    ),
                )
            conn.commit()

    def get_promotion_proof(self, proof_id: str) -> Optional[Dict[str, Any]]:
        sql = (
            "SELECT proof_id, genome_id, backtest_run_id, paper_run_ids, checks_json, passed, approved_by, approved_at, expires_at, created_at "
            "FROM promotion_proofs WHERE proof_id = %s"
        )
        with self._connection() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, (proof_id,))
                row = cur.fetchone()
        if row is None:
            return None
        return {
            "proof_id": str(row[0]),
            "genome_id": str(row[1]),
            "backtest_run_id": str(row[2]),
            "paper_run_ids": [str(x) for x in (row[3] or [])],
            "checks_json": row[4] if isinstance(row[4], dict) else json.loads(row[4]),
            "passed": bool(row[5]),
            "approved_by": row[6],
            "approved_at": ensure_utc(row[7]) if row[7] is not None else None,
            "expires_at": ensure_utc(row[8]),
            "created_at": ensure_utc(row[9]),
        }
