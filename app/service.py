from __future__ import annotations

from datetime import datetime, timezone
from typing import Iterable, List

from app.adapters import MarketDataAdapter
from app.candle_engine import CandleAggregator
from app.config import settings
from app.models import Tick
from app.state_manager import MarketStateManager


class MarketDataService:
    def __init__(self, adapter: MarketDataAdapter | None = None):
        self.adapter = adapter or MarketDataAdapter()
        self.state_manager = MarketStateManager(stale_threshold_seconds=settings.stale_threshold_seconds)
        self.candle_aggregator = CandleAggregator(timeframes=("1m", "5m", "15m"))

    def subscribe(self, symbols: Iterable[str]):
        self.adapter.subscribe(symbols)

    def ingest_tick(self, tick: Tick):
        self.state_manager.apply_tick(tick)
        self.candle_aggregator.apply_tick(tick)
        return self.state_manager.get_state(tick.symbol)

    def snapshot(self):
        return {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "symbols": list(self.state_manager.all_states().keys()),
            "fresh": sum(1 for s in self.state_manager.all_states().values() if s.market_data_status == "FRESH"),
        }

    def sync_from_adapter(self):
        for tick in self.adapter.stream_ticks():
            self.ingest_tick(tick)
        return self.snapshot()
