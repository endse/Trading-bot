#!/usr/bin/env python3
"""Historical data loader, reference-data importer, and 08:30 IST /instruments sync."""

from __future__ import annotations

import argparse
import csv
import gzip
import io
import sys
import time
from datetime import date, datetime, time as dtime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Sequence, Tuple
from uuid import NAMESPACE_OID, uuid5
from zoneinfo import ZoneInfo

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.config import settings
from app.models import Candle, Tick
from app.sim.session_fsm import SessionFSM
from app.storage import PostgresHarnessStore, RedisStateStore
from app.time_utils import ensure_utc

IST = ZoneInfo("Asia/Kolkata")
KITE_INTERVAL_MAP: Dict[str, str] = {
    "minute": "1m",
    "5minute": "5m",
    "15minute": "15m",
    "1m": "1m",
    "5m": "5m",
    "15m": "15m",
}
KITE_LOOKBACK_DAYS: Dict[str, int] = {
    "1m": 60,
    "5m": 100,
    "15m": 200,
    "60m": 400,
    "day": 2000,
}
ACTIVE_BAR_PHASES = frozenset(
    {
        "CONTINUOUS_ACTIVE",
        "NO_NEW_MIS",
        "MIS_FORCE_SQUAREOFF",
        "CONTINUOUS_CNC_ONLY",
    }
)


def build_sample_history() -> list[Tick]:
    base = datetime(2024, 1, 2, 9, 15, tzinfo=timezone.utc)
    ticks: list[Tick] = []
    for offset in range(10):
        price = 100.0 + offset
        ticks.append(
            Tick(
                symbol="RELIANCE",
                instrument_token=123456,
                ltp=price,
                last_traded_quantity=10,
                volume=100 + offset,
                timestamp=base + timedelta(minutes=offset),
                bid=price - 0.1,
                ask=price + 0.1,
                depth={"bids": [(price - 0.1, 10)], "asks": [(price + 0.1, 10)]},
            )
        )
    return ticks


