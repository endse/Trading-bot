from __future__ import annotations

import hashlib
import heapq
import math
import random
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_FLOOR, ROUND_HALF_UP
from typing import Dict, List, Literal, Mapping, Protocol, Tuple
from uuid import NAMESPACE_OID, UUID, uuid5

from app.harness.clock import Clock
from app.harness.events import (
    ApprovedOrder,
    BrokerAccountSnapshot,
    BrokerAck,
    DecimalCandle,
    FillEvent,
    MarketEvent,
    OrderUpdate,
)
from app.models import Tick
from app.sim.costs import ZerodhaNSECostModel
from app.sim.tick_size import PriceLike, quantize_price, resolve_tick_size, to_decimal
from app.time_utils import ensure_utc

LatencyProfile = Literal["RETAIL_MUMBAI_DEFAULT", "FAST_COLOCATED_PROXY", "STRESS_VOLATILE", "FIXED"]
BPS_SCALE = Decimal("10000")
PAISE = Decimal("0.01")


def _r2(val: Decimal) -> Decimal:
    return val.quantize(PAISE, rounding=ROUND_HALF_UP)


def _seeded_rng(run_id: UUID, seed: int) -> random.Random:
    digest = hashlib.sha256(f"{run_id}:{seed}".encode("utf-8")).digest()
    return random.Random(int.from_bytes(digest[:8], "big"))


class ExecutionBroker(Protocol):
    def submit(self, order: ApprovedOrder) -> BrokerAck: ...
    def cancel(self, broker_order_id: str) -> BrokerAck: ...
    def modify(self, broker_order_id: str, new_price: Decimal, new_qty: int) -> BrokerAck: ...
    def on_market_event(self, event: MarketEvent) -> list[OrderUpdate | FillEvent]: ...
    def reconcile(self) -> BrokerAccountSnapshot: ...


@dataclass(order=True)
class _QueuedAction:
    effective_ts: datetime
    seq_id: int
    kind: Literal["SUBMIT", "CANCEL", "MODIFY"] = field(compare=False)
    broker_order_id: str = field(compare=False)
    payload: dict = field(compare=False, default_factory=dict)


class PendingActionQueue:
    """Min-heap latency and cancel-race queue keyed by (effective_ts, seq_id)."""

    def __init__(self) -> None:
        self._heap: List[_QueuedAction] = []
        self._seq: int = 0

    def push(
        self,
        *,
        effective_ts: datetime,
        kind: Literal["SUBMIT", "CANCEL", "MODIFY"],
        broker_order_id: str,
        payload: dict | None = None,
    ) -> _QueuedAction:
        self._seq += 1
        item = _QueuedAction(
            effective_ts=ensure_utc(effective_ts),
            seq_id=self._seq,
            kind=kind,
            broker_order_id=broker_order_id,
            payload=dict(payload or {}),
        )
        heapq.heappush(self._heap, item)
        return item

    def pop_due(self, now_ts: datetime) -> List[_QueuedAction]:
        due_ts = ensure_utc(now_ts)
        due: List[_QueuedAction] = []
        while self._heap and self._heap[0].effective_ts <= due_ts:
            due.append(heapq.heappop(self._heap))
        return due

    def __len__(self) -> int:
        return len(self._heap)


@dataclass
class _SimOrder:
    broker_order_id: str
    order: ApprovedOrder
    status: Literal["PENDING_LATENCY", "OPEN", "PARTIAL", "CANCEL_PENDING", "FILLED", "CANCELLED", "REJECTED"]
    active_ts: datetime | None = None
    limit_price: Decimal = Decimal("0")
    trigger_price: Decimal | None = None
    qty: int = 0
    filled_qty: int = 0
    notional_filled: Decimal = Decimal("0")
    queue_ahead: Decimal | None = None
    prev_level_qty: int = 0
    bracket_stop: Decimal | None = None
    bracket_tp: Decimal | None = None
    bracket_triggered: bool = False
    is_ioc: bool = False
    marketable_on_activate: bool = False

    @property
    def remaining_qty(self) -> int:
        return max(0, self.qty - self.filled_qty)

    @property
    def avg_price(self) -> Decimal:
        if self.filled_qty <= 0:
            return Decimal("0")
        return (self.notional_filled / Decimal(self.filled_qty)).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)


