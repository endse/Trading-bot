from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Callable, Dict, Mapping
from uuid import NAMESPACE_OID, UUID, uuid5

from app.config import Settings
from app.harness.events import ApprovedOrder, BrokerAccountSnapshot, BrokerAck, FillEvent, MarketEvent, OrderUpdate
from app.harness.promotion import PromotionProof
from app.risk.kill_switch import KillSwitchController
from app.sim.tick_size import to_decimal
from app.storage import RedisStateStore
from app.time_utils import ensure_utc

logger = logging.getLogger(__name__)

LIVE_UNLOCK_REDIS_KEY = "harness:live:unlock"
MAX_LIVE_LEASE_SECONDS = 28800
PAISE = Decimal("0.01")


def _r2(val: Decimal) -> Decimal:
    return val.quantize(PAISE, rounding=ROUND_HALF_UP)


class LiveExecutionLockedError(RuntimeError):
    """Raised whenever KiteLiveBroker is instantiated without all 4 locks open."""

    def __init__(self, missing_locks: tuple[str, ...]) -> None:
        self.missing_locks = missing_locks
        super().__init__(f"Mode 4 KiteLiveBroker locked; missing locks: {', '.join(missing_locks)}")


@dataclass(frozen=True)
class LiveUnlockState:
    all_locks_open: bool
    locks: Dict[str, bool]
    missing_locks: tuple[str, ...]
    effective_capital_cap_inr: Decimal
    lease_expires_at: str | None = None
    proof_id: str | None = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "all_locks_open": self.all_locks_open,
            "locks": dict(self.locks),
            "missing_locks": list(self.missing_locks),
            "effective_capital_cap_inr": str(self.effective_capital_cap_inr),
            "lease_expires_at": self.lease_expires_at,
            "proof_id": self.proof_id,
        }


def evaluate_four_locks(
    *,
    settings: Settings,
    redis_store: RedisStateStore | None,
    mode: str,
    proof: PromotionProof | None,
    requested_cap_inr: Decimal | float | None = None,
    now_utc: datetime | None = None,
) -> LiveUnlockState:
    """Evaluate all 4 independent Mode 4 live-execution locks from docs/05 §5.1."""
    now = ensure_utc(now_utc) if now_utc is not None else datetime.now(timezone.utc)

    # Lock 1: Environment boolean flag (default False)
    lock_env_enabled = bool(settings.live_trading_enabled)

    # Lock 2: Positive server-side capital cap (HTTP requests can only clamp lower)
    env_cap = _r2(to_decimal(settings.live_capital_cap_inr))
    lock_env_cap = env_cap > Decimal("0")
    if lock_env_cap and requested_cap_inr is not None:
        req_cap = _r2(to_decimal(requested_cap_inr))
        effective_cap = max(Decimal("0.00"), min(req_cap, env_cap))
    elif lock_env_cap:
        effective_cap = env_cap
    else:
        effective_cap = Decimal("0.00")

    # Lock 3: Time-bounded Redis lease (<= 8h / 28800s) matching proof & genome
    lock_redis_lease = False
    lease_exp_iso: str | None = None
    lease_proof_id: str | None = None
    if redis_store is not None:
        try:
            lease = redis_store.get_state(LIVE_UNLOCK_REDIS_KEY)
            ttl = redis_store.ttl(LIVE_UNLOCK_REDIS_KEY)
            if isinstance(lease, dict) and ttl is not None and 0 < ttl <= MAX_LIVE_LEASE_SECONDS:
                exp_raw = lease.get("expires_at")
                exp_dt = ensure_utc(exp_raw) if exp_raw else None
                matches_proof = proof is None or (
                    str(lease.get("proof_id")) == str(proof.proof_id)
                    and str(lease.get("genome_id")) == str(proof.genome_id)
                )
                if exp_dt is not None and exp_dt > now and matches_proof:
                    lock_redis_lease = True
                    lease_exp_iso = exp_dt.isoformat()
                    lease_proof_id = str(lease.get("proof_id")) if lease.get("proof_id") else None
        except Exception as exc:
            logger.warning("Failed evaluating Redis live lease: %s", exc)

    # Lock 4: Explicit LIVE mode + non-expired passing PromotionProof
    lock_mode_proof = (
        str(mode).upper() == "LIVE"
        and proof is not None
        and proof.passed is True
        and ensure_utc(proof.expires_at) > now
    )

    locks = {
        "ENV_LIVE_TRADING_ENABLED": lock_env_enabled,
        "ENV_CAPITAL_CAP": lock_env_cap,
        "REDIS_LIVE_UNLOCK_LEASE": lock_redis_lease,
        "MODE_AND_PROMOTION_PROOF": lock_mode_proof,
    }
    missing = tuple(k for k, ok in locks.items() if not ok)
    return LiveUnlockState(
        all_locks_open=(len(missing) == 0),
        locks=locks,
        missing_locks=missing,
        effective_capital_cap_inr=effective_cap,
        lease_expires_at=lease_exp_iso,
        proof_id=lease_proof_id or (str(proof.proof_id) if proof is not None else None),
    )


