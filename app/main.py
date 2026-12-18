from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from uuid import uuid4

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse

from app.api.schemas import APIAppError, APIMeta, APIResponse, APIError
from app.api.security import SlidingWindowRateLimiter, make_auth_and_rate_limit_dep
from app.api.v1 import build_v1_router
from app.candle_engine import CandleAggregator
from app.config import settings
from app.kite_auth import KiteAuthClient, KiteAuthError, public_session_summary
from app.models import Tick
from app.service import MarketDataService
from app.state_manager import MarketStateManager
from app.storage import PostgresCandleStore, PostgresHarnessStore, RedisStateStore
from app.time_utils import seconds_until_next_kite_flush

logger = logging.getLogger(__name__)

market_state_manager = MarketStateManager(stale_threshold_seconds=settings.stale_threshold_seconds)
candle_aggregator = CandleAggregator(timeframes=("1m", "5m", "15m"), max_candles=settings.max_candles_per_series)
redis_store = RedisStateStore(settings.redis_url)
postgres_store = PostgresCandleStore(settings.postgres_url)
harness_store = PostgresHarnessStore(settings.postgres_url, open_pool=False)
market_data_service = MarketDataService(
    state_manager=market_state_manager,
    candle_aggregator=candle_aggregator,
)
rate_limiter = SlidingWindowRateLimiter(lambda: settings.api_rate_limit_per_sec)
write_guard = make_auth_and_rate_limit_dep(lambda: settings, rate_limiter)


@asynccontextmanager
async def lifespan(application: FastAPI):
    application.state.kite_session = None
    if settings.auto_migrate:
        try:
            harness_store.open()
            harness_store.apply_migrations(include_stage2=False)
        except Exception as exc:
            logger.warning("Startup migration skipped/failed: %s", exc)
    yield
    harness_store.close()


app = FastAPI(title="Market Data API", version="1.0.0", lifespan=lifespan)
app.state.kite_session = None


@app.middleware("http")
async def request_id_middleware(request: Request, call_next):
    request_id = request.headers.get("X-Request-ID") or f"req_{uuid4().hex[:12]}"
    request.state.request_id = request_id
    response = await call_next(request)
    response.headers["X-Request-ID"] = request_id
    return response


@app.exception_handler(APIAppError)
async def api_app_error_handler(request: Request, exc: APIAppError):
    request_id = getattr(request.state, "request_id", f"req_{uuid4().hex[:12]}")
    if request.url.path.startswith("/api/v1"):
        payload = APIResponse(
            success=False,
            data=None,
            meta=APIMeta(request_id=request_id),
            error=APIError(code=exc.code, message=exc.message, details=exc.details),
        ).model_dump()
    else:
        payload = {"detail": exc.message, "code": exc.code}
    headers = dict(exc.headers)
    headers["X-Request-ID"] = request_id
    return JSONResponse(status_code=exc.status_code, content=payload, headers=headers)


@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    request_id = getattr(request.state, "request_id", f"req_{uuid4().hex[:12]}")
    if request.url.path.startswith("/api/v1"):
        payload = APIResponse(
            success=False,
            data=None,
            meta=APIMeta(request_id=request_id),
            error=APIError(code=f"HTTP_{exc.status_code}", message=str(exc.detail)),
        ).model_dump()
    else:
        payload = {"detail": exc.detail}
    return JSONResponse(status_code=exc.status_code, content=payload, headers={"X-Request-ID": request_id})


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    request_id = getattr(request.state, "request_id", f"req_{uuid4().hex[:12]}")
    if request.url.path.startswith("/api/v1"):
        payload = APIResponse(
            success=False,
            data=None,
            meta=APIMeta(request_id=request_id),
            error=APIError(code="VALIDATION_ERROR", message="Request validation failed", details=exc.errors()),
        ).model_dump()
    else:
        payload = {"detail": exc.errors()}
    return JSONResponse(status_code=422, content=payload, headers={"X-Request-ID": request_id})


app.include_router(
    build_v1_router(
        service=market_data_service,
        redis_store=redis_store,
        candle_store=postgres_store,
        harness_store=harness_store,
        settings_getter=lambda: settings,
        write_guard=write_guard,
    ),
    prefix="/api/v1",
)


