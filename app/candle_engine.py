from __future__ import annotations

from datetime import datetime, timezone
from threading import RLock
from typing import Dict, List, Optional, Tuple

from app.models import Candle, Tick


class CandleAggregator:
    def __init__(self, timeframes=("1m", "5m", "15m")):
        self.timeframes = tuple(timeframes)
        self._lock = RLock()
        self._candles: Dict[str, Dict[Tuple[str, str, datetime], Candle]] = {tf: {} for tf in self.timeframes}

    def _bucket_start(self, ts: datetime, timeframe: str) -> datetime:
        minutes = {"1m": 1, "5m": 5, "15m": 15}[timeframe]
        bucket_minute = ts.minute - (ts.minute % minutes)
        return ts.replace(minute=bucket_minute, second=0, microsecond=0)

    def _key(self, symbol: str, timeframe: str, ts: datetime) -> Tuple[str, str, datetime]:
        return (symbol, timeframe, self._bucket_start(ts, timeframe))

    def build_candle(self, symbol: str, timeframe: str, ts: datetime, open_price: float, high: float, low: float, close: float, volume: int, source: str = "broker") -> Optional[Candle]:
        key = self._key(symbol, timeframe, ts)
        with self._lock:
            if key in self._candles.get(timeframe, {}):
                return None
            candle = Candle(
                symbol=symbol,
                instrument_token=0,
                timeframe=timeframe,
                ts=key[2],
                open=open_price,
                high=high,
                low=low,
                close=close,
                volume=volume,
                source=source,
                created_at=datetime.now(timezone.utc),
            )
            self._candles[timeframe][key] = candle
            return candle

    def apply_tick(self, tick: Tick) -> List[Candle]:
        created: List[Candle] = []
        for timeframe in self.timeframes:
            bucket = self._bucket_start(tick.timestamp, timeframe)
            key = (tick.symbol, timeframe, bucket)
            with self._lock:
                candle = self._candles[timeframe].get(key)
                if candle is None:
                    candle = Candle(
                        symbol=tick.symbol,
                        instrument_token=tick.instrument_token,
                        timeframe=timeframe,
                        ts=bucket,
                        open=tick.ltp,
                        high=tick.ltp,
                        low=tick.ltp,
                        close=tick.ltp,
                        volume=tick.volume,
                        source="broker",
                        created_at=datetime.now(timezone.utc),
                    )
                    self._candles[timeframe][key] = candle
                    created.append(candle)
                else:
                    candle.high = max(candle.high, tick.ltp)
                    candle.low = min(candle.low, tick.ltp)
                    candle.close = tick.ltp
                    candle.volume += tick.volume
                    candle.created_at = datetime.now(timezone.utc)
                    created.append(candle)
        return created

    def get_candles(self, symbol: str, timeframe: str, start: datetime, end: datetime):
        with self._lock:
            candles = [
                candle
                for candle in self._candles.get(timeframe, {}).values()
                if candle.symbol == symbol and start <= candle.ts <= end
            ]
            return sorted(candles, key=lambda c: c.ts)

    def get_candle(self, symbol: str, timeframe: str, ts: datetime):
        key = self._key(symbol, timeframe, ts)
        with self._lock:
            return self._candles.get(timeframe, {}).get(key)
