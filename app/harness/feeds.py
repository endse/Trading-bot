from __future__ import annotations

from datetime import datetime, timezone
from typing import Iterable, Iterator, List, Literal, Protocol, Sequence

from app.harness.events import DecimalCandle, MarketEvent
from app.models import Tick
from app.service import MarketDataService
from app.sim.session_fsm import SessionFSM
from app.storage import PostgresHarnessStore
from app.time_utils import ensure_utc


class DataFeed(Protocol):
    """Unified event source protocol across replay, shadow, and live modes."""

    def iter_events(self) -> Iterator[MarketEvent]: ...


class InMemoryEventFeed:
    """Deterministic chronologically sorted in-memory feed for tests and replay."""

    def __init__(self, events: Iterable[MarketEvent]) -> None:
        indexed = list(enumerate(events))
        indexed.sort(key=lambda pair: (ensure_utc(pair[1].ts), pair[0]))
        self._events: tuple[MarketEvent, ...] = tuple(evt for _, evt in indexed)

    def __len__(self) -> int:
        return len(self._events)

    def iter_events(self) -> Iterator[MarketEvent]:
        yield from self._events


class PostgresBarFeed:
    """Cursor-paginated historical BAR_CLOSE reader over PostgresHarnessStore."""

    def __init__(
        self,
        store: PostgresHarnessStore,
        *,
        symbols: Sequence[str],
        timeframes: Sequence[str] = ("5m",),
        start: datetime,
        end: datetime,
        price_basis: Literal["RAW", "ADJUSTED"] = "RAW",
        page_size: int = 500,
        session_fsm: SessionFSM | None = None,
    ) -> None:
        self.store = store
        self.symbols = tuple(s.strip().upper() for s in symbols if s.strip())
        self.timeframes = tuple(timeframes)
        self.start = ensure_utc(start)
        self.end = ensure_utc(end)
        self.price_basis: Literal["RAW", "ADJUSTED"] = price_basis
        self.page_size = max(1, min(1000, page_size))
        self.session_fsm = session_fsm

    def _fetch_series(self, symbol: str, timeframe: str) -> List[DecimalCandle]:
        bars: List[DecimalCandle] = []
        cursor: datetime | None = None
        while True:
            page, next_cursor, has_more = self.store.query_candles(
                symbol=symbol,
                timeframe=timeframe,
                start=self.start,
                end=self.end,
                limit=self.page_size,
                cursor=cursor,
                price_basis=self.price_basis,
            )
            for candle in page:
                bars.append(DecimalCandle.from_candle(candle))
            if not has_more or not next_cursor:
                break
            cursor = ensure_utc(next_cursor)
        return bars

    def iter_events(self) -> Iterator[MarketEvent]:
        collected: List[MarketEvent] = []
        for sym in self.symbols:
            for tf in self.timeframes:
                for bar in self._fetch_series(sym, tf):
                    collected.append(
                        MarketEvent(kind="BAR_CLOSE", ts=bar.ts, symbol=bar.symbol, payload=bar)
                    )

        collected.sort(key=lambda evt: (evt.ts, evt.symbol or "", evt.kind))

        last_phase: str | None = None
        for evt in collected:
            if self.session_fsm is not None:
                state = self.session_fsm.evaluate(evt.ts)
                if state.phase != last_phase:
                    last_phase = state.phase
                    yield MarketEvent(kind="SESSION_PHASE", ts=evt.ts, symbol=None, payload=state)
            yield evt


class KiteLiveFeed:
    """Mode 3/4 ephemeral live-tick feed adapter backed by MarketDataService.

    Reads session-only ticks from MarketDataService's bounded in-memory buffer and
    exposes ``purge_session_buffer()`` for EOD compliance cleanup (ADR-003).
    """

    def __init__(
        self,
        service: MarketDataService,
        *,
        symbols: Sequence[str] | None = None,
        session_fsm: SessionFSM | None = None,
    ) -> None:
        self.service = service
        self.symbols: frozenset[str] | None = (
            frozenset(s.strip().upper() for s in symbols if s.strip()) if symbols is not None else None
        )
        self.session_fsm = session_fsm
        self._last_seen_idx = 0

    def _snapshot_ephemeral_ticks(self) -> List[Tick]:
        # Thread-safe snapshot under MarketDataService's internal buffer lock.
        with self.service._buffer_lock:
            return list(self.service._ephemeral_ticks)

    def drain_events(self) -> List[MarketEvent]:
        ticks = self._snapshot_ephemeral_ticks()
        # Handle ring-buffer rollover cleanly by resetting cursor if buffer shrunk.
        if len(ticks) < self._last_seen_idx:
            self._last_seen_idx = 0
        new_ticks = ticks[self._last_seen_idx :]
        self._last_seen_idx = len(ticks)

        events: List[MarketEvent] = []
        for tick in new_ticks:
            sym = tick.symbol.strip().upper()
            if self.symbols is not None and sym not in self.symbols:
                continue
            ts = ensure_utc(tick.timestamp)
            if self.session_fsm is not None:
                events.append(
                    MarketEvent(kind="SESSION_PHASE", ts=ts, symbol=None, payload=self.session_fsm.evaluate(ts))
                )
            events.append(MarketEvent(kind="TICK", ts=ts, symbol=sym, payload=tick))
        return events

    def iter_events(self) -> Iterator[MarketEvent]:
        yield from self.drain_events()

    def purge_session_buffer(self) -> int:
        """Purge session-scoped live raw ticks at EOD (ADR-003)."""
        self._last_seen_idx = 0
        return self.service.purge_ephemeral_buffer()

    def status(self) -> dict[str, object]:
        return {
            "source": "kite_live_ephemeral",
            "ephemeral_ticks": self.service.ephemeral_tick_count(),
            "cursor": self._last_seen_idx,
            "checked_at": datetime.now(timezone.utc).isoformat(),
        }
