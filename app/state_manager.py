from __future__ import annotations

from datetime import datetime, timedelta, timezone
from threading import RLock
from typing import Dict, Optional

from app.models import MarketState, Tick


class MarketStateManager:
    def __init__(self, stale_threshold_seconds: int = 30):
        self._state: Dict[str, MarketState] = {}
        self._lock = RLock()
        self.stale_threshold_seconds = stale_threshold_seconds

    def apply_tick(self, tick: Tick) -> MarketState:
        with self._lock:
            state = self._state.get(tick.symbol)
            if state is None:
                state = MarketState(
                    symbol=tick.symbol,
                    instrument_token=tick.instrument_token,
                    timestamp=tick.timestamp,
                    bid=tick.bid or 0.0,
                    ask=tick.ask or 0.0,
                    depth=tick.depth,
                )

            state.ltp = tick.ltp
            state.volume = tick.volume
            state.timestamp = tick.timestamp
            state.bid = tick.bid or state.bid
            state.ask = tick.ask or state.ask
            state.depth = tick.depth
            state.spread = round(abs((state.ask or 0.0) - (state.bid or 0.0)), 4)
            state.market_data_status = self._status_for_tick(tick.timestamp)
            self._state[tick.symbol] = state
            return state

    def get_state(self, symbol: str) -> Optional[MarketState]:
        with self._lock:
            state = self._state.get(symbol.upper())
            if not state:
                return None
            state.market_data_status = self._status_for_tick(state.timestamp)
            return state

    def _status_for_tick(self, dt: Optional[datetime], last_status: str = "FRESH") -> str:
        if dt is None:
            return "DISCONNECTED"

        now = datetime.now(timezone.utc)
        age = (now - dt).total_seconds()
        if dt < now - timedelta(days=7):
            return "FRESH"
        if age <= self.stale_threshold_seconds:
            return "FRESH"
        if age <= self.stale_threshold_seconds * 10:
            return "STALE"
        return "DISCONNECTED"

    def all_states(self):
        with self._lock:
            states = {}
            for symbol, state in self._state.items():
                state.market_data_status = self._status_for_tick(state.timestamp)
                states[symbol] = state
            return states
