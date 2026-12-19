from __future__ import annotations

from datetime import datetime, timezone
from threading import RLock
from typing import Callable, Dict, Optional

from app.models import MarketState, Tick
from app.time_utils import ensure_utc


class MarketStateManager:
    def __init__(
        self,
        stale_threshold_seconds: int = 30,
        clock: Callable[[], datetime] | None = None,
    ):
        self._state: Dict[str, MarketState] = {}
        self._lock = RLock()
        self.stale_threshold_seconds = stale_threshold_seconds
        self._clock = clock or (lambda: datetime.now(timezone.utc))

    def apply_tick(self, tick: Tick) -> MarketState:
        symbol = tick.symbol.strip().upper()
        tick_ts = ensure_utc(tick.timestamp)

        with self._lock:
            state = self._state.get(symbol)
            if state is None:
                state = MarketState(
                    symbol=symbol,
                    instrument_token=tick.instrument_token,
                    timestamp=tick_ts,
                    bid=tick.bid if tick.bid is not None else 0.0,
                    ask=tick.ask if tick.ask is not None else 0.0,
                    depth=tick.depth,
                )

            state.instrument_token = tick.instrument_token
            state.ltp = tick.ltp
            state.volume = tick.volume
            state.volume_delta = tick.volume_delta if tick.volume_delta is not None else tick.volume
            state.timestamp = tick_ts

            if tick.bid is not None:
                state.bid = tick.bid
            if tick.ask is not None:
                state.ask = tick.ask
            if tick.lower_circuit is not None:
                state.lower_circuit = tick.lower_circuit
            if tick.upper_circuit is not None:
                state.upper_circuit = tick.upper_circuit

            state.depth = {
                "bids": list(tick.depth.get("bids", [])),
                "asks": list(tick.depth.get("asks", [])),
            }

            if state.bid <= 0.0 or state.ask <= 0.0:
                state.spread = 0.0
                state.is_circuit_locked = True
            else:
                state.spread = round(abs(state.ask - state.bid), 4)
                state.is_circuit_locked = False

            state.market_data_status = self._status_for_tick(tick_ts)
            self._state[symbol] = state
            return state.model_copy(deep=True)

    def get_state(self, symbol: str) -> Optional[MarketState]:
        key = symbol.strip().upper()
        with self._lock:
            state = self._state.get(key)
            if state is None:
                return None
            state.market_data_status = self._status_for_tick(state.timestamp)
            return state.model_copy(deep=True)

    def _status_for_tick(self, dt: Optional[datetime]) -> str:
        if dt is None:
            return "DISCONNECTED"

        now = ensure_utc(self._clock())
        tick_dt = ensure_utc(dt)
        age = (now - tick_dt).total_seconds()
        if age <= self.stale_threshold_seconds:
            return "FRESH"
        if age <= self.stale_threshold_seconds * 10:
            return "STALE"
        return "DISCONNECTED"

    def all_states(self) -> Dict[str, MarketState]:
        with self._lock:
            states: Dict[str, MarketState] = {}
            for symbol, state in self._state.items():
                state.market_data_status = self._status_for_tick(state.timestamp)
                states[symbol] = state.model_copy(deep=True)
            return states
