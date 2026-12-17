# Trading Bot Market Data Foundation

This repository contains the Day 1 market-data foundation for a paper-trading PoC. It exposes a lightweight FastAPI service that tracks live instrument state, maintains per-minute candle aggregates, and provides health/status surfaces without any order-placement logic.

## Features

- Market state snapshot per symbol
- Stale/disconnected detection for live data
- 1m / 5m / 15m candle aggregation
- FastAPI health and status endpoints
- Redis/PostgreSQL-ready scaffolding for durable persistence

## Project structure

- `app/` — FastAPI app and market-data logic
- `storage/postgres/` — schema definition for durable tables
- `scripts/` — historical backfill and bootstrap utilities
- `tests/` — regression tests for market state and candle behavior

## Local run

```bash
python -m venv .venv
source .venv/bin/activate  # Windows: .venv\Scripts\activate
pip install -r requirements.txt
uvicorn app.main:app --reload
```

Then visit:

- http://localhost:8000/health
- http://localhost:8000/market/RELIANCE
- http://localhost:8000/candles/RELIANCE?timeframe=5m

## Test run

```bash
pytest -q
```

## Notes

- This is research/paper mode only.
- The code intentionally avoids any live execution or order-placement flow.
- Redis and PostgreSQL should be started via Docker Compose for production-like persistence.
