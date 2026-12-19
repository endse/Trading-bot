#!/usr/bin/env python3
"""Simulated multi-symbol NSE live tick & intraday candle feed for the Operator Cockpit.

Seeds historical OHLCV bars (1m / 5m / 15m, ADJUSTED & RAW) directly into PostgreSQL via
PostgresHarnessStore.save_candles_bulk, then streams quantized NSE ticks into
POST /api/v1/ticks at a controlled rate below API_RATE_LIMIT_PER_SEC.
"""

from __future__ import annotations

import argparse
import random
import signal
import sys
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Dict, List

import httpx

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.config import Settings
from app.models import Candle
from app.sim.tick_size import quantize_price, tick_size_for_price
from app.storage import PostgresHarnessStore

SYMBOL_SPECS: Dict[str, tuple[int, float]] = {
    "RELIANCE": (738561, 1302.50),
    "HDFCBANK": (341249, 1742.80),
    "ICICIBANK": (1270529, 1296.40),
    "INFY": (408065, 1924.20),
    "TCS": (2953217, 4128.60),
    "SBIN": (779521, 846.35),
    "ITC": (424961, 476.15),
    "LT": (2939649, 3654.40),
    "AXISBANK": (1510401, 1188.90),
    "BHARTIARTL": (2714625, 1644.70),
}

_STOP = False


def _handle_signal(signum, frame) -> None:
    del signum, frame
    global _STOP
    _STOP = True


def _floor_minute(dt: datetime) -> datetime:
    return dt.replace(second=0, microsecond=0)


