from __future__ import annotations

import logging
import zlib
from datetime import date, datetime, timezone
from queue import Empty, Full, Queue
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

try:
    from kiteconnect import KiteConnect, KiteTicker
except Exception:  # pragma: no cover - package may be absent in some local envs
    KiteConnect = None  # type: ignore[assignment]
    KiteTicker = None  # type: ignore[assignment]

from app.models import Tick
from app.time_utils import ensure_utc, to_ist

logger = logging.getLogger(__name__)

SANDBOX_REST_ROOT = "https://sandbox.kite.trade"
SANDBOX_WS_ROOT = "wss://ws-sandbox.kite.trade"


def _safe_float(value: Any, default: float = 0.0) -> float:
    if value is None:
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _safe_int(value: Any, default: int = 0) -> int:
    if value is None:
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _optional_float(value: Any) -> Optional[float]:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


class MarketDataAdapter:
    def __init__(self, symbol_names: Iterable[str] | None = None):
        self.symbol_names = [s.strip().upper() for s in (symbol_names or []) if s and s.strip()]

    def subscribe(self, symbols: Iterable[str]):
        self.symbol_names = [s.strip().upper() for s in symbols if s and s.strip()]

    def stream_ticks(self):
        return []


class KiteMarketDataAdapter(MarketDataAdapter):
    def __init__(
        self,
        api_key: str,
        access_token: str,
        instrument_lookup: dict[int, str] | None = None,
        root: str | None = None,
        rest_root: str | None = None,
        ws_root: str | None = None,
        sandbox_mode: bool = False,
        sandbox_user_id: str | None = None,
        reconnect: bool = True,
        reconnect_max_tries: int = 50,
        reconnect_max_delay: int = 60,
        connect_timeout: int = 30,
        max_queue_size: int = 10000,
        stale_threshold_seconds: int = 30,
        clock: Callable[[], datetime] | None = None,
    ):
        super().__init__()
        self.api_key = api_key
        self.access_token = access_token
        self.instrument_lookup: dict[int, str] = {
            int(tok): str(sym).strip().upper() for tok, sym in (instrument_lookup or {}).items()
        }
        self._symbol_to_token: dict[str, int] = {sym: tok for tok, sym in self.instrument_lookup.items()}
        self.sandbox_mode = sandbox_mode
        self.sandbox_user_id = sandbox_user_id
        self.root = root
        self.rest_root = rest_root or root or (SANDBOX_REST_ROOT if sandbox_mode else None)
        self.ws_root = ws_root or root or (SANDBOX_WS_ROOT if sandbox_mode else None)
        self.reconnect = reconnect
        self.reconnect_max_tries = reconnect_max_tries
        self.reconnect_max_delay = reconnect_max_delay
        self.connect_timeout = connect_timeout
        self.stale_threshold_seconds = max(1, int(stale_threshold_seconds))
        self._clock: Callable[[], datetime] = clock or (lambda: datetime.now(timezone.utc))
        self._tick_handler: Optional[Callable[[Tick], None]] = None
        self._order_update_handler: Optional[Callable[[dict[str, Any]], None]] = None
        self._status_handler: Optional[Callable[[Dict[str, Any]], None]] = None
        self.tick_queue: Queue[Tick] = Queue(maxsize=max(1, max_queue_size))
        self._last_cum_volume: Dict[Tuple[int, date], int] = {}
        self.connected: bool = False
        self.reconnect_attempts: int = 0
        self.last_tick_utc: Optional[datetime] = None
        self.last_connect_utc: Optional[datetime] = None
        self.last_error: Optional[str] = None
        self.dropped_packets: int = 0

        if KiteConnect is not None:
            self.kite = KiteConnect(api_key=api_key, access_token=access_token, root=self.rest_root)
        else:
            self.kite = None

        if KiteTicker is not None:
            self.ws = KiteTicker(
                api_key,
                access_token,
                root=self.ws_root,
                reconnect=reconnect,
                reconnect_max_tries=reconnect_max_tries,
                reconnect_max_delay=reconnect_max_delay,
                connect_timeout=connect_timeout,
            )
            if sandbox_mode and sandbox_user_id and hasattr(self.ws, "socket_url"):
                url = str(self.ws.socket_url)
                if "user_id=" not in url:
                    sep = "&" if "?" in url else "?"
                    self.ws.socket_url = f"{url}{sep}user_id={sandbox_user_id}"
            self.ws.on_ticks = self._on_ticks
            self.ws.on_connect = self._on_connect
            self.ws.on_close = self._on_close
            self.ws.on_error = self._on_error
            self.ws.on_reconnect = self._on_reconnect
            self.ws.on_order_update = self._on_order_update
        else:
            self.ws = None

    def set_instrument_lookup(self, lookup: dict[int, str]) -> None:
        self.instrument_lookup = {int(tok): str(sym).strip().upper() for tok, sym in lookup.items()}
        self._symbol_to_token = {sym: tok for tok, sym in self.instrument_lookup.items()}

    def set_tick_handler(self, handler: Callable[[Tick], None]) -> None:
        self._tick_handler = handler

    def set_order_update_handler(self, handler: Callable[[dict[str, Any]], None]) -> None:
        self._order_update_handler = handler

    def set_status_handler(self, handler: Callable[[Dict[str, Any]], None]) -> None:
        self._status_handler = handler

    def _emit_status(self) -> None:
        if self._status_handler is not None:
            try:
                self._status_handler(self.health_snapshot())
            except Exception as exc:
                logger.warning("Status handler error: %s", exc)

    def health_snapshot(self, now_utc: datetime | None = None) -> Dict[str, Any]:
        now = ensure_utc(now_utc) if now_utc is not None else ensure_utc(self._clock())
        tick_age: Optional[float] = None
        if self.last_tick_utc is not None:
            tick_age = max(0.0, (now - self.last_tick_utc).total_seconds())
        if not self.connected:
            status = "DISCONNECTED"
        elif tick_age is not None and tick_age > self.stale_threshold_seconds:
            status = "STALE"
        else:
            status = "FRESH"
        return {
            "status": status,
            "connected": self.connected,
            "reconnect_attempts": self.reconnect_attempts,
            "last_tick_utc": self.last_tick_utc.isoformat() if self.last_tick_utc else None,
            "last_connect_utc": self.last_connect_utc.isoformat() if self.last_connect_utc else None,
            "tick_age_seconds": tick_age,
            "dropped_packets": self.dropped_packets,
            "queue_size": self.tick_queue.qsize(),
            "last_error": self.last_error,
        }

    def request_reconnect(self) -> bool:
        if self.ws is None:
            return False
        try:
            self.ws.connect(threaded=True)
            return True
        except Exception as exc:
            self.last_error = str(exc)
            logger.warning("KiteTicker manual reconnect failed: %s", exc)
            return False

    def _resolve_tokens(self, symbols: Iterable[str]) -> List[int]:
        tokens: List[int] = []
        for sym in symbols:
            tok = self._symbol_to_token.get(sym.strip().upper())
            if tok is not None:
                tokens.append(tok)
        return tokens

    def _token_for_symbol(self, symbol: str) -> Optional[int]:
        return self._symbol_to_token.get(symbol.strip().upper())

    def _on_connect(self, ws, response):
        self.connected = True
        self.reconnect_attempts = 0
        self.last_connect_utc = ensure_utc(self._clock())
        self.last_error = None
        self._emit_status()
        if not self.symbol_names:
            return
        tokens = self._resolve_tokens(self.symbol_names)
        if not tokens:
            logger.warning("No matching instrument tokens found for symbols=%s", self.symbol_names)
            return
        ws.subscribe(tokens)
        ws.set_mode(ws.MODE_FULL, tokens)

    def _enqueue_tick(self, tick: Tick) -> None:
        try:
            self.tick_queue.put_nowait(tick)
        except Full:
            try:
                self.tick_queue.get_nowait()
                self.dropped_packets += 1
            except Empty:
                pass
            try:
                self.tick_queue.put_nowait(tick)
            except Full:
                self.dropped_packets += 1
            logger.warning("Tick queue saturated (maxsize=%d); dropped oldest tick", self.tick_queue.maxsize)

    def _on_ticks(self, ws, ticks):
        self.last_tick_utc = ensure_utc(self._clock())
        for raw_tick in ticks:
            normalized = self.normalize_tick(raw_tick)
            self._enqueue_tick(normalized)
            if self._tick_handler is not None:
                self._tick_handler(normalized)

    def drain_ticks(self, limit: int | None = None) -> List[Tick]:
        items: List[Tick] = []
        while limit is None or len(items) < limit:
            try:
                items.append(self.tick_queue.get_nowait())
            except Empty:
                break
        return items

    def _on_order_update(self, ws, data):
        if self._order_update_handler is not None:
            self._order_update_handler(data)

    def _on_reconnect(self, ws, attempts_count):
        self.connected = False
        self.reconnect_attempts = max(self.reconnect_attempts + 1, _safe_int(attempts_count, 0))
        self._emit_status()
        logger.warning("KiteTicker reconnecting (attempt=%s)", attempts_count)

    def _on_close(self, ws, code, reason):
        self.connected = False
        self._emit_status()
        logger.warning("KiteTicker connection closed (code=%s, reason=%s)", code, reason)

    def _on_error(self, ws, code, reason):
        self.last_error = f"{code}: {reason}"
        self._emit_status()
        logger.error("KiteTicker connection error (code=%s, reason=%s)", code, reason)

    def subscribe(self, symbols: Iterable[str]):
        self.symbol_names = [s.strip().upper() for s in symbols if s and s.strip()]
        if self.ws is not None:
            tokens = self._resolve_tokens(self.symbol_names)
            if tokens:
                self.ws.subscribe(tokens)
                self.ws.set_mode(self.ws.MODE_FULL, tokens)

    def _compute_volume_delta(self, instrument_token: int, cum_volume: int, ts_utc: datetime, explicit_delta: Any) -> int:
        if explicit_delta is not None:
            return max(0, _safe_int(explicit_delta, 0))
        ist_day = to_ist(ts_utc).date()
        # Evict stale prior session day entries for this token on rollover
        for key in list(self._last_cum_volume.keys()):
            if key[0] == instrument_token and key[1] != ist_day:
                self._last_cum_volume.pop(key, None)
        cache_key = (instrument_token, ist_day)
        prev_vol = self._last_cum_volume.get(cache_key)
        if prev_vol is None:
            self._last_cum_volume[cache_key] = max(0, cum_volume)
            return 0
        delta = max(0, cum_volume - prev_vol)
        if cum_volume >= prev_vol:
            self._last_cum_volume[cache_key] = cum_volume
        return delta

    def normalize_tick(self, payload: dict[str, Any]) -> Tick:
        instrument_token = _safe_int(payload.get("instrument_token"), 0)
        symbol = self.instrument_lookup.get(instrument_token, payload.get("symbol") or "UNKNOWN")
        symbol = str(symbol).strip().upper() if symbol else "UNKNOWN"

        raw_ts = payload.get("exchange_timestamp") or payload.get("last_trade_time") or payload.get("timestamp")
        ts_utc = ensure_utc(raw_ts)

        depth = payload.get("depth") or {"buy": [], "sell": []}
        buy_depth = depth.get("buy") or []
        sell_depth = depth.get("sell") or []

        parsed_bids: List[Tuple[float, int]] = []
        bid_orders: List[int] = []
        for level in buy_depth:
            if not isinstance(level, dict):
                continue
            price = _safe_float(level.get("price"), 0.0)
            qty = _safe_int(level.get("quantity"), 0)
            if price > 0.0 and qty > 0:
                parsed_bids.append((price, qty))
                bid_orders.append(_safe_int(level.get("orders"), 0))

        parsed_asks: List[Tuple[float, int]] = []
        ask_orders: List[int] = []
        for level in sell_depth:
            if not isinstance(level, dict):
                continue
            price = _safe_float(level.get("price"), 0.0)
            qty = _safe_int(level.get("quantity"), 0)
            if price > 0.0 and qty > 0:
                parsed_asks.append((price, qty))
                ask_orders.append(_safe_int(level.get("orders"), 0))

        bid = parsed_bids[0][0] if parsed_bids else 0.0
        ask = parsed_asks[0][0] if parsed_asks else 0.0

        raw_ltp = payload.get("last_price")
        if raw_ltp is None:
            raw_ltp = payload.get("ltp")
        ltp = _safe_float(raw_ltp, 0.0)

        raw_vol = payload.get("volume_traded")
        if raw_vol is None:
            raw_vol = payload.get("total_volume_traded")
        if raw_vol is None:
            raw_vol = payload.get("volume")
        cum_volume = max(0, _safe_int(raw_vol, 0))
        volume_delta = self._compute_volume_delta(
            instrument_token=instrument_token,
            cum_volume=cum_volume,
            ts_utc=ts_utc,
            explicit_delta=payload.get("volume_delta"),
        )

        ohlc_raw = payload.get("ohlc")
        ohlc = (
            {str(k): _safe_float(v, 0.0) for k, v in ohlc_raw.items() if v is not None}
            if isinstance(ohlc_raw, dict)
            else None
        )

        return Tick(
            symbol=symbol,
            instrument_token=instrument_token,
            ltp=ltp,
            last_traded_quantity=max(0, _safe_int(payload.get("last_traded_quantity"), 0)),
            volume=cum_volume,
            volume_delta=volume_delta,
            timestamp=ts_utc,
            bid=bid,
            ask=ask,
            vwap=_optional_float(payload.get("average_price") if payload.get("average_price") is not None else payload.get("vwap")),
            oi=payload.get("oi") if payload.get("oi") is not None else None,
            ohlc=ohlc,
            lower_circuit=_optional_float(payload.get("lower_circuit_limit")),
            upper_circuit=_optional_float(payload.get("upper_circuit_limit")),
            depth={"bids": parsed_bids, "asks": parsed_asks},
            depth_orders={"bids": bid_orders, "asks": ask_orders} if (bid_orders or ask_orders) else None,
        )

    def connect(self, threaded: bool = False):
        if self.ws is not None:
            self.ws.connect(threaded=threaded)

    def close(self):
        if self.ws is not None:
            self.ws.close()

    def stream_ticks(self):
        return self.drain_ticks()


