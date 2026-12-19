from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Protocol

from app.time_utils import ensure_utc


class Clock(Protocol):
    """Monotonic UTC clock protocol shared across replay, shadow, and live modes."""

    def now(self) -> datetime: ...


class WallClock:
    """Real-time UTC wall clock for Mode 3 shadow and Mode 4 live execution."""

    def now(self) -> datetime:
        return datetime.now(timezone.utc)


class SimClock:
    """Deterministic monotonic UTC simulation clock for Mode 1/2 replay."""

    def __init__(self, start_ts: datetime | str | None = None) -> None:
        self._current: datetime = (
            datetime(2026, 1, 2, 3, 45, tzinfo=timezone.utc)
            if start_ts is None
            else ensure_utc(start_ts)
        )

    def now(self) -> datetime:
        return self._current

    def advance_to(self, ts: datetime | str) -> datetime:
        target = ensure_utc(ts)
        if target < self._current:
            raise ValueError(
                f"SimClock cannot move backwards: current={self._current.isoformat()}, target={target.isoformat()}"
            )
        self._current = target
        return self._current

    def advance_by(self, delta: timedelta) -> datetime:
        if delta < timedelta(0):
            raise ValueError(f"SimClock delta must be non-negative, got {delta}")
        self._current = self._current + delta
        return self._current
