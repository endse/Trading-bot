from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Callable, Dict, List, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from app.api.schemas import APIAppError, APIMeta, APIResponse
from app.config import Settings
from app.execution.broker_kite import (
    LIVE_UNLOCK_REDIS_KEY,
    MAX_LIVE_LEASE_SECONDS,
    evaluate_four_locks,
)
from app.harness.promotion import CanaryRampManager, PromotionProof
from app.risk.kill_switch import KillSwitchController
from app.storage import PostgresHarnessStore, RedisStateStore


class ArmLiveRequest(BaseModel):
    proof_id: str = Field(..., min_length=1)
    capital_cap_inr: float = Field(..., gt=0.0)
    ttl_seconds: int = Field(default=MAX_LIVE_LEASE_SECONDS, ge=60, le=MAX_LIVE_LEASE_SECONDS)
    armed_by: str = Field(default="operator", min_length=1, max_length=64)


class LiveGateManager:
    """Tracks PromotionProofs, CanaryRampManager state, and the Redis 4-lock live lease."""

    def __init__(
        self,
        *,
        settings_getter: Callable[[], Settings],
        redis_store: RedisStateStore,
        kill_switch: KillSwitchController,
        harness_store: PostgresHarnessStore | None = None,
    ) -> None:
        self._settings_getter = settings_getter
        self.redis_store = redis_store
        self.kill_switch = kill_switch
        self.harness_store = harness_store
        self.canary = CanaryRampManager()
        self._proofs: Dict[str, PromotionProof] = {}
        self.last_reconciliation: Optional[Dict[str, Any]] = None

    def store_proof(self, proof: PromotionProof) -> None:
        self._proofs[str(proof.proof_id)] = proof

    def list_proofs(self) -> List[Dict[str, Any]]:
        ordered = sorted(self._proofs.values(), key=lambda p: p.created_at, reverse=True)
        return [p.to_dict() for p in ordered]

    def get_proof(self, proof_id: str) -> Optional[PromotionProof]:
        cached = self._proofs.get(proof_id)
        if cached is not None:
            return cached
        if self.harness_store is None or self.harness_store._pool is None:
            return None
        try:
            row = self.harness_store.get_promotion_proof(proof_id)
        except Exception:
            return None
        if row is None:
            return None
        checks_json = row.get("checks_json") or {}
        checks_map = checks_json.get("checks") if isinstance(checks_json, dict) else {}
        if not isinstance(checks_map, dict):
            checks_map = {}
        metrics_map = checks_json.get("metrics") if isinstance(checks_json, dict) else {}
        if not isinstance(metrics_map, dict):
            metrics_map = {}
        failed = tuple(str(k) for k, ok in checks_map.items() if not ok)
        proof = PromotionProof(
            proof_id=UUID(str(row["proof_id"])),
            genome_id=UUID(str(row["genome_id"])),
            backtest_run_id=UUID(str(row["backtest_run_id"])),
            paper_run_ids=tuple(UUID(str(x)) for x in (row.get("paper_run_ids") or [])),
            passed=bool(row["passed"]),
            checks={str(k): bool(v) for k, v in checks_map.items()},
            failed_checks=failed,
            metrics=dict(metrics_map),
            created_at=row["created_at"],
            expires_at=row["expires_at"],
        )
        self._proofs[str(proof.proof_id)] = proof
        return proof

    def status(self) -> Dict[str, Any]:
        current = self._settings_getter()
        now_utc = datetime.now(timezone.utc)
        lease = self.redis_store.get_state(LIVE_UNLOCK_REDIS_KEY)
        proof_obj = self.get_proof(str(lease.get("proof_id"))) if isinstance(lease, dict) and lease.get("proof_id") else None
        mode = "LIVE" if isinstance(lease, dict) else "SHADOW"
        unlock = evaluate_four_locks(
            settings=current,
            redis_store=self.redis_store,
            mode=mode,
            proof=proof_obj,
            now_utc=now_utc,
        )
        return {
            "live_trading_enabled": bool(current.live_trading_enabled),
            "live_capital_cap_inr": str(current.live_capital_cap_inr),
            "kill_switch": self.kill_switch.status(),
            "unlock": unlock.to_dict(),
            "canary_states": self.canary.all_states(),
            "last_reconciliation": self.last_reconciliation,
            "stored_proofs_count": len(self._proofs),
        }

    def arm(self, req: ArmLiveRequest) -> Dict[str, Any]:
        current = self._settings_getter()
        now_utc = datetime.now(timezone.utc)
        if not current.live_trading_enabled:
            raise APIAppError(
                status_code=403,
                code="LIVE_EXECUTION_LOCKED",
                message="ENV lock closed: LIVE_TRADING_ENABLED is false",
            )
        env_cap = Decimal(str(current.live_capital_cap_inr))
        if env_cap <= Decimal("0"):
            raise APIAppError(
                status_code=403,
                code="LIVE_EXECUTION_LOCKED",
                message="ENV lock closed: LIVE_CAPITAL_CAP_INR must be > 0",
            )
        proof = self.get_proof(req.proof_id)
        if proof is None or not proof.passed or proof.expires_at <= now_utc:
            raise APIAppError(
                status_code=403,
                code="LIVE_EXECUTION_LOCKED",
                message="Valid non-expired passing promotion proof_id required",
            )

        effective_cap = min(Decimal(str(req.capital_cap_inr)), env_cap)
        ttl = min(int(req.ttl_seconds), MAX_LIVE_LEASE_SECONDS)
        expires_at = now_utc + timedelta(seconds=ttl)
        canary_state = self.canary.state_for(proof.genome_id, capital_cap_inr=effective_cap)
        canary_state.capital_cap_inr = effective_cap

        lease_payload = {
            "proof_id": str(proof.proof_id),
            "genome_id": str(proof.genome_id),
            "cap_inr": str(effective_cap),
            "stage": canary_state.current_stage,
            "armed_by": req.armed_by,
            "armed_at": now_utc.isoformat(),
            "expires_at": expires_at.isoformat(),
        }
        persisted = self.redis_store.set_state(LIVE_UNLOCK_REDIS_KEY, lease_payload, ttl_seconds=ttl)
        if not persisted:
            raise APIAppError(
                status_code=503,
                code="REDIS_UNAVAILABLE",
                message="Failed storing time-bounded live lease in Redis",
            )
        return self.status()

    def disarm(self, reason: str = "Operator disarm") -> Dict[str, Any]:
        del reason
        self.redis_store.delete(LIVE_UNLOCK_REDIS_KEY)
        return self.status()


def build_live_router(*, manager: LiveGateManager, write_guard: Any) -> APIRouter:
    router = APIRouter(tags=["live"])

    def _meta(request: Request) -> APIMeta:
        return APIMeta(request_id=getattr(request.state, "request_id", "req_unknown"))

    @router.get("/status", response_model=APIResponse[Dict[str, Any]])
    async def live_status(request: Request):
        data = await run_in_threadpool(manager.status)
        return APIResponse(success=True, data=data, meta=_meta(request), error=None)

    @router.post("/arm", dependencies=[Depends(write_guard)], response_model=APIResponse[Dict[str, Any]])
    async def live_arm(request: Request, body: ArmLiveRequest):
        data = await run_in_threadpool(manager.arm, body)
        return APIResponse(success=True, data=data, meta=_meta(request), error=None)

    @router.post("/disarm", dependencies=[Depends(write_guard)], response_model=APIResponse[Dict[str, Any]])
    async def live_disarm(request: Request):
        data = await run_in_threadpool(manager.disarm, "Operator disarm")
        return APIResponse(success=True, data=data, meta=_meta(request), error=None)

    return router
