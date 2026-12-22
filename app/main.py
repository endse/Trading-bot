from __future__ import annotations

import logging
import mimetypes
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional
from urllib.parse import quote_plus
from uuid import uuid4

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api.schemas import APIAppError, APIError, APIMeta, APIResponse
from app.api.security import SlidingWindowRateLimiter, make_auth_and_rate_limit_dep
from app.api.v1 import build_v1_router
from app.candle_engine import CandleAggregator
from app.config import settings
from app.kite_auth import KiteAuthClient, KiteAuthError, public_session_summary
from app.models import TickIngest
from app.risk.kill_switch import KillSwitchController
from app.routes import HarnessManager, LiveGateManager, build_harness_router, build_live_router, build_risk_router
from app.service import MarketDataService
from app.state_manager import MarketStateManager
from app.storage import PostgresCandleStore, PostgresHarnessStore, RedisStateStore
from app.time_utils import seconds_until_next_kite_flush

logger = logging.getLogger(__name__)
FRONTEND_DIST_DIR = Path(__file__).resolve().parents[1] / "frontend" / "dist"

LEGACY_EXACT_SUCCESSORS = {
    "/health": "/api/v1/health",
    "/auth/login": "/api/v1/auth/login",
    "/auth/callback": "/api/v1/auth/callback",
    "/status/data": "/api/v1/status/data",
    "/status/instruments": "/api/v1/instruments",
    "/tick": "/api/v1/ticks",
}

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
kill_switch_controller = KillSwitchController(redis_store=redis_store, fail_closed_on_redis_error=False)
live_gate_manager = LiveGateManager(
    settings_getter=lambda: settings,
    redis_store=redis_store,
    kill_switch=kill_switch_controller,
    harness_store=harness_store,
)
harness_manager = HarnessManager(
    settings_getter=lambda: settings,
    harness_store=harness_store,
    redis_store=redis_store,
    kill_switch=kill_switch_controller,
)


def _legacy_successor_for(path: str) -> Optional[str]:
    if path in LEGACY_EXACT_SUCCESSORS:
        return LEGACY_EXACT_SUCCESSORS[path]
    if path.startswith("/market/"):
        sym = path[len("/market/") :].strip().upper()
        return f"/api/v1/markets/{sym}"
    if path.startswith("/candles/"):
        sym = path[len("/candles/") :].strip().upper()
        return f"/api/v1/candles/{sym}"
    return None


def _pg_health() -> bool:
    if harness_store._pool is not None:
        return harness_store.healthcheck()
    return postgres_store.healthcheck()


def _hydrate_kite_session(application: FastAPI) -> Optional[dict]:
    try:
        stored = redis_store.get_encrypted_json(
            "kite:session:active",
            enc_key=settings.kite_session_enc_key,
        )
    except Exception as exc:
        logger.warning("Failed hydrating persisted Kite session from Redis at startup: %s", exc)
        application.state.kite_session = None
        return None
    if isinstance(stored, dict) and stored.get("access_token"):
        summary = public_session_summary(stored, persisted=True)
        summary["login_ts"] = stored.get("login_ts")
        application.state.kite_session = summary
        ttl_remaining = redis_store.ttl("kite:session:active")
        logger.info(
            "Hydrated persisted Kite session from Redis (user_id=%s, mode=%s, ttl_seconds=%s)",
            summary.get("user_id"),
            summary.get("mode"),
            ttl_remaining,
        )
        return summary
    application.state.kite_session = None
    return None


@asynccontextmanager
async def lifespan(application: FastAPI):
    application.state.kite_session = None
    if settings.kite_session_enc_key_is_ephemeral:
        logger.warning(
            "KITE_SESSION_ENC_KEY is ephemeral (not set in env/.env); persisted Redis Kite sessions will not survive restarts."
        )
    _hydrate_kite_session(application)
    try:
        harness_store.open()
        if settings.auto_migrate:
            harness_store.apply_migrations(include_stage2=False)
    except Exception as exc:
        logger.warning("Postgres pool / migration init skipped at startup: %s", exc)
    yield
    harness_store.close()