@dataclass(frozen=True)
class ReconciliationResult:
    ok: bool
    in_grace_window: bool
    hard_halt_required: bool
    qty_mismatches: Dict[str, Dict[str, int]] = field(default_factory=dict)
    cash_drift_inr: Decimal = Decimal("0.00")
    reason: str = "OK"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ok": self.ok,
            "in_grace_window": self.in_grace_window,
            "hard_halt_required": self.hard_halt_required,
            "qty_mismatches": dict(self.qty_mismatches),
            "cash_drift_inr": str(self.cash_drift_inr),
            "reason": self.reason,
        }


class BrokerMarginMirror:
    """Tracks Zerodha intraday margin balance separately from 1x PortfolioLedger.

    Avoids false-positive HARD_HALT on Trade #1 caused by Zerodha blocking ~20% MIS
    margin (not 100% cash) and settling statutory fees in EOD clearing rather than
    intraday ``live_balance``. Merges overnight ``holdings`` for CNC verification.
    """

    def __init__(
        self,
        *,
        starting_broker_balance: Decimal,
        mis_margin_ratio: Decimal = Decimal("0.20"),
    ) -> None:
        self.expected_kite_balance: Decimal = _r2(to_decimal(starting_broker_balance))
        self.mis_margin_ratio: Decimal = to_decimal(mis_margin_ratio)
        self.expected_positions: Dict[str, int] = {}
        self.expected_holdings: Dict[str, int] = {}
        self._mis_avg_entry: Dict[str, Decimal] = {}
        self._mis_blocked_margin: Dict[str, Decimal] = {}

    def on_fill(self, fill: FillEvent) -> None:
        sym = fill.symbol.upper()
        notional = fill.fill_price * Decimal(fill.qty)

        if fill.product == "CNC":
            if fill.side == "BUY":
                self.expected_holdings[sym] = self.expected_holdings.get(sym, 0) + fill.qty
                self.expected_kite_balance = _r2(self.expected_kite_balance - notional)
            else:
                rem = self.expected_holdings.get(sym, 0) - fill.qty
                if rem <= 0:
                    self.expected_holdings.pop(sym, None)
                else:
                    self.expected_holdings[sym] = rem
                self.expected_kite_balance = _r2(self.expected_kite_balance + notional)
            return

        # MIS intraday margin mirror (no unbilled EOD statutory charges deducted intraday)
        prev_qty = self.expected_positions.get(sym, 0)
        if fill.side == "BUY":
            new_qty = prev_qty + fill.qty
            prev_avg = self._mis_avg_entry.get(sym, fill.fill_price)
            new_avg = ((prev_avg * Decimal(prev_qty)) + notional) / Decimal(new_qty) if new_qty > 0 else fill.fill_price
            self.expected_positions[sym] = new_qty
            self._mis_avg_entry[sym] = new_avg
            margin_block = _r2(notional * self.mis_margin_ratio)
            self._mis_blocked_margin[sym] = _r2(self._mis_blocked_margin.get(sym, Decimal("0")) + margin_block)
            self.expected_kite_balance = _r2(self.expected_kite_balance - margin_block)
        else:
            avg_entry = self._mis_avg_entry.get(sym, fill.fill_price)
            released_margin = _r2(Decimal(fill.qty) * avg_entry * self.mis_margin_ratio)
            realized_gross = _r2((fill.fill_price - avg_entry) * Decimal(fill.qty))
            self.expected_kite_balance = _r2(self.expected_kite_balance + released_margin + realized_gross)
            rem = prev_qty - fill.qty
            if rem <= 0:
                self.expected_positions.pop(sym, None)
                self._mis_avg_entry.pop(sym, None)
                self._mis_blocked_margin.pop(sym, None)
            else:
                self.expected_positions[sym] = rem
                self._mis_blocked_margin[sym] = _r2(max(Decimal("0"), self._mis_blocked_margin.get(sym, Decimal("0")) - released_margin))

    def _merged_expected_qty(self) -> Dict[str, int]:
        merged: Dict[str, int] = {}
        for sym in set(self.expected_positions.keys()) | set(self.expected_holdings.keys()):
            qty = self.expected_positions.get(sym, 0) + self.expected_holdings.get(sym, 0)
            if qty != 0:
                merged[sym] = qty
        return merged

    def reconcile_against_broker(
        self,
        snapshot: BrokerAccountSnapshot,
        *,
        now_utc: datetime | None = None,
        grace_seconds: float = 5.0,
        cash_tolerance_inr: Decimal = Decimal("50.00"),
        in_flight_order_ages_sec: Mapping[str, float] | None = None,
        trades_replay_fn: Callable[[], None] | None = None,
    ) -> ReconciliationResult:
        del now_utc
        # Honor grace window while orders are still in flight (< 5s)
        ages = in_flight_order_ages_sec or {}
        if any(age < grace_seconds for age in ages.values()):
            if trades_replay_fn is not None:
                trades_replay_fn()
            return ReconciliationResult(
                ok=True,
                in_grace_window=True,
                hard_halt_required=False,
                reason="In-flight orders within grace window",
            )

        expected = self._merged_expected_qty()
        actual: Dict[str, int] = {}
        for sym in set(snapshot.positions.keys()) | set(snapshot.holdings.keys()):
            qty = int(snapshot.positions.get(sym, 0)) + int(snapshot.holdings.get(sym, 0))
            if qty != 0:
                actual[sym.upper()] = qty

        qty_mismatches: Dict[str, Dict[str, int]] = {}
        for sym in sorted(set(expected.keys()) | set(actual.keys())):
            exp_q = expected.get(sym, 0)
            act_q = actual.get(sym, 0)
            if exp_q != act_q:
                qty_mismatches[sym] = {"expected": exp_q, "actual": act_q}

        cash_drift = _r2(abs(self.expected_kite_balance - to_decimal(snapshot.available_cash)))
        cash_bad = cash_drift > _r2(to_decimal(cash_tolerance_inr))

        if qty_mismatches or cash_bad:
            parts = []
            if qty_mismatches:
                parts.append(f"qty_mismatch={qty_mismatches}")
            if cash_bad:
                parts.append(f"cash_drift_inr={cash_drift} > {cash_tolerance_inr}")
            return ReconciliationResult(
                ok=False,
                in_grace_window=False,
                hard_halt_required=True,
                qty_mismatches=qty_mismatches,
                cash_drift_inr=cash_drift,
                reason="; ".join(parts),
            )
        return ReconciliationResult(
            ok=True,
            in_grace_window=False,
            hard_halt_required=False,
            qty_mismatches={},
            cash_drift_inr=cash_drift,
            reason="OK",
        )


