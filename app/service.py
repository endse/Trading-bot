from __future__ import annotations

from collections import deque
from datetime import datetime, timezone
from threading import RLock
from typing import Deque, Dict, Iterable, List, Literal, Optional, Tuple

from app.adapters import MarketDataAdapter
from app.candle_engine import CandleAggregator
from app.config import settings
from app.models import Candle, MarketState, Tick


class MarketDataService:
    def __init__(
        self,
        adapter: MarketDataAdapter | None = None,
        *,
        state_manager: object | None = None,
        candle_aggregator: CandleAggregator | None = None,
        max_ephemeral_ticks: int = 5000,
    ):
        from app.state_manager import MarketStateManager

        self.adapter = adapter or MarketDataAdapter()
        self.state_manager: MarketStateManager = state_manager or MarketStateManager(
            stale_threshold_seconds=settings.stale_threshold_seconds
        )
        self.candle_aggregator: CandleAggregator = candle_aggregator or CandleAggregator(
            timeframes=("1m", "5m", "15m"),
            max_candles=settings.max_candles_per_series,
        )
        self._buffer_lock = RLock()
        self._ephemeral_ticks: Deque[Tick] = deque(maxlen=max(1, max_ephemeral_ticks))

    def subscribe(self, symbols: Iterable[str]) -> None:
        self.adapter.subscribe(symbols)

    def ingest_tick(self, tick: Tick) -> Optional[MarketState]:
        with self._buffer_lock:
            self._ephemeral_ticks.append(tick.model_copy(deep=True))
        state = self.state_manager.apply_tick(tick)
        self.candle_aggregator.apply_tick_with_closed(tick)
        return state

    def ingest_tick_with_bars(self, tick: Tick) -> Tuple[MarketState, List[Candle], List[Candle]]:
        with self._buffer_lock:
            self._ephemeral_ticks.append(tick.model_copy(deep=True))
        state = self.state_manager.apply_tick(tick)
        forming, closed = self.candle_aggregator.apply_tick_with_closed(tick)
        return state, forming, closed

    def get_state(self, symbol: str) -> Optional[MarketState]:
        return self.state_manager.get_state(symbol.strip().upper())

    def all_states(self) -> Dict[str, MarketState]:
        return self.state_manager.all_states()

    def get_candles(
        self,
        symbol: str,
        timeframe: str,
        start: datetime,
        end: datetime,
        *,
        include_forming: bool = True,
        price_basis: Literal["RAW", "ADJUSTED"] = "ADJUSTED",
    ) -> List[Candle]:
        candles = self.candle_aggregator.get_candles(
            symbol.strip().upper(),
            timeframe,
            start,
            end,
            include_forming=include_forming,
        )
        return [c for c in candles if c.price_basis == price_basis]

    def ephemeral_tick_count(self) -> int:
        with self._buffer_lock:
            return len(self._ephemeral_ticks)

    def purge_ephemeral_buffer(self) -> int:
        """Purge session-scoped live raw ticks at EOD (ADR-003 Kite ToS compliance)."""
        with self._buffer_lock:
            count = len(self._ephemeral_ticks)
            self._ephemeral_ticks.clear()
            return count

    def snapshot(self) -> Dict[str, object]:
        states = self.state_manager.all_states()
        return {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "symbols": list(states.keys()),
            "fresh": sum(1 for s in states.values() if s.market_data_status == "FRESH"),
            "stale": sum(1 for s in states.values() if s.market_data_status == "STALE"),
            "disconnected": sum(1 for s in states.values() if s.market_data_status == "DISCONNECTED"),
        }

    def sync_from_adapter(self) -> Dict[str, object]:
        for tick in self.adapter.stream_ticks():
            self.ingest_tick(tick)
        return self.snapshot()