def _rollup_bars(bars_1m: List[Candle], minutes: int, timeframe: str) -> List[Candle]:
    buckets: Dict[datetime, List[Candle]] = {}
    for b in bars_1m:
        bucket_min = (b.ts.minute // minutes) * minutes
        key = b.ts.replace(minute=bucket_min, second=0, microsecond=0)
        buckets.setdefault(key, []).append(b)

    rolled: List[Candle] = []
    for ts in sorted(buckets.keys()):
        group = buckets[ts]
        rolled.append(
            Candle(
                symbol=group[0].symbol,
                instrument_token=group[0].instrument_token,
                timeframe=timeframe,
                ts=ts,
                open=group[0].open,
                high=max(c.high for c in group),
                low=min(c.low for c in group),
                close=group[-1].close,
                volume=sum(c.volume for c in group),
                price_basis=group[0].price_basis,
                volume_basis="DELTA",
                is_closed=True,
                source="simulated_seed",
            )
        )
    return rolled


def seed_history(settings: Settings, seed_minutes: int, seed: int) -> tuple[Dict[str, Decimal], Dict[str, int]]:
    rng = random.Random(seed)
    end_min = _floor_minute(datetime.now(timezone.utc)) - timedelta(minutes=1)
    start_min = end_min - timedelta(minutes=max(1, seed_minutes) - 1)

    all_candles: List[Candle] = []
    last_prices: Dict[str, Decimal] = {}
    cum_volumes: Dict[str, int] = {}

    for sym, (token, start_px) in SYMBOL_SPECS.items():
        tick = tick_size_for_price(start_px)
        price = quantize_price(start_px, tick_size=tick, side="NEAREST")
        cum_vol = rng.randint(120_000, 450_000)

        bars_adj_1m: List[Candle] = []
        bars_raw_1m: List[Candle] = []

        for idx in range(max(1, seed_minutes)):
            bar_ts = start_min + timedelta(minutes=idx)
            drift = Decimal(str(round(rng.gauss(0.0, float(price) * 0.0012), 4)))
            open_px = price
            close_px = quantize_price(max(tick * 50, open_px + drift), tick_size=tick, side="NEAREST")
            wick_up = Decimal(str(round(abs(rng.gauss(0.0, float(price) * 0.0007)), 4)))
            wick_dn = Decimal(str(round(abs(rng.gauss(0.0, float(price) * 0.0007)), 4)))
            high_px = quantize_price(max(open_px, close_px) + wick_up, tick_size=tick, side="SELL")
            low_px = quantize_price(max(tick * 10, min(open_px, close_px) - wick_dn), tick_size=tick, side="BUY")
            vol = rng.randint(800, 14_000)
            cum_vol += vol
            price = close_px

            common = dict(
                symbol=sym,
                instrument_token=token,
                timeframe="1m",
                ts=bar_ts,
                open=float(open_px),
                high=float(high_px),
                low=float(low_px),
                close=float(close_px),
                volume=vol,
                volume_basis="DELTA",
                is_closed=True,
                source="simulated_seed",
            )
            bars_adj_1m.append(Candle(**common, price_basis="ADJUSTED"))
            bars_raw_1m.append(Candle(**common, price_basis="RAW"))

        all_candles.extend(bars_adj_1m)
        all_candles.extend(bars_raw_1m)
        all_candles.extend(_rollup_bars(bars_adj_1m, 5, "5m"))
        all_candles.extend(_rollup_bars(bars_raw_1m, 5, "5m"))
        all_candles.extend(_rollup_bars(bars_adj_1m, 15, "15m"))
        all_candles.extend(_rollup_bars(bars_raw_1m, 15, "15m"))

        last_prices[sym] = price
        cum_volumes[sym] = cum_vol

    store = PostgresHarnessStore(settings.postgres_url, open_pool=True)
    try:
        written = store.save_candles_bulk(all_candles)
        print(f"SEED_OK candles={written} symbols={len(SYMBOL_SPECS)} minutes={seed_minutes}", flush=True)
    finally:
        store.close()

    return last_prices, cum_volumes


def stream_ticks(
    base_url: str,
    interval_sec: float,
    last_prices: Dict[str, Decimal],
    cum_volumes: Dict[str, int],
    *,
    bearer_token: str = "",
    max_ticks: int = 0,
    seed: int = 42,
) -> None:
    rng = random.Random(seed + 1)
    symbols = list(SYMBOL_SPECS.keys())
    headers = {"Authorization": f"Bearer {bearer_token}"} if bearer_token else {}
    sent = 0
    idx = 0

    with httpx.Client(base_url=base_url, timeout=5.0, headers=headers) as client:
        while not _STOP and (max_ticks <= 0 or sent < max_ticks):
            sym = symbols[idx % len(symbols)]
            idx += 1
            token, _ = SYMBOL_SPECS[sym]
            tick = tick_size_for_price(last_prices[sym])
            step_count = rng.choice([-3, -2, -1, -1, 0, 1, 1, 2, 3])
            ltp = quantize_price(max(tick * 50, last_prices[sym] + tick * step_count), tick_size=tick, side="NEAREST")
            bid = quantize_price(max(tick, ltp - tick), tick_size=tick, side="BUY")
            ask = quantize_price(ltp + tick, tick_size=tick, side="SELL")
            delta_vol = rng.randint(25, 480)
            cum_volumes[sym] += delta_vol
            last_prices[sym] = ltp

            payload = {
                "symbol": sym,
                "instrument_token": token,
                "ltp": float(ltp),
                "last_traded_quantity": delta_vol,
                "volume": cum_volumes[sym],
                "volume_delta": delta_vol,
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "bid": float(bid),
                "ask": float(ask),
            }
            try:
                resp = client.post("/api/v1/ticks", json=payload)
                sent += 1
                if sent <= 10 or sent % 40 == 0:
                    print(f"TICK #{sent} {sym} ltp={ltp} status={resp.status_code}", flush=True)
            except Exception as exc:
                print(f"TICK_ERR {sym}: {exc}", flush=True)

            if max_ticks > 0 and sent >= max_ticks:
                break
            time.sleep(interval_sec)


def main() -> int:
    parser = argparse.ArgumentParser(description="Seed OHLCV history and stream simulated NSE ticks.")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000", help="FastAPI base URL")
    parser.add_argument("--seed-minutes", type=int, default=90, help="Historical 1m bars to seed into Postgres")
    parser.add_argument("--interval", type=float, default=0.25, help="Seconds between HTTP tick POSTs")
    parser.add_argument("--max-ticks", type=int, default=0, help="Stop after N ticks (0 = stream forever)")
    parser.add_argument("--once", action="store_true", help="Send 1 tick per symbol and exit")
    parser.add_argument("--no-seed", action="store_true", help="Skip seeding Postgres historical bars")
    parser.add_argument("--seed", type=int, default=20261219, help="Deterministic RNG seed")
    args = parser.parse_args()

    signal.signal(signal.SIGINT, _handle_signal)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _handle_signal)

    settings = Settings.from_env()
    if args.no_seed:
        last_prices = {s: Decimal(str(px)) for s, (_, px) in SYMBOL_SPECS.items()}
        cum_volumes = {s: 200_000 for s in SYMBOL_SPECS}
    else:
        last_prices, cum_volumes = seed_history(settings, args.seed_minutes, args.seed)

    max_ticks = len(SYMBOL_SPECS) if args.once else args.max_ticks
    stream_ticks(
        args.base_url,
        args.interval,
        last_prices,
        cum_volumes,
        bearer_token=settings.harness_admin_token,
        max_ticks=max_ticks,
        seed=args.seed,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
