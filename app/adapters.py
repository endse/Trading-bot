from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Iterable, List

try:
    from kiteconnect import KiteConnect, KiteTicker
except Exception:  # pragma: no cover - package may be absent in some local envs
    KiteConnect = None  # type: ignore[assignment]
    KiteTicker = None  # type: ignore[assignment]

from app.models import Tick


class MarketDataAdapter:
    def __init__(self, symbol_names: Iterable[str] | None = None):
        self.symbol_names = list(symbol_names or [])

    def subscribe(self, symbols: Iterable[str]):
        self.symbol_names = list(symbols)

    def stream_ticks(self):
        return []


class KiteMarketDataAdapter(MarketDataAdapter):
    def __init__(
        self,
        api_key: str,
        access_token: str,
        instrument_lookup: dict[int, str] | None = None,
        root: str | None = None,
        reconnect: bool = True,
        reconnect_max_tries: int = 50,
        reconnect_max_delay: int = 60,
        connect_timeout: int = 30,
    ):
        super().__init__()
        self.api_key = api_key
        self.access_token = access_token
        self.instrument_lookup = instrument_lookup or {}
        self.root = root
        self.reconnect = reconnect
        self.reconnect_max_tries = reconnect_max_tries
        self.reconnect_max_delay = reconnect_max_delay
        self.connect_timeout = connect_timeout
        self._tick_handler = None

        if KiteConnect is not None:
            self.kite = KiteConnect(api_key=api_key, access_token=access_token, root=root)
        else:
            self.kite = None

        if KiteTicker is not None:
            self.ws = KiteTicker(
                api_key,
                access_token,
                root=root,
                reconnect=reconnect,
                reconnect_max_tries=reconnect_max_tries,
                reconnect_max_delay=reconnect_max_delay,
                connect_timeout=connect_timeout,
            )
            self.ws.on_ticks = self._on_ticks
            self.ws.on_connect = self._on_connect
            self.ws.on_close = self._on_close
            self.ws.on_error = self._on_error
        else:
            self.ws = None

    def set_tick_handler(self, handler):
        self._tick_handler = handler

    def _on_connect(self, ws, response):
        if not self.symbol_names:
            return
        ws.subscribe(list(self.symbol_names))
        ws.set_mode(ws.MODE_FULL, list(self.symbol_names))

    def _on_ticks(self, ws, ticks):
        if self._tick_handler is None:
            return
        for tick in ticks:
            self._tick_handler(self.normalize_tick(tick))

    def _on_close(self, ws, code, reason):
        return None

    def _on_error(self, ws, code, reason):
        return None

    def subscribe(self, symbols: Iterable[str]):
        self.symbol_names = list(symbols)
        if self.ws is not None:
            self.ws.subscribe([self._token_for_symbol(symbol) for symbol in self.symbol_names if self._token_for_symbol(symbol) is not None])

    def _token_for_symbol(self, symbol: str):
        for token, mapped_symbol in self.instrument_lookup.items():
            if mapped_symbol == symbol.upper():
                return token
        return None

    def normalize_tick(self, payload: dict[str, Any]) -> Tick:
        instrument_token = payload.get("instrument_token")
        symbol = self.instrument_lookup.get(instrument_token, payload.get("symbol", "UNKNOWN"))
        if not isinstance(symbol, str):
            symbol = symbol.upper() if symbol else "UNKNOWN"

        timestamp = payload.get("exchange_timestamp") or payload.get("last_trade_time") or datetime.now(timezone.utc)
        depth = payload.get("depth") or {"buy": [], "sell": []}
        buy_depth = depth.get("buy") or []
        sell_depth = depth.get("sell") or []

        bid = buy_depth[0].get("price") if buy_depth and isinstance(buy_depth[0], dict) else 0.0
        ask = sell_depth[0].get("price") if sell_depth and isinstance(sell_depth[0], dict) else 0.0

        return Tick(
            symbol=symbol.upper(),
            instrument_token=int(instrument_token or 0),
            ltp=float(payload.get("last_price", payload.get("ltp", 0.0))),
            last_traded_quantity=int(payload.get("last_traded_quantity", 0) or 0),
            volume=int(payload.get("total_volume_traded", payload.get("volume_traded", 0)) or 0),
            timestamp=timestamp if isinstance(timestamp, datetime) else datetime.fromisoformat(str(timestamp).replace("Z", "+00:00")),
            bid=float(bid or 0.0),
            ask=float(ask or 0.0),
            depth={
                "bids": [(float(level.get("price", 0.0)), int(level.get("quantity", 0) or 0)) for level in buy_depth if isinstance(level, dict)],
                "asks": [(float(level.get("price", 0.0)), int(level.get("quantity", 0) or 0)) for level in sell_depth if isinstance(level, dict)],
            },
        )

    def connect(self, threaded: bool = False):
        if self.ws is not None:
            self.ws.connect(threaded=threaded)

    def close(self):
        if self.ws is not None:
            self.ws.close()

    def stream_ticks(self):
        return []


class MockZerodhaAdapter(MarketDataAdapter):
    def __init__(self, symbol_names: Iterable[str] | None = None, base_price: float = 100.0):
        super().__init__(symbol_names)
        self.base_price = base_price
        self._counter = 0

    def stream_ticks(self):
        ticks: List[Tick] = []
        for symbol in self.symbol_names:
            now = datetime.now(timezone.utc)
            self._counter += 1
            price = self.base_price + (self._counter % 10) * 0.5
            ticks.append(
                Tick(
                    symbol=symbol,
                    instrument_token=100000 + abs(hash(symbol)) % 100000,
                    ltp=round(price, 2),
                    last_traded_quantity=10 + self._counter,
                    volume=1000 + self._counter * 10,
                    timestamp=now,
                    bid=round(price - 0.05, 2),
                    ask=round(price + 0.05, 2),
                    depth={
                        "bids": [(round(price - 0.05, 2), 10)],
                        "asks": [(round(price + 0.05, 2), 10)],
                    },
                )
            )
        return ticks
