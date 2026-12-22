from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

from scripts.backfill import TokenBucketRateLimiter, fetch_kite_historical_chunked
from scripts.run_shadow_session import run_mock_shadow_session

IST = ZoneInfo("Asia/Kolkata")


class _MemRedis:
    def __init__(self) -> None:
        self.data: dict = {}

    def ping(self) -> bool:
        return True

    def set_state(self, k, v, *, ttl_seconds=None) -> bool:
        del ttl_seconds
        self.data[k] = v
        return True

    def get_state(self, k):
        return self.data.get(k)

    def delete(self, k) -> bool:
        self.data.pop(k, None)
        return True


def test_mock_shadow_session_checkpoint_restore_and_eod_purge(tmp_path):
    redis = _MemRedis()
    out_file = tmp_path / "shadow_summary.json"

    s1 = run_mock_shadow_session(
        symbols=("RELIANCE", "HDFCBANK"),
        family="vwap_reversion",
        product="MIS",
        initial_cash=Decimal("100000.00"),
        ticks=12,
        run_id_seed="test-ckpt",
        restore_checkpoint=False,
        simulate_eod=True,
        redis_store=redis,  # type: ignore[arg-type]
        summary_out=str(out_file),
    )
    assert s1["final_phase"] == "CLOSED_POST"
    assert s1["open_positions"] == 0
    assert s1["ephemeral_ticks_remaining"] == 0
    assert s1["total_purged_ticks"] > 0
    assert s1["checkpoint_key"] in redis.data
    assert json.loads(out_file.read_text(encoding="utf-8"))["run_id"] == s1["run_id"]

    # Second run restores exact checkpoint persisted in Redis
    s2 = run_mock_shadow_session(
        symbols=("RELIANCE", "HDFCBANK"),
        family="vwap_reversion",
        product="MIS",
        initial_cash=Decimal("100000.00"),
        ticks=6,
        run_id_seed="test-ckpt",
        restore_checkpoint=True,
        simulate_eod=False,
        redis_store=redis,  # type: ignore[arg-type]
    )
    assert s2["checkpoint_restored"] is True
    assert s2["run_id"] == s1["run_id"]


def test_fetch_kite_historical_chunked_splits_ranges_and_dedupes():
    calls: list[tuple[datetime, datetime]] = []

    class _FakeKite:
        def historical_data(self, token, from_dt, to_dt, interval):
            del token, interval
            calls.append((from_dt, to_dt))
            # Emit one valid 10:00 IST bar at both chunk start and end to test boundary dedup
            bar_a = datetime(from_dt.year, from_dt.month, from_dt.day, 10, 0, tzinfo=IST)
            bar_b = datetime(to_dt.year, to_dt.month, to_dt.day, 10, 0, tzinfo=IST)
            return [
                {"date": bar_a, "open": 100, "high": 102, "low": 99, "close": 101, "volume": 500},
                {"date": bar_b, "open": 101, "high": 103, "low": 100, "close": 102, "volume": 600},
            ]

    sleeps: list[float] = []
    t_now = [100.0]

    def _clock() -> float:
        return t_now[0]

    def _sleep(sec: float) -> None:
        sleeps.append(sec)
        t_now[0] += sec

    limiter = TokenBucketRateLimiter(rate_per_sec=2.5, clock=_clock, sleep_fn=_sleep)
    start = datetime(2026, 1, 5, 3, 45, tzinfo=timezone.utc)
    end = start + timedelta(days=130)  # Exceeds 60d cap for 1m -> must split into 3 chunks

    bars = fetch_kite_historical_chunked(
        _FakeKite(),
        instrument_token=738561,
        symbol="RELIANCE",
        interval="minute",
        from_dt=start,
        to_dt=end,
        rate_limiter=limiter,
    )
    assert len(calls) == 3
    assert len(sleeps) == 2
    assert all(abs(s - 0.4) < 1e-6 for s in sleeps)
    # Chronological and deduplicated timestamps
    ts_list = [c.ts for c in bars]
    assert ts_list == sorted(set(ts_list))