app = FastAPI(title="Market Data API", version="1.0.0", lifespan=lifespan)
app.state.kite_session = None


@app.middleware("http")
async def request_id_and_deprecation_middleware(request: Request, call_next):
    request_id = request.headers.get("X-Request-ID") or f"req_{uuid4().hex[:12]}"
    request.state.request_id = request_id
    response = await call_next(request)
    response.headers["X-Request-ID"] = request_id
    successor = _legacy_successor_for(request.url.path)
    if successor is not None:
        response.headers["Deprecation"] = "true"
        response.headers["Link"] = f'<{successor}>; rel="successor-version"'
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


@app.exception_handler(StarletteHTTPException)
async def starlette_http_exception_handler(request: Request, exc: StarletteHTTPException):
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
    encoded_errors = jsonable_encoder(exc.errors())
    if request.url.path.startswith("/api/v1"):
        payload = APIResponse(
            success=False,
            data=None,
            meta=APIMeta(request_id=request_id),
            error=APIError(code="VALIDATION_ERROR", message="Request validation failed", details=encoded_errors),
        ).model_dump()
    else:
        payload = {"detail": encoded_errors}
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
app.include_router(
    build_harness_router(manager=harness_manager, write_guard=write_guard, live_gate=live_gate_manager),
    prefix="/api/v1/harness",
)
app.include_router(
    build_live_router(manager=live_gate_manager, write_guard=write_guard),
    prefix="/api/v1/live",
)
app.include_router(
    build_risk_router(
        manager=harness_manager,
        kill_switch=kill_switch_controller,
        service=market_data_service,
        write_guard=write_guard,
    ),
    prefix="/api/v1/risk",
)


@app.get("/health", deprecated=True)
def health():
    return {
        "status": "ok",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "redis": redis_store.ping(),
        "postgres": _pg_health(),
    }


@app.get("/auth/login", deprecated=True)
def auth_login(request: Request, force: bool = Query(default=False)):
    if not force and _prefers_html(request):
        reused_user_id: Optional[str] = None
        try:
            stored = redis_store.get_encrypted_json(
                "kite:session:active",
                enc_key=settings.kite_session_enc_key,
            )
            if isinstance(stored, dict) and stored.get("access_token"):
                summary = public_session_summary(stored, persisted=True)
                summary["login_ts"] = stored.get("login_ts")
                request.app.state.kite_session = summary
                reused_user_id = str(summary.get("user_id") or "")
        except Exception:
            pass
        if reused_user_id is None:
            cached = getattr(request.app.state, "kite_session", None)
            if isinstance(cached, dict) and cached.get("status") == "session_created" and not cached.get("session_persisted"):
                reused_user_id = str(cached.get("user_id") or "")
        if reused_user_id is not None:
            return RedirectResponse(
                f"/?kite_auth=connected&user_id={quote_plus(reused_user_id)}&reused=1",
                status_code=303,
            )
    if settings.app_env == "prod" and not settings.kite_api_key:
        raise HTTPException(status_code=503, detail="KITE_API_KEY is not configured")
    auth = KiteAuthClient(
        api_key=settings.kite_api_key or "demo_key",
        api_secret=settings.kite_api_secret or "demo_secret",
        redirect_url=settings.kite_redirect_url,
        allow_mock_auth=settings.allow_mock_auth,
    )
    return RedirectResponse(auth.login_url(), status_code=307)


def _prefers_html(request: Request) -> bool:
    return (
        "text/html" in request.headers.get("accept", "").lower()
        and request.query_params.get("format") != "json"
    )