class KiteLiveBroker:
    """4-lock hard-disabled Zerodha Kite Connect live broker adapter.

    Raises ``LiveExecutionLockedError`` on instantiation unless ALL 4 independent locks
    evaluate True simultaneously. Enforces synchronous kill-switch checks, collared
    LIMIT/SL_LMT/MARKET_COLLAR-only order routing, and Dual-View reconciliation.
    """

    def __init__(
        self,
        *,
        settings: Settings,
        redis_store: RedisStateStore | None,
        kill_switch: KillSwitchController,
        mode: str,
        proof: PromotionProof | None,
        kite_client: Any,
        margin_mirror: BrokerMarginMirror,
        requested_cap_inr: Decimal | float | None = None,
        now_utc: datetime | None = None,
    ) -> None:
        unlock = evaluate_four_locks(
            settings=settings,
            redis_store=redis_store,
            mode=mode,
            proof=proof,
            requested_cap_inr=requested_cap_inr,
            now_utc=now_utc,
        )
        if not unlock.all_locks_open:
            raise LiveExecutionLockedError(unlock.missing_locks)

        self.unlock_state = unlock
        self.kill_switch = kill_switch
        self.kite = kite_client
        self.margin_mirror = margin_mirror
        self.last_reconciliation: ReconciliationResult | None = None
        self._submitted_tags: Dict[str, UUID] = {}

    def submit(self, order: ApprovedOrder) -> BrokerAck:
        now = datetime.now(timezone.utc)
        if self.kill_switch.is_active():
            return BrokerAck(
                broker_order_id="",
                order_id=order.order_id,
                accepted=False,
                status="REJECTED",
                ack_ts=now,
                reject_reason="GLOBAL_KILL_SWITCH active",
            )
        if order.intent.order_type not in {"LIMIT", "SL_LMT", "MARKET_COLLAR"}:
            return BrokerAck(
                broker_order_id="",
                order_id=order.order_id,
                accepted=False,
                status="REJECTED",
                ack_ts=now,
                reject_reason=f"Naked order type {order.intent.order_type!r} forbidden",
            )

        # Collared LIMIT / SL_LMT / MARKET_COLLAR -> never emit naked MARKET or SL-M
        kite_order_type = "SL" if order.intent.order_type == "SL_LMT" else "LIMIT"
        kwargs: Dict[str, Any] = {
            "variety": "regular",
            "exchange": "NSE",
            "tradingsymbol": order.intent.symbol.upper(),
            "transaction_type": order.intent.side,
            "quantity": order.approved_qty,
            "product": order.intent.product,
            "order_type": kite_order_type,
            "price": float(order.collared_limit_price),
            "validity": order.intent.tif,
            "tag": order.client_order_tag,
        }
        if order.trigger_price is not None and kite_order_type == "SL":
            kwargs["trigger_price"] = float(order.trigger_price)
        if order.market_protection_pct is not None:
            kwargs["market_protection"] = int(order.market_protection_pct)

        broker_oid = str(self.kite.place_order(**kwargs))
        self._submitted_tags[broker_oid] = order.order_id
        return BrokerAck(
            broker_order_id=broker_oid,
            order_id=order.order_id,
            accepted=True,
            status="OPEN",
            ack_ts=now,
        )

    def cancel(self, broker_order_id: str) -> BrokerAck:
        now = datetime.now(timezone.utc)
        self.kite.cancel_order(variety="regular", order_id=broker_order_id)
        oid = self._submitted_tags.get(broker_order_id, uuid5(NAMESPACE_OID, broker_order_id))
        return BrokerAck(
            broker_order_id=broker_order_id,
            order_id=oid,
            accepted=True,
            status="CANCELLED",
            ack_ts=now,
        )

    def modify(self, broker_order_id: str, new_price: Decimal, new_qty: int) -> BrokerAck:
        now = datetime.now(timezone.utc)
        oid = self._submitted_tags.get(broker_order_id, uuid5(NAMESPACE_OID, broker_order_id))
        if self.kill_switch.is_active():
            return BrokerAck(
                broker_order_id=broker_order_id,
                order_id=oid,
                accepted=False,
                status="REJECTED",
                ack_ts=now,
                reject_reason="GLOBAL_KILL_SWITCH active",
            )
        self.kite.modify_order(
            variety="regular",
            order_id=broker_order_id,
            price=float(new_price),
            quantity=int(new_qty),
        )
        return BrokerAck(
            broker_order_id=broker_order_id,
            order_id=oid,
            accepted=True,
            status="OPEN",
            ack_ts=now,
        )

    def on_market_event(self, event: MarketEvent) -> list[OrderUpdate | FillEvent]:
        del event
        return []

    def reconcile(self) -> BrokerAccountSnapshot:
        pos_data = self.kite.positions()
        net_pos: Dict[str, int] = {}
        for row in (pos_data.get("net") or []):
            qty = int(row.get("quantity") or 0)
            if qty != 0:
                sym = str(row.get("tradingsymbol") or "").upper()
                net_pos[sym] = net_pos.get(sym, 0) + qty

        holdings: Dict[str, int] = {}
        for row in (self.kite.holdings() or []):
            qty = int(row.get("quantity") or 0) + int(row.get("t1_quantity") or 0)
            if qty != 0:
                sym = str(row.get("tradingsymbol") or "").upper()
                holdings[sym] = holdings.get(sym, 0) + qty

        orders = self.kite.orders() or []
        open_ids = tuple(
            str(o.get("order_id"))
            for o in orders
            if str(o.get("status") or "").upper() in {"OPEN", "TRIGGER PENDING", "VALIDATION PENDING"}
        )

        margins = self.kite.margins() or {}
        eq_margin = margins.get("equity") or {}
        avail_cash = to_decimal(eq_margin.get("net") or (eq_margin.get("available") or {}).get("live_balance") or 0)

        return BrokerAccountSnapshot(
            ts=datetime.now(timezone.utc),
            available_cash=_r2(avail_cash),
            positions=net_pos,
            holdings=holdings,
            open_order_ids=open_ids,
        )

    def run_reconciliation_cycle(
        self,
        *,
        now_utc: datetime | None = None,
        in_flight_order_ages_sec: Mapping[str, float] | None = None,
    ) -> ReconciliationResult:
        snap = self.reconcile()
        result = self.margin_mirror.reconcile_against_broker(
            snap,
            now_utc=now_utc,
            in_flight_order_ages_sec=in_flight_order_ages_sec,
        )
        self.last_reconciliation = result
        if result.hard_halt_required:
            self.kill_switch.activate(f"Reconciliation divergence: {result.reason}", triggered_by="dual_view_reconciler", ts=now_utc)
            for oid in snap.open_order_ids:
                try:
                    self.kite.cancel_order(variety="regular", order_id=oid)
                except Exception as exc:
                    logger.warning("Failed cancelling open order %s during recon halt: %s", oid, exc)
        return result