def _mark_deprecated(response: Response, successor: str) -> None:
    response.headers["Deprecation"] = "true"
    response.headers["Link"] = f'<{successor}>; rel="successor-version"'


@app.get("/health", deprecated=True)
def health(response: Response):
    _mark_deprecated(response, "/api/v1/health")
    return {
        "status": "ok",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "redis": redis_store.ping(),
        "postgres": postgres_store.healthcheck(),
    }


@app.get("/auth/login", deprecated=True)
def auth_login(response: Response):
    if settings.app_env == "prod" and not settings.kite_api_key:
        raise HTTPException(status_code=503, detail="KITE_API_KEY is not configured")
    auth = KiteAuthClient(
        api_key=settings.kite_api_key or "demo_key",
        api_secret=settings.kite_api_secret or "demo_secret",
        redirect_url=settings.kite_redirect_url,
        allow_mock_auth=settings.allow_mock_auth,
    )
    return RedirectResponse(
        auth.login_url(),
        status_code=307,
        headers={
            "Deprecation": "true",
            "Link": '</api/v1/auth/login>; rel="successor-version"',
        },
    )


@app.get("/auth/callback", deprecated=True)
def auth_callback(response: Response, request_token: str = Query(..., min_length=1)):
    _mark_deprecated(response, "/api/v1/auth/callback")
    auth = KiteAuthClient(
        api_key=settings.kite_api_key,
        api_secret=settings.kite_api_secret,
        redirect_url=settings.kite_redirect_url,
        allow_mock_auth=settings.allow_mock_auth,
    )
    try:
        session_payload = auth.exchange_request_token(request_token)
    except KiteAuthError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    persisted = redis_store.set_encrypted_json(
        "kite:session:active",
        session_payload,
        enc_key=settings.kite_session_enc_key,
        ttl_seconds=seconds_until_next_kite_flush(),
    )
    summary = public_session_summary(session_payload, persisted=persisted)
    app.state.kite_session = summary
    return summary


@app.get("/market/{symbol}", deprecated=True)
def get_market(response: Response, symbol: str):
    _mark_deprecated(response, f"/api/v1/markets/{symbol.upper()}")
    state = market_data_service.get_state(symbol.upper())
    if state is None:
        raise HTTPException(status_code=404, detail="Market state not found")
    return state.model_dump(mode="json")


@app.get("/status/data", deprecated=True)
def status_data(response: Response):
    _mark_deprecated(response, "/api/v1/status/data")
    states = market_data_service.all_states()
    return {
        "instruments": len(states),
        "fresh": sum(1 for s in states.values() if s.market_data_status == "FRESH"),
        "stale": sum(1 for s in states.values() if s.market_data_status == "STALE"),
        "disconnected": sum(1 for s in states.values() if s.market_data_status == "DISCONNECTED"),
        "redis": redis_store.ping(),
        "postgres": postgres_store.healthcheck(),
    }


@app.get("/status/instruments", deprecated=True)
def status_instruments(response: Response):
    _mark_deprecated(response, "/api/v1/instruments")
    return {"symbols": list(market_data_service.all_states().keys())}


@app.get("/candles/{symbol}", deprecated=True)
def get_candles(response: Response, symbol: str, timeframe: str = "5m"):
    _mark_deprecated(response, f"/api/v1/candles/{symbol.upper()}")
    if timeframe not in {"1m", "5m", "15m"}:
        raise HTTPException(status_code=400, detail="Unsupported timeframe")
    candles = market_data_service.get_candles(
        symbol.upper(),
        timeframe,
        datetime(2020, 1, 1, tzinfo=timezone.utc),
        datetime.now(timezone.utc),
        include_forming=True,
    )
    return [c.model_dump(mode="json") for c in candles]


@app.post("/tick", deprecated=True, dependencies=[Depends(write_guard)])
async def ingest_tick(response: Response, tick: Tick):
    _mark_deprecated(response, "/api/v1/ticks")
    state, forming, closed = market_data_service.ingest_tick_with_bars(tick)
    await run_in_threadpool(redis_store.set_state, f"market:{state.symbol}", state.model_dump(mode="json"), ttl_seconds=300)
    for candle in closed or forming:
        await run_in_threadpool(postgres_store.save_candle, candle)
    return {"status": "accepted", "symbol": state.symbol, "ltp": state.ltp}
