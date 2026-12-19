from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Literal, Optional

from fastapi import APIRouter, Depends, Query, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from app.api.schemas import APIMeta, APIResponse
from app.risk.kill_switch import KillSwitchController
from app.routes.harness_routes import HarnessManager
from app.service import MarketDataService
from app.sim.session_fsm import SessionFSM


class RiskKillSwitchRequest(BaseModel):
    action: Literal["ACTIVATE", "RESET"]
    reason: str = Field(default="Operator action", min_length=1, max_length=200)


def build_risk_router(
    *,
    manager: HarnessManager,
    kill_switch: KillSwitchController,
    service: MarketDataService,
    write_guard: Any,
) -> APIRouter:
    router = APIRouter(tags=["risk"])
    session_fsm = SessionFSM()

    def _meta(request: Request) -> APIMeta:
        return APIMeta(request_id=getattr(request.state, "request_id", "req_unknown"))

    @router.get("/status", response_model=APIResponse[Dict[str, Any]])
    async def risk_status(request: Request):
        now_utc = datetime.now(timezone.utc)
        session = session_fsm.evaluate(now_utc)
        ks = await run_in_threadpool(kill_switch.status)
        return APIResponse(
            success=True,
            data={
                "timestamp": now_utc.isoformat(),
                "session": session.to_redis_payload(),
                "kill_switch": ks,
                "active_bot_halts": manager.active_bot_halts(),
                "hard_limits": manager.hard_limits.summary(),
            },
            meta=_meta(request),
            error=None,
        )

    @router.get("/events", response_model=APIResponse[List[Dict[str, Any]]])
    def risk_events(
        request: Request,
        run_id: Optional[str] = None,
        severity: Optional[str] = None,
        limit: int = Query(default=100, ge=1, le=500),
    ):
        rows = manager.query_risk_events(run_id=run_id, severity=severity, limit=limit)
        return APIResponse(success=True, data=rows, meta=_meta(request), error=None)

    @router.post("/kill-switch", dependencies=[Depends(write_guard)], response_model=APIResponse[Dict[str, Any]])
    async def risk_kill_switch(request: Request, body: RiskKillSwitchRequest):
        if body.action == "ACTIVATE":
            service.activate_kill_switch(body.reason, source="operator")
            ks = await run_in_threadpool(kill_switch.activate, body.reason, triggered_by="operator")
        else:
            service.reset_kill_switch(body.reason, source="operator")
            ks = await run_in_threadpool(kill_switch.reset, body.reason, triggered_by="operator")
        return APIResponse(success=True, data=ks, meta=_meta(request), error=None)

    return router
