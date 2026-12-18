from __future__ import annotations

import re
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
KITE_DAILY_FLUSH_TIME = time(5, 55, 0)


def ensure_utc(dt: datetime | str | None, *, default_tz: ZoneInfo | timezone = IST) -> datetime:
    """Normalize a datetime or ISO-8601 string into timezone-aware UTC.

    Naive timestamps (such as Kite WebSocket IST exchange_timestamp values)
    are interpreted in ``default_tz`` (IST by default) before converting to UTC.
    """
    if dt is None:
        return datetime.now(timezone.utc)
    if isinstance(dt, str):
        cleaned = re.sub(r" (\d{2}:?\d{2})$", r"+\1", dt.strip()).replace("Z", "+00:00")
        parsed = datetime.fromisoformat(cleaned)
    else:
        parsed = dt
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return parsed.replace(tzinfo=default_tz).astimezone(timezone.utc)
    return parsed.astimezone(timezone.utc)


def to_ist(dt: datetime | str | None) -> datetime:
    """Convert any timestamp to timezone-aware Asia/Kolkata (IST)."""
    return ensure_utc(dt).astimezone(IST)


def seconds_until_next_kite_flush(now_utc: datetime | None = None) -> int:
    """Return seconds remaining until Zerodha's next ~05:55 IST token flush (minimum 60s)."""
    now_ist = to_ist(now_utc)
    candidate_flush = datetime.combine(now_ist.date(), KITE_DAILY_FLUSH_TIME, tzinfo=IST)
    if now_ist >= candidate_flush:
        candidate_flush = datetime.combine(now_ist.date() + timedelta(days=1), KITE_DAILY_FLUSH_TIME, tzinfo=IST)
    delta = int((candidate_flush - now_ist).total_seconds())
    return max(60, delta)