class KiteFeedWatchdog:
    """Monitors KiteMarketDataAdapter health, triggers reconnects, and halts on exhausted retries."""

    def __init__(
        self,
        adapter: KiteMarketDataAdapter,
        *,
        kill_switch: Any = None,
        stale_threshold_seconds: int = 30,
        max_reconnect_failures: int = 10,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.adapter = adapter
        self.kill_switch = kill_switch
        self.stale_threshold_seconds = max(1, int(stale_threshold_seconds))
        self.max_reconnect_failures = max(1, int(max_reconnect_failures))
        self._clock: Callable[[], datetime] = clock or adapter._clock

    def check_health(self, now_utc: datetime | None = None, *, trigger_reconnect: bool = True) -> Dict[str, Any]:
        now = ensure_utc(now_utc) if now_utc is not None else ensure_utc(self._clock())
        snap = self.adapter.health_snapshot(now_utc=now)
        tick_age = snap.get("tick_age_seconds")
        status = snap["status"]
        if snap["connected"] and tick_age is not None and tick_age > self.stale_threshold_seconds:
            status = "STALE"
            snap["status"] = "STALE"

        action = "NONE"
        if not self.adapter.connected and self.adapter.reconnect_attempts >= self.max_reconnect_failures:
            action = "RECONNECT_EXHAUSTED_HALT"
            if self.kill_switch is not None:
                self.kill_switch.activate(
                    f"KiteTicker reconnect attempts exhausted ({self.adapter.reconnect_attempts})",
                    triggered_by="feed_watchdog",
                    ts=now,
                )
        elif status in {"STALE", "DISCONNECTED"} and trigger_reconnect:
            self.adapter.request_reconnect()
            action = "RECONNECT_REQUESTED"

        snap["watchdog_action"] = action
        return snap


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
            stable_token = 100000 + (zlib.crc32(symbol.upper().encode("utf-8")) % 900000)
            ticks.append(
                Tick(
                    symbol=symbol,
                    instrument_token=stable_token,
                    ltp=round(price, 2),
                    last_traded_quantity=10 + self._counter,
                    volume=1000 + self._counter * 10,
                    volume_delta=10,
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