class TokenBucketRateLimiter:
    """Strict <= 3 req/s client-side rate limiter for Kite Historical REST calls."""

    def __init__(
        self,
        rate_per_sec: float = 2.5,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        if rate_per_sec <= 0.0 or rate_per_sec > 3.0:
            raise ValueError(f"rate_per_sec must be in (0, 3.0], got {rate_per_sec}")
        self.min_interval = 1.0 / rate_per_sec
        self._clock = clock
        self._sleep = sleep_fn
        self._last_ts: float | None = None

    def acquire(self) -> float:
        now = self._clock()
        slept = 0.0
        if self._last_ts is not None:
            wait = self.min_interval - (now - self._last_ts)
            if wait > 0.0:
                self._sleep(wait)
                slept = wait
                now = self._clock()
        self._last_ts = now
        return slept


def is_valid_session_bar(ts_utc: datetime, *, session_fsm: SessionFSM | None = None) -> bool:
    """Return True iff ``ts_utc`` falls inside active continuous NSE trading hours."""
    fsm = session_fsm or SessionFSM()
    state = fsm.evaluate(ensure_utc(ts_utc))
    return state.phase in ACTIVE_BAR_PHASES


def _read_csv_rows(csv_source: str | bytes | Path) -> List[Dict[str, str]]:
    if isinstance(csv_source, bytes):
        raw = gzip.decompress(csv_source) if csv_source[:2] == b"\x1f\x8b" else csv_source
        text = raw.decode("utf-8-sig")
    elif isinstance(csv_source, Path):
        raw = csv_source.read_bytes()
        raw = gzip.decompress(raw) if raw[:2] == b"\x1f\x8b" else raw
        text = raw.decode("utf-8-sig")
    else:
        # Plain file path if it exists on disk, otherwise inline CSV text
        if "\n" not in csv_source and Path(csv_source).is_file():
            raw = Path(csv_source).read_bytes()
            raw = gzip.decompress(raw) if raw[:2] == b"\x1f\x8b" else raw
            text = raw.decode("utf-8-sig")
        else:
            text = csv_source.lstrip("\ufeff")
    reader = csv.DictReader(io.StringIO(text))
    return [{str(k).strip().lower(): (str(v).strip() if v is not None else "") for k, v in row.items()} for row in reader]


def sync_instruments_master(
    *,
    source_csv: str | bytes | Path | None = None,
    kite_client: Any = None,
    exchange: str = "NSE",
    symbols: Sequence[str] | None = None,
    harness_store: PostgresHarnessStore | None = None,
    redis_store: RedisStateStore | None = None,
    fno_symbols: Sequence[str] | None = None,
) -> Dict[str, Dict[str, Any]]:
    """Sync daily 08:30 IST ``/instruments`` master keyed by ``(exchange, tradingsymbol)``."""
    exch = exchange.strip().upper()
    symbol_filter = {s.strip().upper() for s in symbols if s.strip()} if symbols else None
    fno_set = {s.strip().upper() for s in fno_symbols if s.strip()} if fno_symbols else set()

    if kite_client is not None:
        raw_rows = list(kite_client.instruments(exch))
        rows = [{str(k).strip().lower(): v for k, v in r.items()} for r in raw_rows]
    elif source_csv is not None:
        rows = _read_csv_rows(source_csv)
    else:
        raise ValueError("Either source_csv or kite_client must be supplied to sync_instruments_master")

    master: Dict[str, Dict[str, Any]] = {}
    token_lookup: Dict[str, str] = {}
    tick_lookup: Dict[str, float] = {}

    for row in rows:
        row_exch = str(row.get("exchange") or exch).strip().upper()
        if row_exch != exch:
            continue
        sym = str(row.get("tradingsymbol") or row.get("symbol") or "").strip().upper()
        if not sym or (symbol_filter is not None and sym not in symbol_filter):
            continue
        token = int(float(row.get("instrument_token") or 0))
        if token <= 0:
            continue
        tick_size = float(row.get("tick_size") or 0.05)
        lot_size = max(1, int(float(row.get("lot_size") or 1)))
        segment = str(row.get("segment") or exch).strip().upper()
        inst_type = str(row.get("instrument_type") or "EQ").strip().upper()
        expiry_raw = row.get("expiry")
        expiry_val: date | None = None
        if expiry_raw:
            if isinstance(expiry_raw, date):
                expiry_val = expiry_raw
            elif str(expiry_raw).strip():
                expiry_val = date.fromisoformat(str(expiry_raw).strip()[:10])
        strike_raw = row.get("strike")
        strike_val = float(strike_raw) if strike_raw not in (None, "", "0", "0.0") else None
        cas_eligible = sym in fno_set or str(row.get("cas_eligible") or "").lower() in {"1", "true", "yes"}

        key = f"{row_exch}:{sym}"
        record = {
            "exchange": row_exch,
            "symbol": sym,
            "instrument_token": token,
            "tick_size": tick_size,
            "lot_size": lot_size,
            "segment": segment,
            "instrument_type": inst_type,
            "expiry": expiry_val.isoformat() if expiry_val else None,
            "strike": strike_val,
            "cas_eligible": cas_eligible,
        }
        master[key] = record
        token_lookup[str(token)] = sym
        tick_lookup[sym] = tick_size

        if harness_store is not None:
            harness_store.upsert_instrument(
                instrument_token=token,
                symbol=sym,
                exchange=row_exch,
                segment=segment,
                instrument_type=inst_type,
                lot_size=lot_size,
                tick_size=tick_size,
                cas_eligible=cas_eligible,
                expiry=expiry_val,
                strike=strike_val,
            )

    if redis_store is not None and master:
        redis_store.set_state(f"instrument:master:{exch}", master, ttl_seconds=86400)
        redis_store.set_state(
            f"instrument:lookup:{exch}",
            {"tokens": token_lookup, "ticks": tick_lookup},
            ttl_seconds=86400,
        )
    return master


def apply_corporate_action_adjustments(
    raw_candles: Sequence[Candle],
    corporate_actions: Sequence[Mapping[str, Any]],
) -> List[Candle]:
    """Return ``ADJUSTED`` candle copies scaling OHLC strictly prior to each action's IST ``ex_date``."""
    by_sym: Dict[str, List[Tuple[date, float]]] = {}
    for act in corporate_actions:
        sym = str(act.get("symbol") or "").strip().upper()
        ex_raw = act.get("ex_date")
        ex_d = ex_raw if isinstance(ex_raw, date) else date.fromisoformat(str(ex_raw)[:10])
        factor = float(act.get("cum_price_factor") or 1.0)
        if sym and factor > 0.0:
            by_sym.setdefault(sym, []).append((ex_d, factor))

    adjusted: List[Candle] = []
    for c in raw_candles:
        sym = c.symbol.upper()
        bar_date_ist = ensure_utc(c.ts).astimezone(IST).date()
        factor = 1.0
        for ex_d, f in by_sym.get(sym, []):
            if bar_date_ist < ex_d:
                factor *= f
        adjusted.append(
            Candle(
                instrument_token=c.instrument_token,
                symbol=sym,
                timeframe=c.timeframe,
                ts=ensure_utc(c.ts),
                open=round(c.open * factor, 4),
                high=round(c.high * factor, 4),
                low=round(c.low * factor, 4),
                close=round(c.close * factor, 4),
                volume=c.volume,
                price_basis="ADJUSTED",
                volume_basis=c.volume_basis,
                is_closed=c.is_closed,
                source=c.source,
            )
        )
    return adjusted


def load_ohlcv_csv(
    csv_source: str | bytes | Path,
    *,
    timeframe: str = "5m",
    default_symbol: str | None = None,
    default_token: int = 0,
    source_name: str = "vendor",
    corporate_actions: Sequence[Mapping[str, Any]] | None = None,
    session_fsm: SessionFSM | None = None,
    harness_store: PostgresHarnessStore | None = None,
) -> Tuple[List[Candle], List[Candle]]:
    """Load vendor OHLCV CSV into session-hygienic ``(raw_candles, adjusted_candles)``."""
    fsm = session_fsm or SessionFSM()
    raw_candles: List[Candle] = []
    for row in _read_csv_rows(csv_source):
        sym = (row.get("symbol") or row.get("tradingsymbol") or default_symbol or "").strip().upper()
        if not sym:
            raise ValueError("OHLCV row missing symbol and no default_symbol provided")
        ts_raw = row.get("timestamp") or row.get("datetime") or row.get("date")
        if not ts_raw:
            continue
        ts_utc = ensure_utc(ts_raw)
        if not is_valid_session_bar(ts_utc, session_fsm=fsm):
            continue
        token = int(float(row.get("instrument_token") or default_token))
        raw_candles.append(
            Candle(
                instrument_token=token,
                symbol=sym,
                timeframe=timeframe,
                ts=ts_utc,
                open=float(row["open"]),
                high=float(row["high"]),
                low=float(row["low"]),
                close=float(row["close"]),
                volume=max(0, int(float(row.get("volume") or 0))),
                price_basis="RAW",
                volume_basis="DELTA",
                is_closed=True,
                source=source_name,
            )
        )

    adjusted_candles = apply_corporate_action_adjustments(raw_candles, corporate_actions or [])
    if harness_store is not None and (raw_candles or adjusted_candles):
        harness_store.save_candles_bulk(raw_candles + adjusted_candles)
    return raw_candles, adjusted_candles


def load_ohlcv_parquet(
    parquet_path: str | Path,
    *,
    timeframe: str = "5m",
    default_symbol: str | None = None,
    default_token: int = 0,
    source_name: str = "vendor",
    corporate_actions: Sequence[Mapping[str, Any]] | None = None,
    session_fsm: SessionFSM | None = None,
    harness_store: PostgresHarnessStore | None = None,
) -> Tuple[List[Candle], List[Candle]]:
    """Load vendor OHLCV Parquet file via optional ``pyarrow.parquet``."""
    try:
        import pyarrow.parquet as pq  # type: ignore
    except Exception as exc:
        raise RuntimeError("pyarrow is required to read Parquet OHLCV packs") from exc

    table = pq.read_table(str(parquet_path))
    rows = table.to_pylist()
    buf = io.StringIO()
    if not rows:
        return [], []
    writer = csv.DictWriter(buf, fieldnames=list(rows[0].keys()))
    writer.writeheader()
    writer.writerows(rows)
    return load_ohlcv_csv(
        buf.getvalue(),
        timeframe=timeframe,
        default_symbol=default_symbol,
        default_token=default_token,
        source_name=source_name,
        corporate_actions=corporate_actions,
        session_fsm=session_fsm,
        harness_store=harness_store,
    )


def load_corporate_actions_csv(
    csv_source: str | bytes | Path,
    *,
    harness_store: PostgresHarnessStore | None = None,
) -> List[Dict[str, Any]]:
    actions: List[Dict[str, Any]] = []
    for row in _read_csv_rows(csv_source):
        exch = (row.get("exchange") or "NSE").upper()
        sym = row["symbol"].upper()
        ex_d = date.fromisoformat(row["ex_date"][:10])
        act_type = row["action_type"].upper()
        factor = float(row["cum_price_factor"])
        aid = row.get("action_id") or str(uuid5(NAMESPACE_OID, f"ca:{exch}:{sym}:{ex_d.isoformat()}:{act_type}"))
        rec = {
            "action_id": aid,
            "exchange": exch,
            "symbol": sym,
            "ex_date": ex_d,
            "action_type": act_type,
            "ratio_num": float(row["ratio_num"]) if row.get("ratio_num") else None,
            "ratio_den": float(row["ratio_den"]) if row.get("ratio_den") else None,
            "cash_amount": float(row.get("cash_amount") or 0.0),
            "cum_price_factor": factor,
        }
        actions.append(rec)
        if harness_store is not None:
            harness_store.upsert_corporate_action(**rec)
    return actions


def load_universe_membership_csv(
    csv_source: str | bytes | Path,
    *,
    harness_store: PostgresHarnessStore | None = None,
) -> List[Dict[str, Any]]:
    records: List[Dict[str, Any]] = []
    for row in _read_csv_rows(csv_source):
        rec = {
            "as_of_date": date.fromisoformat(row["as_of_date"][:10]),
            "index_name": (row.get("index_name") or "NIFTY50").upper(),
            "exchange": (row.get("exchange") or "NSE").upper(),
            "symbol": row["symbol"].upper(),
            "is_active": str(row.get("is_active") or "true").lower() in {"1", "true", "yes"},
            "liquidity_rank": int(row["liquidity_rank"]) if row.get("liquidity_rank") else None,
        }
        records.append(rec)
        if harness_store is not None:
            harness_store.upsert_universe_membership(**rec)
    return records


def load_market_holidays_csv(
    csv_source: str | bytes | Path,
    *,
    harness_store: PostgresHarnessStore | None = None,
) -> List[Dict[str, Any]]:
    records: List[Dict[str, Any]] = []
    for row in _read_csv_rows(csv_source):
        raw_kind = (row.get("kind") or "HOLIDAY_WEEKEND").upper()
        # Normalize legacy 'HOLIDAY' string to 001_phase1_mvp.sql CHECK constraint enum.
        kind = "SPECIAL_SESSION" if raw_kind == "SPECIAL_SESSION" else "HOLIDAY_WEEKEND"
        rec = {
            "exchange": (row.get("exchange") or "NSE").upper(),
            "holiday_date": date.fromisoformat(row["holiday_date"][:10]),
            "kind": kind,
            "open_time": dtime.fromisoformat(row["open_time"]) if row.get("open_time") else None,
            "close_time": dtime.fromisoformat(row["close_time"]) if row.get("close_time") else None,
            "mis_squareoff_time": (
                dtime.fromisoformat(row["mis_squareoff_time"]) if row.get("mis_squareoff_time") else None
            ),
            "description": row.get("description") or None,
        }
        records.append(rec)
        if harness_store is not None:
            harness_store.upsert_market_holiday(**rec)
    return records


def fetch_kite_session_warmup(
    kite_client: Any,
    *,
    instrument_token: int,
    symbol: str,
    interval: str = "5minute",
    from_dt: datetime,
    to_dt: datetime,
    rate_limiter: TokenBucketRateLimiter | None = None,
    session_fsm: SessionFSM | None = None,
    harness_store: PostgresHarnessStore | None = None,
) -> List[Candle]:
    """Fetch bounded intraday warmup bars from Kite REST with <=3 req/s throttling."""
    tf = KITE_INTERVAL_MAP.get(interval)
    if tf is None:
        raise ValueError(f"Unsupported Kite interval: {interval!r}")
    max_days = KITE_LOOKBACK_DAYS.get(tf, 60)
    start_utc = ensure_utc(from_dt)
    end_utc = ensure_utc(to_dt)
    if (end_utc - start_utc).days > max_days:
        raise ValueError(f"Interval {tf} lookback {(end_utc - start_utc).days}d exceeds Kite cap {max_days}d")

    limiter = rate_limiter or TokenBucketRateLimiter(rate_per_sec=2.5)
    limiter.acquire()
    raw_bars = kite_client.historical_data(instrument_token, start_utc.astimezone(IST), end_utc.astimezone(IST), interval)
    fsm = session_fsm or SessionFSM()
    sym = symbol.strip().upper()
    candles: List[Candle] = []
    for b in raw_bars:
        ts_utc = ensure_utc(b["date"])
        if not is_valid_session_bar(ts_utc, session_fsm=fsm):
            continue
        candles.append(
            Candle(
                instrument_token=instrument_token,
                symbol=sym,
                timeframe=tf,
                ts=ts_utc,
                open=float(b["open"]),
                high=float(b["high"]),
                low=float(b["low"]),
                close=float(b["close"]),
                volume=max(0, int(b.get("volume") or 0)),
                price_basis="RAW",
                volume_basis="DELTA",
                is_closed=True,
                source="kite_warmup",
            )
        )
    if harness_store is not None and candles:
        harness_store.save_candles_bulk(candles)
    return candles


def fetch_kite_historical_chunked(
    kite_client: Any,
    *,
    instrument_token: int,
    symbol: str,
    interval: str = "5minute",
    from_dt: datetime,
    to_dt: datetime,
    rate_limiter: TokenBucketRateLimiter | None = None,
    session_fsm: SessionFSM | None = None,
    harness_store: PostgresHarnessStore | None = None,
) -> List[Candle]:
    """Slice multi-day Kite historical ranges into <= max_days chunks at <= 3 req/s."""
    tf = KITE_INTERVAL_MAP.get(interval)
    if tf is None:
        raise ValueError(f"Unsupported Kite interval: {interval!r}")
    max_days = max(1, KITE_LOOKBACK_DAYS.get(tf, 60))
    start_utc = ensure_utc(from_dt)
    end_utc = ensure_utc(to_dt)
    if end_utc <= start_utc:
        return []

    limiter = rate_limiter or TokenBucketRateLimiter(rate_per_sec=2.5)
    fsm = session_fsm or SessionFSM()
    deduped: Dict[datetime, Candle] = {}

    chunk_start = start_utc
    while chunk_start < end_utc:
        chunk_end = min(end_utc, chunk_start + timedelta(days=max_days))
        bars = fetch_kite_session_warmup(
            kite_client,
            instrument_token=instrument_token,
            symbol=symbol,
            interval=interval,
            from_dt=chunk_start,
            to_dt=chunk_end,
            rate_limiter=limiter,
            session_fsm=fsm,
            harness_store=None,
        )
        for c in bars:
            deduped[ensure_utc(c.ts)] = c
        if chunk_end >= end_utc:
            break
        chunk_start = chunk_end

    ordered = [deduped[k] for k in sorted(deduped.keys())]
    if harness_store is not None and ordered:
        harness_store.save_candles_bulk(ordered)
    return ordered


def _build_kite_from_redis() -> Tuple[Any, RedisStateStore]:
    from kiteconnect import KiteConnect

    redis_store = RedisStateStore(settings.redis_url)
    stored = redis_store.get_encrypted_json("kite:session:active", enc_key=settings.kite_session_enc_key)
    if not isinstance(stored, dict) or not stored.get("access_token"):
        raise RuntimeError("No active encrypted Kite session found in Redis; complete Kite OAuth login first.")
    kite = KiteConnect(api_key=settings.kite_api_key, access_token=str(stored["access_token"]))
    return kite, redis_store


def _main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Trading-Bot historical loader and 08:30 IST /instruments sync")
    sub = parser.add_subparsers(dest="cmd", required=False)

    sub.add_parser("sample", help="Print Day-1 sample history ticks")

    p_sync = sub.add_parser("sync-instruments", help="Sync daily 08:30 IST /instruments master")
    p_sync.add_argument("--csv", dest="csv_path", default=None, help="Path to local gzip/plain instruments CSV")
    p_sync.add_argument("--from-redis-session", action="store_true", help="Use active encrypted Kite session in Redis")
    p_sync.add_argument("--exchange", default="NSE")

    p_ohlcv = sub.add_parser("load-ohlcv", help="Load vendor OHLCV CSV/Parquet into PostgreSQL")
    p_ohlcv.add_argument("--file", required=True)
    p_ohlcv.add_argument("--timeframe", default="5m", choices=["1m", "5m", "15m"])
    p_ohlcv.add_argument("--symbol", default=None)
    p_ohlcv.add_argument("--token", type=int, default=0)

    p_ca = sub.add_parser("load-corporate-actions", help="Load corporate_actions CSV into PostgreSQL")
    p_ca.add_argument("--file", required=True)

    p_uni = sub.add_parser("load-universe", help="Load universe_membership CSV into PostgreSQL")
    p_uni.add_argument("--file", required=True)

    p_hol = sub.add_parser("load-holidays", help="Load market_holidays CSV into PostgreSQL")
    p_hol.add_argument("--file", required=True)

    p_warm = sub.add_parser("fetch-warmup", help="Fetch chunked Kite historical warmup bars at <= 3 req/s")
    p_warm.add_argument("--symbol", required=True)
    p_warm.add_argument("--token", type=int, required=True)
    p_warm.add_argument("--interval", default="5minute", choices=["minute", "5minute", "15minute"])
    p_warm.add_argument("--days", type=int, default=10)
    p_warm.add_argument("--from-redis-session", action="store_true", required=True)

    args = parser.parse_args(argv)
    cmd = args.cmd or "sample"
    if cmd == "sample":
        for tick in build_sample_history():
            print(tick.model_dump())
        return 0

    store = PostgresHarnessStore(settings.postgres_url, open_pool=True)
    try:
        if cmd == "sync-instruments":
            redis_store: RedisStateStore | None = RedisStateStore(settings.redis_url)
            kite_client = None
            if args.from_redis_session:
                kite_client, redis_store = _build_kite_from_redis()
            master = sync_instruments_master(
                source_csv=args.csv_path,
                kite_client=kite_client,
                exchange=args.exchange,
                symbols=settings.instruments,
                harness_store=store,
                redis_store=redis_store,
                fno_symbols=settings.instruments,
            )
            print(f"Synced {len(master)} instruments for {args.exchange}")
        elif cmd == "load-ohlcv":
            path = Path(args.file)
            loader = load_ohlcv_parquet if path.suffix.lower() == ".parquet" else load_ohlcv_csv
            raw_c, adj_c = loader(
                path,
                timeframe=args.timeframe,
                default_symbol=args.symbol,
                default_token=args.token,
                harness_store=store,
            )
            print(f"Loaded {len(raw_c)} RAW and {len(adj_c)} ADJUSTED bars")
        elif cmd == "load-corporate-actions":
            print(f"Loaded {len(load_corporate_actions_csv(args.file, harness_store=store))} corporate actions")
        elif cmd == "load-universe":
            print(f"Loaded {len(load_universe_membership_csv(args.file, harness_store=store))} universe rows")
        elif cmd == "load-holidays":
            print(f"Loaded {len(load_market_holidays_csv(args.file, harness_store=store))} market holidays")
        elif cmd == "fetch-warmup":
            kite_client, _ = _build_kite_from_redis()
            now_utc = datetime.now(timezone.utc)
            bars = fetch_kite_historical_chunked(
                kite_client,
                instrument_token=args.token,
                symbol=args.symbol,
                interval=args.interval,
                from_dt=now_utc - timedelta(days=max(1, args.days)),
                to_dt=now_utc,
                harness_store=store,
            )
            print(f"Fetched {len(bars)} warmup bars for {args.symbol.upper()} ({args.interval})")
    finally:
        store.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
