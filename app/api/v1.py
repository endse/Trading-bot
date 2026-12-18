from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Literal, Optional

from fastapi import APIRouter, Depends, Query, Request, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import RedirectResponse

from app.api.schemas import APIAppError, APIMeta, APIResponse
from app.config import Settings
from app.kite_auth import KiteAuthClient, KiteAuthError, public_session_summary
from app.models import TickIngest
from app.service import MarketDataService
from app.storage import PostgresCandleStore, PostgresHarnessStore, RedisStateStore
from app.time_utils import ensure_utc, seconds_until_next_kite_flush


def build_v1_router(
    *,
    service: MarketDataService,
    redis_store: RedisStateStore,
    candle_store: PostgresCandleStore,
    harness_store: PostgresHarnessStore,
    settings_getter: Callable[[], Settings],
    write_guard: Any,
) -> APIRouter:
    router = APIRouter(tags=["v1"])

    def _request_id(request: Request) -> str:
        return getattr(request.state, "request_id", "req_unknown")

    def _meta(request: Request, *, next_cursor: str | None = None, has_more: bool | None = None) -> APIMeta:
        return APIMeta(request_id=_request_id(request), next_cursor=next_cursor, has_more=has_more)

    def _check_pg() -> bool:
        if harness_store._pool is not None:
            return harness_store.healthcheck()
        return candle_store.healthcheck()

    @router.get("/health", response_model=APIResponse[Dict[str, Any]])
    async def v1_health(request: Request):
        current = settings_getter()
        redis_ok = await run_in_threadpool(redis_store.ping)
        pg_ok = await run_in_threadpool(_check_pg)
        pool = harness_store.pool_stats()
        return APIResponse(
            success=True,
            data={
                "status": "ok",
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "app_env": current.app_env,
                "redis": redis_ok,
                "postgres": pg_ok,
                "pool_stats": pool,
            },
            meta=_meta(request),
            error=None,
        )

    @router.get("/auth/login")
    def v1_auth_login():
        current = settings_getter()
        if current.app_env == "prod" and not current.kite_api_key:
            raise APIAppError(status_code=503, code="KITE_NOT_CONFIGURED", message="KITE_API_KEY is not configured")
        auth = KiteAuthClient(
            api_key=current.kite_api_key or "demo_key",
            api_secret=current.kite_api_secret or "demo_secret",
            redirect_url=current.kite_redirect_url,
            allow_mock_auth=current.allow_mock_auth,
        )
        return RedirectResponse(auth.login_url(), status_code=307)

    @router.get("/auth/callback", response_model=APIResponse[Dict[str, Any]])
    async def v1_auth_callback(request: Request, request_token: str = Query(..., min_length=1)):
        current = settings_getter()
        auth = KiteAuthClient(
            api_key=current.kite_api_key,
            api_secret=current.kite_api_secret,
            redirect_url=current.kite_redirect_url,
            allow_mock_auth=current.allow_mock_auth,
        )
        try:
            session_payload = await run_in_threadpool(auth.exchange_request_token, request_token)
        except KiteAuthError as exc:
            raise APIAppError(status_code=502, code="KITE_AUTH_FAILED", message=str(exc)) from exc

        ttl = seconds_until_next_kite_flush()
        persisted = await run_in_threadpool(
            redis_store.set_encrypted_json,
            "kite:session:active",
            session_payload,
            enc_key=current.kite_session_enc_key,
            ttl_seconds=ttl,
        )
        request.app.state.kite_session = public_session_summary(session_payload, persisted=persisted)
        return APIResponse(
            success=True,
            data=public_session_summary(session_payload, persisted=persisted),
            meta=_meta(request),
            error=None,
        )

    @router.get("/markets/{symbol}", response_model=APIResponse[Dict[str, Any]])
    def v1_get_market(request: Request, symbol: str):
        state = service.get_state(symbol.upper())
        if state is None:
            raise APIAppError(status_code=404, code="MARKET_NOT_FOUND", message=f"Market state not found for {symbol.upper()}")
        return APIResponse(success=True, data=state.model_dump(mode="json"), meta=_meta(request), error=None)

    @router.get("/status/data", response_model=APIResponse[Dict[str, Any]])
    async def v1_status_data(request: Request):
        snap = service.snapshot()
        redis_ok = await run_in_threadpool(redis_store.ping)
        pg_ok = await run_in_threadpool(_check_pg)
        states = service.all_states()
        return APIResponse(
            success=True,
            data={
                "instruments": len(states),
                "fresh": snap["fresh"],
                "stale": snap["stale"],
                "disconnected": snap["disconnected"],
                "ephemeral_ticks": service.ephemeral_tick_count(),
                "redis": redis_ok,
                "postgres": pg_ok,
            },
            meta=_meta(request),
            error=None,
        )

    @router.get("/instruments", response_model=APIResponse[Dict[str, Any]])
    def v1_instruments(request: Request):
        symbols = sorted(service.all_states().keys())
        return APIResponse(
            success=True,
            data={"symbols": symbols, "configured": settings_getter().instruments},
            meta=_meta(request),
            error=None,
        )

    @router.get("/candles/{symbol}", response_model=APIResponse[List[Dict[str, Any]]])
    async def v1_get_candles(
        request: Request,
        symbol: str,
        timeframe: str = "5m",
        start: Optional[datetime] = None,
        end: Optional[datetime] = None,
        limit: int = Query(default=200, ge=1, le=1000),
        cursor: Optional[str] = None,
        include_forming: bool = False,
        price_basis: Literal["RAW", "ADJUSTED"] = "ADJUSTED",
    ):
        if timeframe not in {"1m", "5m", "15m"}:
            raise APIAppError(status_code=400, code="UNSUPPORTED_TIMEFRAME", message="Unsupported timeframe")

        start_dt = ensure_utc(start) if start is not None else datetime(2020, 1, 1, tzinfo=timezone.utc)
        end_dt = ensure_utc(end) if end is not None else datetime.now(timezone.utc)
        if start is not None and end is not None and start_dt > end_dt:
            raise APIAppError(
                status_code=400,
                code="INVALID_TIME_RANGE",
                message="start timestamp must be <= end timestamp",
            )
        cursor_dt: datetime | None = None
        if cursor is not None:
            try:
                cursor_dt = ensure_utc(cursor)
            except ValueError as exc:
                raise APIAppError(status_code=400, code="INVALID_CURSOR", message="Invalid ISO-8601 cursor timestamp") from exc

        mem_candles = service.get_candles(
            symbol.upper(),
            timeframe,
            start_dt,
            end_dt,
            include_forming=include_forming,
            price_basis=price_basis,
        )
        if mem_candles:
            if cursor_dt is not None:
                mem_candles = [c for c in mem_candles if c.ts > cursor_dt]
            has_more = len(mem_candles) > limit
            page = mem_candles[:limit]
            next_cursor = page[-1].ts.isoformat().replace("+00:00", "Z") if has_more and page else None
            return APIResponse(
                success=True,
                data=[c.model_dump(mode="json") for c in page],
                meta=_meta(request, next_cursor=next_cursor, has_more=has_more),
                error=None,
            )

        # Fallback read-through from Postgres when in-memory buffer has no bars
        try:
            pg_candles, next_cursor, has_more = await run_in_threadpool(
                harness_store.query_candles,
                symbol=symbol.upper(),
                timeframe=timeframe,
                start=start_dt,
                end=end_dt,
                limit=limit,
                cursor=cursor_dt,
                price_basis=price_basis,
            )
        except Exception:
            pg_candles, next_cursor, has_more = [], None, False

        return APIResponse(
            success=True,
            data=[c.model_dump(mode="json") for c in pg_candles],
            meta=_meta(request, next_cursor=next_cursor, has_more=has_more),
            error=None,
        )

    @router.post(
        "/ticks",
        status_code=status.HTTP_202_ACCEPTED,
        dependencies=[Depends(write_guard)],
        response_model=APIResponse[Dict[str, Any]],
    )
    async def v1_ingest_tick(request: Request, tick: TickIngest):
        state, forming, closed = service.ingest_tick_with_bars(tick)
        await run_in_threadpool(redis_store.set_state, f"market:{state.symbol}", state.model_dump(mode="json"), ttl_seconds=300)
        to_persist = closed or forming
        if harness_store._pool is not None and to_persist:
            await run_in_threadpool(harness_store.save_candles_bulk, to_persist)
        else:
            for candle in to_persist:
                await run_in_threadpool(candle_store.save_candle, candle)
        return APIResponse(
            success=True,
            data={"status": "accepted", "symbol": state.symbol, "ltp": state.ltp},
            meta=_meta(request),
            error=None,
        )

    return router
