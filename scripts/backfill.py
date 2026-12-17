#!/usr/bin/env python3
"""Minimal backfill bootstrap for Day 1 historical context."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.models import Tick


def build_sample_history() -> list[Tick]:
    base = datetime(2024, 1, 2, 9, 15, tzinfo=timezone.utc)
    ticks: list[Tick] = []
    for offset in range(10):
        price = 100.0 + offset
        ticks.append(
            Tick(
                symbol="RELIANCE",
                instrument_token=123456,
                ltp=price,
                last_traded_quantity=10,
                volume=100 + offset,
                timestamp=base + timedelta(minutes=offset),
                bid=price - 0.1,
                ask=price + 0.1,
                depth={"bids": [(price - 0.1, 10)], "asks": [(price + 0.1, 10)]},
            )
        )
    return ticks


if __name__ == "__main__":
    for tick in build_sample_history():
        print(tick.model_dump())
