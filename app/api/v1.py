from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Literal, Optional
from urllib.parse import quote_plus

from fastapi import APIRouter, Depends, Query, Request, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import RedirectResponse, StreamingResponse
from pydantic import BaseModel, Field

from app.api.schemas import APIAppError, APIMeta, APIResponse
from app.config import Settings
from app.kite_auth import KiteAuthClient, KiteAuthError, public_session_summary
from app.models import TickIngest
from app.service import MarketDataService
from app.storage import PostgresCandleStore, PostgresHarnessStore, RedisStateStore
from app.time_utils import ensure_utc, seconds_until_next_kite_flush


class KillSwitchRequest(BaseModel):
    action: Literal["ACTIVATE", "RESET"]
    reason: str = Field(default="Operator action", min_length=1, max_length=200)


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

    def _prefers_html(request: Request) -> bool:
        return (
            "text/html" in request.headers.get("accept", "").lower()
            and request.query_params.get("format") != "json"
        )

    def _resolve_kite_session_details(request: Request, current: Settings) -> Dict[str, Any]:
        enc_key_persistent = not current.kite_session_enc_key_is_ephemeral
        redis_reachable = False
        try:
            redis_reachable = redis_store.ping()
        except Exception:
            redis_reachable = False

        if redis_reachable:
            try:
                stored = redis_store.get_encrypted_json(
                    "kite:session:active",
                    enc_key=current.kite_session_enc_key,
                )
            except Exception:
                request.app.state.kite_session = None
                return {
                    "connected": False,
                    "user_id": None,
                    "mode": None,
                    "login_ts": None,
                    "ttl_seconds": None,
                    "persisted": False,
                    "enc_key_persistent": enc_key_persistent,
                }
            if isinstance(stored, dict) and stored.get("access_token"):
                summary = public_session_summary(stored, persisted=True)
                summary["login_ts"] = stored.get("login_ts")
                request.app.state.kite_session = summary
                return {
                    "connected": True,
                    "user_id": stored.get("user_id"),
                    "mode": stored.get("mode"),
                    "login_ts": stored.get("login_ts"),
                    "ttl_seconds": redis_store.ttl("kite:session:active"),
                    "persisted": True,
                    "enc_key_persistent": enc_key_persistent,
                }
            cached = getattr(request.app.state, "kite_session", None)
            if isinstance(cached, dict) and cached.get("session_persisted"):
                request.app.state.kite_session = None

        cached = getattr(request.app.state, "kite_session", None)
        if isinstance(cached, dict) and cached.get("status") == "session_created":
            return {
                "connected": True,
                "user_id": cached.get("user_id"),
                "mode": cached.get("mode"),
                "login_ts": cached.get("login_ts"),
                "ttl_seconds": None,
                "persisted": bool(cached.get("session_persisted")),
                "enc_key_persistent": enc_key_persistent,
            }
        return {
            "connected": False,
            "user_id": None,
            "mode": None,
            "login_ts": None,
            "ttl_seconds": None,
            "persisted": False,
            "enc_key_persistent": enc_key_persistent,
        }

    def _resolve_kite_session_status(request: Request, current: Settings) -> Dict[str, Any]:
        details = _resolve_kite_session_details(request, current)
        return {
            "connected": details["connected"],
            "user_id": details["user_id"],
            "mode": details["mode"],
        }

    @router.get("/health", response_model=APIResponse[Dict[str, Any]])
    async def v1_health(request: Request):
        current = settings_getter()
        redis_ok = await run_in_threadpool(redis_store.ping)
        pg_ok = await run_in_threadpool(_check_pg)
        pool = harness_store.pool_stats()
        kite_session = await run_in_threadpool(_resolve_kite_session_status, request, current)
        return APIResponse(
            success=True,
            data={
                "status": "ok",
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "app_env": current.app_env,
                "redis": redis_ok,
                "postgres": pg_ok,
                "pool_stats": pool,
                "kite_session": kite_session,
            },
            meta=_meta(request),
            error=None,
        )

    @router.get("/auth/status", response_model=APIResponse[Dict[str, Any]])
    async def v1_auth_status(request: Request):
        current = settings_getter()
        details = await run_in_threadpool(_resolve_kite_session_details, request, current)
        return APIResponse(
            success=True,
            data=details,
            meta=_meta(request),
            error=None,
        )

    @router.get("/auth/login")
    async def v1_auth_login(request: Request, force: bool = Query(default=False)):
        current = settings_getter()
        if not force and _prefers_html(request):
            details = await run_in_threadpool(_resolve_kite_session_details, request, current)
            if details["connected"]:
                user_id = quote_plus(str(details.get("user_id") or ""))
                return RedirectResponse(f"/?kite_auth=connected&user_id={user_id}&reused=1", status_code=303)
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
    async def v1_auth_callback(
        request: Request,
        request_token: Optional[str] = Query(default=None),
        status: Optional[str] = Query(default=None),
    ):
        del status
        if not request_token or not request_token.strip():
            if _prefers_html(request):
                return RedirectResponse("/?kite_auth=error&reason=missing_request_token", status_code=303)
            raise APIAppError(status_code=422, code="MISSING_REQUEST_TOKEN", message="Missing request_token")

        current = settings_getter()
        auth = KiteAuthClient(
            api_key=current.kite_api_key,
            api_secret=current.kite_api_secret,
            redirect_url=current.kite_redirect_url,
            allow_mock_auth=current.allow_mock_auth,
        )
        try:
            session_payload = await run_in_threadpool(auth.exchange_request_token, request_token.strip())
        except KiteAuthError as exc:
            if _prefers_html(request):
                return RedirectResponse("/?kite_auth=error&reason=exchange_failed", status_code=303)
            raise APIAppError(status_code=502, code="KITE_AUTH_FAILED", message=str(exc)) from exc

        ttl = seconds_until_next_kite_flush()
        persisted = await run_in_threadpool(
            redis_store.set_encrypted_json,
            "kite:session:active",
            session_payload,
            enc_key=current.kite_session_enc_key,
            ttl_seconds=ttl,
        )
        summary = public_session_summary(session_payload, persisted=persisted)
        cached_summary = dict(summary)
        cached_summary["login_ts"] = session_payload.get("login_ts")
        request.app.state.kite_session = cached_summary
        if _prefers_html(request):
            user_id = quote_plus(str(summary.get("user_id") or ""))
            return RedirectResponse(f"/?kite_auth=connected&user_id={user_id}", status_code=303)
        return APIResponse(
            success=True,
            data=summary,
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
        pg_candles: List[Any] = []
        if not mem_candles or harness_store._pool is not None:
            try:
                pg_limit = limit if not mem_candles else max(limit, 500)
                pg_candles, pg_next_cursor, pg_has_more = await run_in_threadpool(
                    harness_store.query_candles,
                    symbol=symbol.upper(),
                    timeframe=timeframe,
                    start=start_dt,
                    end=end_dt,
                    limit=pg_limit,
                    cursor=cursor_dt if not mem_candles else None,
                    price_basis=price_basis,
                )
            except Exception:
                pg_candles, pg_next_cursor, pg_has_more = [], None, False
        else:
            pg_next_cursor, pg_has_more = None, False

        if mem_candles:
            merged_by_ts: Dict[datetime, Any] = {ensure_utc(c.ts): c for c in pg_candles}
            for c in mem_candles:
                merged_by_ts[ensure_utc(c.ts)] = c
            merged = [merged_by_ts[ts] for ts in sorted(merged_by_ts.keys())]
            if cursor_dt is not None:
                merged = [c for c in merged if ensure_utc(c.ts) > cursor_dt]
            has_more = len(merged) > limit
            page = merged[:limit]
            next_cursor = page[-1].ts.isoformat().replace("+00:00", "Z") if has_more and page else None
            return APIResponse(
                success=True,
                data=[c.model_dump(mode="json") for c in page],
                meta=_meta(request, next_cursor=next_cursor, has_more=has_more),
                error=None,
            )

        return APIResponse(
            success=True,
            data=[c.model_dump(mode="json") for c in pg_candles],
            meta=_meta(request, next_cursor=pg_next_cursor, has_more=pg_has_more),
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

    @router.get("/kill-switch", response_model=APIResponse[Dict[str, Any]])
    async def v1_get_kill_switch(request: Request):
        raw_flag = await run_in_threadpool(redis_store.get_raw, "harness:killswitch:global")
        state = service.get_kill_switch()
        if raw_flag == "1":
            state["active"] = True
        elif raw_flag == "0" and state.get("updated_at") is None:
            state["active"] = False
        return APIResponse(success=True, data=state, meta=_meta(request), error=None)

    @router.post(
        "/kill-switch",
        dependencies=[Depends(write_guard)],
        response_model=APIResponse[Dict[str, Any]],
    )
    async def v1_post_kill_switch(request: Request, body: KillSwitchRequest):
        if body.action == "ACTIVATE":
            ks = service.activate_kill_switch(body.reason, source="operator")
            await run_in_threadpool(redis_store.set_raw, "harness:killswitch:global", "1")
        else:
            ks = service.reset_kill_switch(body.reason, source="operator")
            await run_in_threadpool(redis_store.set_raw, "harness:killswitch:global", "0")
        await run_in_threadpool(redis_store.set_state, "harness:killswitch:meta", ks)
        return APIResponse(success=True, data=ks, meta=_meta(request), error=None)

    @router.get("/stream")
    async def v1_sse_stream(request: Request, once: bool = False):
        def _format_sse(event_id: int, event_name: str, data: Dict[str, Any]) -> str:
            return f"id: {event_id}\nevent: {event_name}\ndata: {json.dumps(data, default=str)}\n\n"

        async def _event_generator():
            event_id = 1
            raw_flag = await run_in_threadpool(redis_store.get_raw, "harness:killswitch:global")
            ks = service.get_kill_switch()
            if raw_flag == "1":
                ks["active"] = True
            states_dump = {sym: st.model_dump(mode="json") for sym, st in service.all_states().items()}
            kite_session = await run_in_threadpool(_resolve_kite_session_status, request, settings_getter())
            initial_payload = {
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "states": states_dump,
                "kill_switch": ks,
                "ephemeral_ticks": service.ephemeral_tick_count(),
                "kite_session": kite_session,
            }
            yield _format_sse(event_id, "snapshot", initial_payload)
            if once:
                return

            sub_id, queue = service.subscribe_events()
            try:
                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        evt_type, evt_payload = await asyncio.wait_for(queue.get(), timeout=15.0)
                        event_id += 1
                        yield _format_sse(event_id, evt_type, evt_payload)
                    except asyncio.TimeoutError:
                        event_id += 1
                        yield _format_sse(
                            event_id,
                            "heartbeat",
                            {
                                "timestamp": datetime.now(timezone.utc).isoformat(),
                                "ephemeral_ticks": service.ephemeral_tick_count(),
                            },
                        )
            finally:
                service.unsubscribe_events(sub_id)

        return StreamingResponse(
            _event_generator(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    return router
