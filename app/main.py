from __future__ import annotations

from datetime import datetime, timezone

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import RedirectResponse

from app.candle_engine import CandleAggregator
from app.config import settings
from app.kite_auth import KiteAuthClient
from app.models import Tick
from app.state_manager import MarketStateManager
from app.storage import PostgresCandleStore, RedisStateStore

app = FastAPI(title="Market Data API")
market_state_manager = MarketStateManager()
candle_aggregator = CandleAggregator(timeframes=("1m", "5m", "15m"))
redis_store = RedisStateStore(settings.redis_url)
postgres_store = PostgresCandleStore(settings.postgres_url)
app.state.kite_session = None


@app.get("/health")
def health():
    return {
        "status": "ok",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "redis": redis_store.ping(),
        "postgres": postgres_store.healthcheck(),
    }


@app.get("/auth/login")
def auth_login():
    api_key = settings.kite_api_key or "demo_key"
    auth = KiteAuthClient(
        api_key=api_key,
        api_secret=settings.kite_api_secret or "demo_secret",
        redirect_url=settings.kite_redirect_url,
    )
    return RedirectResponse(auth.login_url(), status_code=307)


@app.get("/auth/callback")
def auth_callback(request_token: str = Query(..., min_length=1)):
    auth = KiteAuthClient(
        api_key=settings.kite_api_key or "demo_key",
        api_secret=settings.kite_api_secret or "demo_secret",
        redirect_url=settings.kite_redirect_url,
    )
    session_payload = auth.exchange_request_token(request_token)
    app.state.kite_session = session_payload
    return {
        "status": "session_created",
        "mode": session_payload.get("mode"),
        "request_token": request_token,
        "access_token": session_payload.get("access_token"),
        "refresh_token": session_payload.get("refresh_token"),
    }


@app.get("/market/{symbol}")
def get_market(symbol: str):
    state = market_state_manager.get_state(symbol.upper())
    if state is None:
        raise HTTPException(status_code=404, detail="Market state not found")
    return state.model_dump()


@app.get("/status/data")
def status_data():
    states = market_state_manager.all_states()
    return {
        "instruments": len(states),
        "fresh": sum(1 for s in states.values() if s.market_data_status == "FRESH"),
        "stale": sum(1 for s in states.values() if s.market_data_status == "STALE"),
        "disconnected": sum(1 for s in states.values() if s.market_data_status == "DISCONNECTED"),
        "redis": redis_store.ping(),
        "postgres": postgres_store.healthcheck(),
    }


@app.get("/status/instruments")
def status_instruments():
    return {"symbols": list(market_state_manager.all_states().keys())}


@app.get("/candles/{symbol}")
def get_candles(symbol: str, timeframe: str = "5m"):
    if timeframe not in {"1m", "5m", "15m"}:
        raise HTTPException(status_code=400, detail="Unsupported timeframe")
    return [c.model_dump() for c in candle_aggregator.get_candles(symbol.upper(), timeframe, datetime(2024, 1, 1, tzinfo=timezone.utc), datetime.now(timezone.utc))]


@app.on_event("startup")
def startup_event():
    postgres_store.create_schema()
    for symbol in settings.instruments:
        redis_store.set_state(f"market:{symbol}", {"symbol": symbol, "status": "ready"})


@app.post("/tick")
def ingest_tick(tick: Tick):
    state = market_state_manager.apply_tick(tick)
    candles = candle_aggregator.apply_tick(tick)
    redis_store.set_state(f"market:{tick.symbol}", state.model_dump())
    for candle in candles:
        postgres_store.save_candle(candle)
    return {"status": "accepted", "symbol": tick.symbol, "ltp": tick.ltp}