@app.get("/auth/callback", deprecated=True)
def auth_callback(
    request: Request,
    request_token: Optional[str] = Query(default=None),
    status: Optional[str] = Query(default=None),
):
    del status
    if not request_token or not request_token.strip():
        if _prefers_html(request):
            return RedirectResponse("/?kite_auth=error&reason=missing_request_token", status_code=303)
        raise HTTPException(status_code=422, detail="Missing request_token")

    auth = KiteAuthClient(
        api_key=settings.kite_api_key,
        api_secret=settings.kite_api_secret,
        redirect_url=settings.kite_redirect_url,
        allow_mock_auth=settings.allow_mock_auth,
    )
    try:
        session_payload = auth.exchange_request_token(request_token.strip())
    except KiteAuthError as exc:
        if _prefers_html(request):
            return RedirectResponse("/?kite_auth=error&reason=exchange_failed", status_code=303)
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    persisted = redis_store.set_encrypted_json(
        "kite:session:active",
        session_payload,
        enc_key=settings.kite_session_enc_key,
        ttl_seconds=seconds_until_next_kite_flush(),
    )
    summary = public_session_summary(session_payload, persisted=persisted)
    cached_summary = dict(summary)
    cached_summary["login_ts"] = session_payload.get("login_ts")
    app.state.kite_session = cached_summary
    if _prefers_html(request):
        user_id = quote_plus(str(summary.get("user_id") or ""))
        return RedirectResponse(f"/?kite_auth=connected&user_id={user_id}", status_code=303)
    return summary


@app.get("/market/{symbol}", deprecated=True)
def get_market(symbol: str):
    state = market_data_service.get_state(symbol.upper())
    if state is None:
        raise HTTPException(status_code=404, detail="Market state not found")
    return state.model_dump(mode="json")


@app.get("/status/data", deprecated=True)
def status_data():
    states = market_data_service.all_states()
    return {
        "instruments": len(states),
        "fresh": sum(1 for s in states.values() if s.market_data_status == "FRESH"),
        "stale": sum(1 for s in states.values() if s.market_data_status == "STALE"),
        "disconnected": sum(1 for s in states.values() if s.market_data_status == "DISCONNECTED"),
        "redis": redis_store.ping(),
        "postgres": _pg_health(),
    }


@app.get("/status/instruments", deprecated=True)
def status_instruments():
    return {"symbols": list(market_data_service.all_states().keys())}


@app.get("/candles/{symbol}", deprecated=True)
def get_candles(symbol: str, timeframe: str = "5m"):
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
async def ingest_tick(tick: TickIngest):
    state, forming, closed = market_data_service.ingest_tick_with_bars(tick)
    await run_in_threadpool(redis_store.set_state, f"market:{state.symbol}", state.model_dump(mode="json"), ttl_seconds=300)
    to_persist = closed or forming
    if harness_store._pool is not None and to_persist:
        await run_in_threadpool(harness_store.save_candles_bulk, to_persist)
    else:
        for candle in to_persist:
            await run_in_threadpool(postgres_store.save_candle, candle)
    return {"status": "accepted", "symbol": state.symbol, "ltp": state.ltp}


@app.get("/", include_in_schema=False)
def serve_cockpit_index():
    index_file = FRONTEND_DIST_DIR / "index.html"
    if index_file.is_file():
        return FileResponse(index_file, media_type="text/html")
    return {
        "service": "Trading-Bot Market Data API",
        "docs": "/docs",
        "cockpit_status": "not_built (run npm run build inside frontend/)",
    }


@app.get("/assets/{asset_path:path}", include_in_schema=False)
def serve_cockpit_asset(asset_path: str):
    assets_root = (FRONTEND_DIST_DIR / "assets").resolve()
    target = (assets_root / asset_path).resolve()
    if not assets_root.is_dir() or not target.is_relative_to(assets_root) or not target.is_file():
        raise HTTPException(status_code=404, detail="Asset not found")
    media_type, _ = mimetypes.guess_type(str(target))
    return FileResponse(target, media_type=media_type or "application/octet-stream")
