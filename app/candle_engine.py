from __future__ import annotations

from collections import deque
from datetime import datetime, timezone
from threading import RLock
from typing import Deque, Dict, List, Literal, Optional, Tuple

from app.models import Candle, Tick
from app.time_utils import ensure_utc, to_ist

TIMEFRAME_MINUTES: Dict[str, int] = {"1m": 1, "5m": 5, "15m": 15}


class CandleAggregator:
    def __init__(
        self,
        timeframes=("1m", "5m", "15m"),
        *,
        volume_mode: Literal["delta", "cumulative"] = "delta",
        max_candles: int = 2000,
    ):
        for tf in timeframes:
            if tf not in TIMEFRAME_MINUTES:
                raise ValueError(f"Unsupported timeframe: {tf}")
        self.timeframes = tuple(timeframes)
        self.volume_mode = volume_mode
        self.max_candles = max(1, max_candles)
        self._lock = RLock()
        self._forming: Dict[Tuple[str, str], Candle] = {}
        self._closed: Dict[Tuple[str, str], Deque[Candle]] = {}
        self._last_cum_volume: Dict[Tuple[str, str], int] = {}

    def _validate_timeframe(self, timeframe: str) -> int:
        if timeframe not in TIMEFRAME_MINUTES:
            raise ValueError(f"Unsupported timeframe: {timeframe}")
        return TIMEFRAME_MINUTES[timeframe]

    def _bucket_start(self, ts: datetime | str, timeframe: str) -> datetime:
        minutes = self._validate_timeframe(timeframe)
        ts_ist = to_ist(ts)
        bucket_minute = ts_ist.minute - (ts_ist.minute % minutes)
        bucket_ist = ts_ist.replace(minute=bucket_minute, second=0, microsecond=0)
        return bucket_ist.astimezone(timezone.utc)

    def _tick_volume_increment(self, series_key: Tuple[str, str], tick: Tick) -> int:
        if self.volume_mode == "cumulative":
            prev = self._last_cum_volume.get(series_key)
            self._last_cum_volume[series_key] = max(0, tick.volume)
            if prev is None:
                return 0
            return max(0, tick.volume - prev)
        if tick.volume_delta is not None:
            return max(0, tick.volume_delta)
        return max(0, tick.volume)

    def build_candle(
        self,
        symbol: str,
        timeframe: str,
        ts: datetime,
        open_price: float,
        high: float,
        low: float,
        close: float,
        volume: int,
        source: str = "broker",
        *,
        instrument_token: int = 0,
        price_basis: Literal["RAW", "ADJUSTED"] = "ADJUSTED",
        is_closed: bool = True,
    ) -> Optional[Candle]:
        sym = symbol.strip().upper()
        bucket = self._bucket_start(ts, timeframe)
        series_key = (sym, timeframe)

        with self._lock:
            closed_deque = self._closed.setdefault(series_key, deque(maxlen=self.max_candles))
            if any(c.ts == bucket and c.price_basis == price_basis for c in closed_deque):
                return None
            forming = self._forming.get(series_key)
            if forming is not None and forming.ts == bucket and forming.price_basis == price_basis:
                return None

            candle = Candle(
                symbol=sym,
                instrument_token=instrument_token,
                timeframe=timeframe,
                ts=bucket,
                open=open_price,
                high=high,
                low=low,
                close=close,
                volume=volume,
                price_basis=price_basis,
                volume_basis="DELTA",
                is_closed=is_closed,
                source=source,
                created_at=datetime.now(timezone.utc),
            )
            if is_closed:
                closed_deque.append(candle)
            else:
                self._forming[series_key] = candle
            return candle.model_copy(deep=True)

    def apply_tick_with_closed(self, tick: Tick) -> Tuple[List[Candle], List[Candle]]:
        sym = tick.symbol.strip().upper()
        now_utc = datetime.now(timezone.utc)
        forming_out: List[Candle] = []
        closed_out: List[Candle] = []

        with self._lock:
            for timeframe in self.timeframes:
                bucket = self._bucket_start(tick.timestamp, timeframe)
                series_key = (sym, timeframe)
                inc_vol = self._tick_volume_increment(series_key, tick)
                current = self._forming.get(series_key)

                if current is None:
                    current = Candle(
                        symbol=sym,
                        instrument_token=tick.instrument_token,
                        timeframe=timeframe,
                        ts=bucket,
                        open=tick.ltp,
                        high=tick.ltp,
                        low=tick.ltp,
                        close=tick.ltp,
                        volume=inc_vol,
                        volume_basis="DELTA",
                        is_closed=False,
                        source="broker",
                        created_at=now_utc,
                    )
                    self._forming[series_key] = current
                    forming_out.append(current.model_copy(deep=True))
                elif current.ts < bucket:
                    # Previous bucket is now sealed (emit BAR_CLOSE)
                    current.is_closed = True
                    closed_deque = self._closed.setdefault(series_key, deque(maxlen=self.max_candles))
                    closed_deque.append(current)
                    closed_out.append(current.model_copy(deep=True))

                    new_bar = Candle(
                        symbol=sym,
                        instrument_token=tick.instrument_token,
                        timeframe=timeframe,
                        ts=bucket,
                        open=tick.ltp,
                        high=tick.ltp,
                        low=tick.ltp,
                        close=tick.ltp,
                        volume=inc_vol,
                        volume_basis="DELTA",
                        is_closed=False,
                        source="broker",
                        created_at=now_utc,
                    )
                    self._forming[series_key] = new_bar
                    forming_out.append(new_bar.model_copy(deep=True))
                elif current.ts == bucket:
                    current.high = max(current.high, tick.ltp)
                    current.low = min(current.low, tick.ltp)
                    current.close = tick.ltp
                    current.volume += inc_vol
                    current.created_at = now_utc
                    forming_out.append(current.model_copy(deep=True))
                else:
                    # Out-of-order late tick belonging to an older sealed bucket -> update if present in closed deque
                    closed_deque = self._closed.setdefault(series_key, deque(maxlen=self.max_candles))
                    for c in closed_deque:
                        if c.ts == bucket:
                            c.high = max(c.high, tick.ltp)
                            c.low = min(c.low, tick.ltp)
                            c.volume += inc_vol
                            break
                    forming_out.append(current.model_copy(deep=True))

        return forming_out, closed_out

    def apply_tick(self, tick: Tick) -> List[Candle]:
        forming, closed = self.apply_tick_with_closed(tick)
        return closed + forming

    def get_candles(
        self,
        symbol: str,
        timeframe: str,
        start: datetime,
        end: datetime,
        *,
        include_forming: bool = True,
    ) -> List[Candle]:
        self._validate_timeframe(timeframe)
        sym = symbol.strip().upper()
        start_utc = ensure_utc(start)
        end_utc = ensure_utc(end)
        series_key = (sym, timeframe)

        with self._lock:
            items: List[Candle] = [
                c.model_copy(deep=True)
                for c in self._closed.get(series_key, ())
                if start_utc <= c.ts <= end_utc
            ]
            if include_forming:
                forming = self._forming.get(series_key)
                if forming is not None and start_utc <= forming.ts <= end_utc:
                    items.append(forming.model_copy(deep=True))
            return sorted(items, key=lambda c: c.ts)

    def get_candle(self, symbol: str, timeframe: str, ts: datetime, *, include_forming: bool = True) -> Optional[Candle]:
        self._validate_timeframe(timeframe)
        sym = symbol.strip().upper()
        bucket = self._bucket_start(ts, timeframe)
        series_key = (sym, timeframe)

        with self._lock:
            for c in self._closed.get(series_key, ()):
                if c.ts == bucket:
                    return c.model_copy(deep=True)
            if include_forming:
                forming = self._forming.get(series_key)
                if forming is not None and forming.ts == bucket:
                    return forming.model_copy(deep=True)
            return None