class SimulatedBroker:
    """Dual-mode deterministic NSE execution simulator (Bar-mode + L2 5-level depth + FIFO).

    Implements the ``ExecutionBroker`` protocol with zero same-tick lookahead,
    cancel-race realism via ``PendingActionQueue``, Lower/Upper Circuit Lock refusal,
    price-tiered NSE tick quantization, and exact 2026 Zerodha/NSE transaction costs.
    """

    def __init__(
        self,
        *,
        clock: Clock,
        run_id: UUID,
        portfolio_id: UUID,
        seed: int = 42,
        cost_model: ZerodhaNSECostModel | None = None,
        latency_profile: LatencyProfile = "RETAIL_MUMBAI_DEFAULT",
        fixed_latency_ms: int = 180,
        l2_participation_cap: float = 0.35,
        bar_participation_cap: float = 0.05,
        queue_conservatism: float = 1.0,
        cancel_attrition_credit: float = 0.25,
        l6_impact_k: float = 1.25,
        bar_slip_atr_coeff: float = 0.15,
        default_spread_bps: PriceLike = Decimal("4.0"),
        tick_overrides: Mapping[str, PriceLike] | None = None,
        initial_cash: PriceLike = Decimal("100000.00"),
    ) -> None:
        self.clock = clock
        self.run_id = run_id
        self.portfolio_id = portfolio_id
        self.seed = seed
        self._rng = _seeded_rng(run_id, seed)
        self.cost_model = cost_model or ZerodhaNSECostModel(rounding_mode="exact")
        self.latency_profile: LatencyProfile = latency_profile
        self.fixed_latency_ms = max(0, fixed_latency_ms)
        self.l2_participation_cap = l2_participation_cap
        self.bar_participation_cap = bar_participation_cap
        self.queue_conservatism = Decimal(str(queue_conservatism))
        self.cancel_attrition_credit = Decimal(str(cancel_attrition_credit))
        self.l6_impact_k = l6_impact_k
        self.bar_slip_atr_coeff = bar_slip_atr_coeff
        self.default_spread_bps = to_decimal(default_spread_bps)
        self.tick_overrides = dict(tick_overrides or {})

        self._queue = PendingActionQueue()
        self._orders: Dict[str, _SimOrder] = {}
        self._order_seq = 0
        self._fill_seq = 0
        self._last_tick: Dict[str, Tick] = {}
        self._last_bar: Dict[str, DecimalCandle] = {}
        self._positions: Dict[str, int] = {}
        self._cash: Decimal = _r2(to_decimal(initial_cash))

    def _next_order_id(self) -> str:
        self._order_seq += 1
        return f"SIM-{self._order_seq:06d}"

    def _next_fill_uuid(self) -> UUID:
        self._fill_seq += 1
        return uuid5(NAMESPACE_OID, f"{self.run_id}:{self.portfolio_id}:fill:{self.seed}:{self._fill_seq}")

    def _sample_latency_ms(self) -> int:
        if self.latency_profile == "FIXED":
            return self.fixed_latency_ms
        if self.latency_profile == "FAST_COLOCATED_PROXY":
            return 50
        if self.latency_profile == "STRESS_VOLATILE":
            return 500
        # RETAIL_MUMBAI_DEFAULT: lognormal ~180ms median clamped to [50, 500] ms
        raw = self._rng.lognormvariate(math.log(180.0), 0.35)
        return int(max(50.0, min(500.0, raw)))

    def _effective_ts(self) -> datetime:
        return ensure_utc(self.clock.now()) + timedelta(milliseconds=self._sample_latency_ms())

    def submit(self, order: ApprovedOrder) -> BrokerAck:
        broker_order_id = self._next_order_id()
        now_ts = ensure_utc(self.clock.now())
        eff_ts = self._effective_ts()
        sym = order.intent.symbol.upper()
        tick_size = resolve_tick_size(sym, order.collared_limit_price, tick_overrides=self.tick_overrides)

        q_side: Literal["BUY", "SELL", "NEAREST"] = "BUY" if order.intent.side == "BUY" else "SELL"
        quantized_limit = quantize_price(order.collared_limit_price, tick_size=tick_size, side=q_side)
        quantized_trigger = (
            quantize_price(order.trigger_price, tick_size=tick_size, side="NEAREST")
            if order.trigger_price is not None
            else None
        )

        sim_order = _SimOrder(
            broker_order_id=broker_order_id,
            order=order,
            status="PENDING_LATENCY",
            limit_price=quantized_limit,
            trigger_price=quantized_trigger,
            qty=order.approved_qty,
            bracket_stop=order.stop_loss_price,
            bracket_tp=order.intent.take_profit_price,
            is_ioc=(order.intent.tif == "IOC"),
            marketable_on_activate=(order.intent.order_type == "MARKET_COLLAR"),
        )
        self._orders[broker_order_id] = sim_order
        self._queue.push(effective_ts=eff_ts, kind="SUBMIT", broker_order_id=broker_order_id)
        return BrokerAck(
            broker_order_id=broker_order_id,
            order_id=order.order_id,
            accepted=True,
            status="PENDING_LATENCY",
            ack_ts=now_ts,
        )

    def cancel(self, broker_order_id: str) -> BrokerAck:
        now_ts = ensure_utc(self.clock.now())
        sim = self._orders.get(broker_order_id)
        if sim is None:
            return BrokerAck(
                broker_order_id=broker_order_id,
                order_id=uuid5(NAMESPACE_OID, broker_order_id),
                accepted=False,
                status="REJECTED",
                ack_ts=now_ts,
                reject_reason="Order not found",
            )
        if sim.status in {"FILLED", "CANCELLED", "REJECTED"}:
            return BrokerAck(
                broker_order_id=broker_order_id,
                order_id=sim.order.order_id,
                accepted=False,
                status="CANCELLED" if sim.status == "CANCELLED" else "REJECTED",
                ack_ts=now_ts,
                reject_reason=f"Order already terminal ({sim.status})",
            )
        sim.status = "CANCEL_PENDING"
        eff_ts = self._effective_ts()
        self._queue.push(effective_ts=eff_ts, kind="CANCEL", broker_order_id=broker_order_id)
        return BrokerAck(
            broker_order_id=broker_order_id,
            order_id=sim.order.order_id,
            accepted=True,
            status="CANCEL_PENDING",
            ack_ts=now_ts,
        )

    def modify(self, broker_order_id: str, new_price: Decimal, new_qty: int) -> BrokerAck:
        now_ts = ensure_utc(self.clock.now())
        sim = self._orders.get(broker_order_id)
        if sim is None or sim.status in {"FILLED", "CANCELLED", "REJECTED"}:
            oid = sim.order.order_id if sim is not None else uuid5(NAMESPACE_OID, broker_order_id)
            return BrokerAck(
                broker_order_id=broker_order_id,
                order_id=oid,
                accepted=False,
                status="REJECTED",
                ack_ts=now_ts,
                reject_reason="Order not modifiable",
            )
        if new_qty <= sim.filled_qty:
            return BrokerAck(
                broker_order_id=broker_order_id,
                order_id=sim.order.order_id,
                accepted=False,
                status="REJECTED",
                ack_ts=now_ts,
                reject_reason="new_qty must exceed already filled_qty",
            )
        eff_ts = self._effective_ts()
        self._queue.push(
            effective_ts=eff_ts,
            kind="MODIFY",
            broker_order_id=broker_order_id,
            payload={"new_price": to_decimal(new_price), "new_qty": new_qty},
        )
        return BrokerAck(
            broker_order_id=broker_order_id,
            order_id=sim.order.order_id,
            accepted=True,
            status="PENDING_LATENCY",
            ack_ts=now_ts,
        )

    def _emit_fill(
        self,
        sim: _SimOrder,
        *,
        fill_qty: int,
        fill_price: Decimal,
        ref_mid: Decimal,
        ts: datetime,
    ) -> FillEvent:
        sym = sim.order.intent.symbol.upper()
        product = sim.order.intent.product
        side = sim.order.intent.side
        fees = self.cost_model.estimate_leg(sym, product, side, fill_qty, fill_price)
        total_fee = fees["total"]

        if ref_mid > 0:
            sign = Decimal("1") if side == "BUY" else Decimal("-1")
            slip_bps = (((fill_price - ref_mid) * sign / ref_mid) * BPS_SCALE).quantize(PAISE, rounding=ROUND_HALF_UP)
        else:
            slip_bps = Decimal("0.00")

        sim.filled_qty += fill_qty
        sim.notional_filled += fill_price * Decimal(fill_qty)
        sim.status = "FILLED" if sim.filled_qty >= sim.qty else "PARTIAL"

        # Keep broker-side mirror of net qty & cash for reconcile()
        signed_qty = fill_qty if side == "BUY" else -fill_qty
        self._positions[sym] = self._positions.get(sym, 0) + signed_qty
        if self._positions[sym] == 0:
            self._positions.pop(sym, None)
        if side == "BUY":
            self._cash = _r2(self._cash - (fill_price * Decimal(fill_qty) + total_fee))
        else:
            self._cash = _r2(self._cash + (fill_price * Decimal(fill_qty) - total_fee))

        fid = self._next_fill_uuid()
        return FillEvent(
            fill_id=fid,
            order_id=sim.order.order_id,
            broker_order_id=sim.broker_order_id,
            broker_trade_id=f"TRD-{self._fill_seq:06d}",
            run_id=self.run_id,
            portfolio_id=self.portfolio_id,
            genome_id=sim.order.intent.genome_id,
            bot_id=sim.order.intent.bot_id,
            symbol=sym,
            product=product,
            side=side,
            qty=fill_qty,
            fill_price=fill_price,
            ref_mid_price=ref_mid,
            slippage_bps=slip_bps,
            fees_breakdown={k: v for k, v in fees.items() if k != "total"},
            total_fee=total_fee,
            ts=ts,
        )

    def _make_update(self, sim: _SimOrder, ts: datetime, reason: str | None = None) -> OrderUpdate:
        status: Literal["OPEN", "PARTIAL", "CANCEL_PENDING", "FILLED", "CANCELLED", "REJECTED"]
        if sim.status == "PENDING_LATENCY":
            status = "OPEN"
        else:
            status = sim.status  # type: ignore[assignment]
        return OrderUpdate(
            broker_order_id=sim.broker_order_id,
            order_id=sim.order.order_id,
            status=status,
            filled_qty=sim.filled_qty,
            remaining_qty=sim.remaining_qty,
            avg_price=sim.avg_price,
            ts=ts,
            reject_reason=reason,
        )

    def _is_lower_circuit_tick(self, tick: Tick) -> bool:
        if tick.lower_circuit is not None and tick.ltp <= tick.lower_circuit:
            return True
        bids = tick.depth.get("bids") or []
        if tick.depth and len(bids) == 0 and (tick.bid is None or tick.bid <= 0.0):
            return True
        return False

    def _is_upper_circuit_tick(self, tick: Tick) -> bool:
        if tick.upper_circuit is not None and tick.ltp >= tick.upper_circuit:
            return True
        asks = tick.depth.get("asks") or []
        if tick.depth and len(asks) == 0 and (tick.ask is None or tick.ask <= 0.0):
            return True
        return False

    def _process_due_actions(self, event_ts: datetime) -> List[OrderUpdate]:
        updates: List[OrderUpdate] = []
        for action in self._queue.pop_due(event_ts):
            sim = self._orders.get(action.broker_order_id)
            if sim is None or sim.status in {"FILLED", "CANCELLED", "REJECTED"}:
                continue

            if action.kind == "SUBMIT":
                sim.status = "OPEN"
                sim.active_ts = action.effective_ts
                # Initialize passive FIFO queue placement if tick book is already available
                sym = sim.order.intent.symbol.upper()
                last_tick = self._last_tick.get(sym)
                if last_tick is not None and sim.order.intent.order_type == "LIMIT":
                    self._init_fifo_queue(sim, last_tick)
                updates.append(self._make_update(sim, event_ts))
            elif action.kind == "CANCEL":
                sim.status = "CANCELLED"
                updates.append(self._make_update(sim, event_ts, reason="Cancelled"))
            elif action.kind == "MODIFY":
                sym = sim.order.intent.symbol.upper()
                tick_sz = resolve_tick_size(sym, action.payload["new_price"], tick_overrides=self.tick_overrides)
                side: Literal["BUY", "SELL"] = sim.order.intent.side
                sim.limit_price = quantize_price(action.payload["new_price"], tick_size=tick_sz, side=side)
                sim.qty = int(action.payload["new_qty"])
                sim.queue_ahead = None
                updates.append(self._make_update(sim, event_ts))
        return updates

    def _init_fifo_queue(self, sim: _SimOrder, tick: Tick) -> None:
        side = sim.order.intent.side
        bid = to_decimal(tick.bid) if tick.bid is not None else Decimal("0")
        ask = to_decimal(tick.ask) if tick.ask is not None else Decimal("0")
        if side == "BUY" and bid > 0 and ask > 0 and bid < sim.limit_price < ask:
            sim.queue_ahead = Decimal("0")
            sim.prev_level_qty = 0
            return
        if side == "SELL" and bid > 0 and ask > 0 and bid < sim.limit_price < ask:
            sim.queue_ahead = Decimal("0")
            sim.prev_level_qty = 0
            return
        book_side = "bids" if side == "BUY" else "asks"
        displayed = 0
        for px, qty in tick.depth.get(book_side, []):
            if to_decimal(px) == sim.limit_price:
                displayed = int(qty)
                break
        sim.queue_ahead = Decimal(displayed) * self.queue_conservatism
        sim.prev_level_qty = displayed

    def _match_tick_l2(self, sim: _SimOrder, tick: Tick, event_ts: datetime) -> List[OrderUpdate | FillEvent]:
        events: List[OrderUpdate | FillEvent] = []
        if sim.remaining_qty <= 0 or sim.status in {"PENDING_LATENCY", "FILLED", "CANCELLED", "REJECTED"}:
            return events
        # Strict zero same-tick lookahead: order only participates once active_ts <= event_ts
        if sim.active_ts is None or sim.active_ts > event_ts:
            return events

        side = sim.order.intent.side
        sym = sim.order.intent.symbol.upper()
        ltp = to_decimal(tick.ltp)
        bid = to_decimal(tick.bid) if tick.bid is not None else Decimal("0")
        ask = to_decimal(tick.ask) if tick.ask is not None else Decimal("0")
        ref_mid = (bid + ask) / Decimal("2") if (bid > 0 and ask > 0) else ltp
        tick_sz = resolve_tick_size(sym, ltp if ltp > 0 else sim.limit_price, tick_overrides=self.tick_overrides)

        # Circuit-lock refusal (doc 04 §5.7): LC blocks SELL fills; UC blocks BUY fills.
        if side == "SELL" and self._is_lower_circuit_tick(tick):
            return events
        if side == "BUY" and self._is_upper_circuit_tick(tick):
            return events

        # Trigger check for SL_LMT orders
        if sim.order.intent.order_type == "SL_LMT" and sim.trigger_price is not None and not sim.bracket_triggered:
            if (side == "SELL" and ltp <= sim.trigger_price) or (side == "BUY" and ltp >= sim.trigger_price):
                sim.bracket_triggered = True
            else:
                return events

        book_levels_raw = tick.depth.get("asks" if side == "BUY" else "bids") or []
        book_levels: List[Tuple[Decimal, int]] = [
            (to_decimal(px), int(qty)) for px, qty in book_levels_raw[:5] if to_decimal(px) > 0 and int(qty) > 0
        ]

        # Check whether the order is marketable (crosses opposite book or MARKET_COLLAR)
        best_opp = book_levels[0][0] if book_levels else (ask if side == "BUY" else bid)
        crosses = (
            sim.marketable_on_activate
            or (side == "BUY" and best_opp > 0 and best_opp <= sim.limit_price)
            or (side == "SELL" and best_opp > 0 and best_opp >= sim.limit_price)
        )

        if crosses and (book_levels or sim.marketable_on_activate):
            for lvl_px, lvl_qty in book_levels:
                if sim.remaining_qty <= 0:
                    break
                if side == "BUY" and lvl_px > sim.limit_price:
                    break
                if side == "SELL" and lvl_px < sim.limit_price:
                    break
                cap_qty = int(math.floor(lvl_qty * self.l2_participation_cap))
                if cap_qty <= 0:
                    continue
                take = min(sim.remaining_qty, cap_qty)
                fill = self._emit_fill(sim, fill_qty=take, fill_price=lvl_px, ref_mid=ref_mid, ts=event_ts)
                events.append(fill)
                events.append(self._make_update(sim, event_ts))

            # Synthetic Level-6+ impact curve for unfilled MARKET_COLLAR remainder
            if sim.remaining_qty > 0 and sim.marketable_on_activate and book_levels:
                p_l5 = book_levels[-1][0]
                avg_q = sum(q for _, q in book_levels) / max(1, len(book_levels))
                impact_steps = self.l6_impact_k * math.sqrt(sim.remaining_qty / max(1.0, avg_q))
                raw_impact = max(tick_sz, tick_sz * Decimal(str(round(impact_steps, 4))))
                p_l6 = p_l5 + raw_impact if side == "BUY" else p_l5 - raw_impact
                # Strictly clamp to circuit bounds & collar limit_price
                if side == "BUY":
                    p_l6 = min(p_l6, sim.limit_price)
                    if tick.upper_circuit is not None:
                        p_l6 = min(p_l6, to_decimal(tick.upper_circuit))
                    p_l6 = quantize_price(p_l6, tick_size=tick_sz, side="BUY")
                else:
                    p_l6 = max(p_l6, sim.limit_price)
                    if tick.lower_circuit is not None:
                        p_l6 = max(p_l6, to_decimal(tick.lower_circuit))
                    p_l6 = quantize_price(p_l6, tick_size=tick_sz, side="SELL")
                fill = self._emit_fill(sim, fill_qty=sim.remaining_qty, fill_price=p_l6, ref_mid=ref_mid, ts=event_ts)
                events.append(fill)
                events.append(self._make_update(sim, event_ts))

            if sim.remaining_qty > 0 and sim.is_ioc:
                sim.status = "CANCELLED"
                events.append(self._make_update(sim, event_ts, reason="IOC unfilled remainder cancelled"))
            return events

        # Passive LIMIT FIFO queue matching (trade-through, touch, or book-crossed without trade)
        if sim.queue_ahead is None:
            self._init_fifo_queue(sim, tick)

        vol_delta = tick.volume_delta if tick.volume_delta is not None else 0
        trade_through = (side == "BUY" and ltp < sim.limit_price) or (side == "SELL" and ltp > sim.limit_price)
        touch = ltp == sim.limit_price

        if trade_through:
            fill_qty = min(sim.remaining_qty, max(1, vol_delta))
            fill = self._emit_fill(sim, fill_qty=fill_qty, fill_price=sim.limit_price, ref_mid=ref_mid, ts=event_ts)
            events.append(fill)
            events.append(self._make_update(sim, event_ts))
        elif touch:
            book_side = "bids" if side == "BUY" else "asks"
            curr_lvl_qty = 0
            for px, qty in tick.depth.get(book_side, []):
                if to_decimal(px) == sim.limit_price:
                    curr_lvl_qty = int(qty)
                    break
            cancels = max(0, sim.prev_level_qty - curr_lvl_qty - vol_delta)
            sim.prev_level_qty = curr_lvl_qty
            decrement = Decimal(vol_delta) + self.cancel_attrition_credit * Decimal(cancels)
            sim.queue_ahead = (sim.queue_ahead or Decimal("0")) - decrement
            if sim.queue_ahead <= Decimal("0"):
                excess = max(1, int(abs(sim.queue_ahead))) if vol_delta > 0 else 1
                fill_qty = min(sim.remaining_qty, max(1, min(vol_delta or excess, excess)))
                fill = self._emit_fill(sim, fill_qty=fill_qty, fill_price=sim.limit_price, ref_mid=ref_mid, ts=event_ts)
                events.append(fill)
                events.append(self._make_update(sim, event_ts))
        elif sim.is_ioc and sim.remaining_qty > 0:
            sim.status = "CANCELLED"
            events.append(self._make_update(sim, event_ts, reason="IOC no liquidity at limit"))

        return events

    def _match_bar(self, sim: _SimOrder, bar: DecimalCandle, event_ts: datetime) -> List[OrderUpdate | FillEvent]:
        events: List[OrderUpdate | FillEvent] = []
        if sim.remaining_qty <= 0 or sim.status in {"PENDING_LATENCY", "FILLED", "CANCELLED", "REJECTED"}:
            return events
        # Strict next-bar rule: bar must arrive strictly after activation timestamp
        if sim.active_ts is None or bar.ts <= sim.active_ts:
            return events

        sym = sim.order.intent.symbol.upper()
        side = sim.order.intent.side
        tick_sz = resolve_tick_size(sym, bar.open, tick_overrides=self.tick_overrides)

        # Max fillable volume per bar = 5% of bar volume
        max_bar_qty = max(1, int(Decimal(bar.volume) * Decimal(str(self.bar_participation_cap)).to_integral_value(rounding=ROUND_FLOOR))) if bar.volume >= 20 else (
            max(1, int(math.floor(bar.volume * self.bar_participation_cap))) if bar.volume > 0 else 0
        )
        if bar.volume > 0:
            max_bar_qty = max(1, int(math.floor(bar.volume * self.bar_participation_cap)))
        else:
            return events

        atr_est = max(tick_sz, bar.high - bar.low)
        half_spread = bar.open * (self.default_spread_bps / BPS_SCALE) / Decimal("2")
        vol_impact = Decimal(str(self.bar_slip_atr_coeff)) * atr_est * Decimal(
            str(math.sqrt(min(sim.remaining_qty, max_bar_qty) / max(1, bar.volume)))
        )
        slip = half_spread + vol_impact

        # Pessimistic SL-before-TP tie-break for bracketed orders (or explicit SL/TP inside bar)
        if sim.bracket_stop is not None and sim.bracket_tp is not None and side == "BUY" and sim.filled_qty == 0:
            # Entry fills first at next-bar open if within limit/collar
            pass

        if side == "SELL" and sim.bracket_stop is not None and sim.bracket_tp is not None:
            sl_hit = bar.low <= sim.bracket_stop
            tp_hit = bar.high >= sim.bracket_tp
            if sl_hit and tp_hit:
                raw_px = max(tick_sz, sim.bracket_stop - slip)
                px = quantize_price(raw_px, tick_size=tick_sz, side="BUY")
                take = min(sim.remaining_qty, max_bar_qty)
                events.append(self._emit_fill(sim, fill_qty=take, fill_price=px, ref_mid=bar.open, ts=event_ts))
                events.append(self._make_update(sim, event_ts, reason="SL_BEFORE_TP_TIEBREAK"))
                return events
            if sl_hit:
                px = quantize_price(max(tick_sz, sim.bracket_stop - slip), tick_size=tick_sz, side="BUY")
                take = min(sim.remaining_qty, max_bar_qty)
                events.append(self._emit_fill(sim, fill_qty=take, fill_price=px, ref_mid=bar.open, ts=event_ts))
                events.append(self._make_update(sim, event_ts, reason="STOP_LOSS"))
                return events
            if tp_hit:
                px = quantize_price(sim.bracket_tp, tick_size=tick_sz, side="SELL")
                take = min(sim.remaining_qty, max_bar_qty)
                events.append(self._emit_fill(sim, fill_qty=take, fill_price=px, ref_mid=bar.open, ts=event_ts))
                events.append(self._make_update(sim, event_ts, reason="TAKE_PROFIT"))
                return events

        if sim.order.intent.order_type == "SL_LMT" and sim.trigger_price is not None and not sim.bracket_triggered:
            if (side == "SELL" and bar.low <= sim.trigger_price) or (side == "BUY" and bar.high >= sim.trigger_price):
                sim.bracket_triggered = True
            else:
                return events

        if sim.marketable_on_activate:
            raw_px = bar.open + slip if side == "BUY" else max(tick_sz, bar.open - slip)
            if side == "BUY":
                px = quantize_price(min(raw_px, sim.limit_price), tick_size=tick_sz, side="BUY")
            else:
                px = quantize_price(max(raw_px, sim.limit_price), tick_size=tick_sz, side="SELL")
            take = min(sim.remaining_qty, max_bar_qty)
            events.append(self._emit_fill(sim, fill_qty=take, fill_price=px, ref_mid=bar.open, ts=event_ts))
            events.append(self._make_update(sim, event_ts))
        else:
            touched = (side == "BUY" and bar.low <= sim.limit_price) or (side == "SELL" and bar.high >= sim.limit_price)
            if touched:
                # If bar opens strictly better than limit, fill at open; otherwise limit
                if side == "BUY" and bar.open <= sim.limit_price:
                    fill_px = quantize_price(min(bar.open + slip, sim.limit_price), tick_size=tick_sz, side="BUY")
                elif side == "SELL" and bar.open >= sim.limit_price:
                    fill_px = quantize_price(max(bar.open - slip, sim.limit_price), tick_size=tick_sz, side="SELL")
                else:
                    fill_px = sim.limit_price
                take = min(sim.remaining_qty, max_bar_qty)
                events.append(self._emit_fill(sim, fill_qty=take, fill_price=fill_px, ref_mid=bar.open, ts=event_ts))
                events.append(self._make_update(sim, event_ts))

        if sim.remaining_qty > 0 and sim.is_ioc:
            sim.status = "CANCELLED"
            events.append(self._make_update(sim, event_ts, reason="IOC unfilled remainder cancelled"))
        return events

    def on_market_event(self, event: MarketEvent) -> List[OrderUpdate | FillEvent]:
        event_ts = ensure_utc(event.ts)
        emitted: List[OrderUpdate | FillEvent] = []

        # Order matching on pending-cancel orders runs BEFORE processing delayed cancels due at event_ts
        # only for ticks strictly before cancel effective_ts; actions due <= event_ts pop first when
        # their timestamp precedes the tick. To model cancel-race cleanly:
        # 1) Pop any SUBMIT/MODIFY/CANCEL actions whose effective_ts < event_ts.
        # 2) Match eligible OPEN/PARTIAL/CANCEL_PENDING orders against this event.
        # 3) Pop any remaining actions whose effective_ts == event_ts.
        if event.kind == "TICK" and isinstance(event.payload, Tick):
            tick = event.payload
            sym = tick.symbol.upper()
            # Step 1: pop actions strictly earlier than event_ts
            emitted.extend(self._process_due_actions(event_ts - timedelta(microseconds=1)))
            # Step 2: match resting orders (including CANCEL_PENDING orders whose cancel hasn't landed yet!)
            for sim in list(self._orders.values()):
                if sim.order.intent.symbol.upper() == sym:
                    emitted.extend(self._match_tick_l2(sim, tick, event_ts))
            # Step 3: pop actions due exactly at event_ts (note: newly activated orders won't match this same tick!)
            emitted.extend(self._process_due_actions(event_ts))
            self._last_tick[sym] = tick
            return emitted

        if event.kind == "BAR_CLOSE" and isinstance(event.payload, DecimalCandle):
            bar = event.payload
            sym = bar.symbol.upper()
            emitted.extend(self._process_due_actions(event_ts - timedelta(microseconds=1)))
            for sim in list(self._orders.values()):
                if sim.order.intent.symbol.upper() == sym:
                    emitted.extend(self._match_bar(sim, bar, event_ts))
            emitted.extend(self._process_due_actions(event_ts))
            self._last_bar[sym] = bar
            return emitted

        emitted.extend(self._process_due_actions(event_ts))
        return emitted

    def reconcile(self) -> BrokerAccountSnapshot:
        open_ids = tuple(
            oid
            for oid, sim in self._orders.items()
            if sim.status in {"PENDING_LATENCY", "OPEN", "PARTIAL", "CANCEL_PENDING"}
        )
        return BrokerAccountSnapshot(
            ts=ensure_utc(self.clock.now()),
            available_cash=self._cash,
            positions=dict(self._positions),
            holdings={},
            open_order_ids=open_ids,
        )
