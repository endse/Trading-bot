from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_UP
from typing import Dict, Literal, Mapping
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from app.harness.events import (
    EquitySnapshot,
    FillEvent,
    PortfolioView,
    PositionState,
    RegimeState,
    RiskStateLiteral,
    RoundTripTradeRecord,
)
from app.sim.costs import ZerodhaNSECostModel
from app.sim.tick_size import PriceLike, to_decimal
from app.time_utils import ensure_utc

IST = ZoneInfo("Asia/Kolkata")
PAISE = Decimal("0.01")


def _r2(val: Decimal) -> Decimal:
    return val.quantize(PAISE, rounding=ROUND_HALF_UP)


@dataclass
class _EntryLot:
    order_id: UUID
    qty: int
    price: Decimal
    fees_breakdown: Dict[str, Decimal]
    opened_ts: datetime
    opened_date_ist: date


class PortfolioLedger:
    """Strict double-entry Decimal ledger enforcing zero-debt and reserve-floor invariants.

    Belt-and-suspenders safeguards:
      - ``cash >= 0`` and ``equity >= 0`` on every state transition.
      - ``reserve_for_order`` enforces ``cash - reserved_cash - cash_needed >= min_cash_reserve_inr``
        (default ``Decimal("500.00")``).
      - ``apply_fill`` prevents net-short flips (``SELL qty <= held qty``) and automatically
        applies ``ZerodhaNSECostModel.reconcile_same_day_cnc`` credits when a CNC buy closes
        on the same IST trading date.
    """

    def __init__(
        self,
        *,
        run_id: UUID,
        portfolio_id: UUID,
        genome_id: UUID,
        bot_id: str,
        initial_cash: PriceLike,
        min_cash_reserve_inr: PriceLike = Decimal("500.00"),
        cost_model: ZerodhaNSECostModel | None = None,
        cppi_floor_ratio: PriceLike = Decimal("0.95"),
        default_regime: RegimeState = "CHOP_FLAT",
    ) -> None:
        cash = _r2(to_decimal(initial_cash))
        reserve_floor = _r2(to_decimal(min_cash_reserve_inr))
        if cash < Decimal("0"):
            raise ValueError(f"initial_cash must be non-negative, got {cash}")
        if reserve_floor < Decimal("0"):
            raise ValueError(f"min_cash_reserve_inr must be non-negative, got {reserve_floor}")

        self.run_id = run_id
        self.portfolio_id = portfolio_id
        self.genome_id = genome_id
        self.bot_id = bot_id
        self.cash: Decimal = cash
        self.initial_cash: Decimal = cash
        self.min_cash_reserve_inr: Decimal = reserve_floor
        self.cost_model = cost_model or ZerodhaNSECostModel(rounding_mode="exact")
        self.cppi_floor_ratio = to_decimal(cppi_floor_ratio)
        self.default_regime: RegimeState = default_regime

        self.reservations: Dict[UUID, Decimal] = {}
        self.positions: Dict[str, PositionState] = {}
        self._entry_lots: Dict[str, list[_EntryLot]] = {}
        self._seen_trade_ids: set[tuple[UUID, str]] = set()
        self.roundtrip_trades: list[RoundTripTradeRecord] = []

        self.day_start_equity: Decimal = cash
        self.hwm: Decimal = cash
        self.cppi_floor: Decimal = _r2(cash * self.cppi_floor_ratio)
        self.realized_pnl_today: Decimal = Decimal("0.00")
        self.trades_today: int = 0
        self.consecutive_losses: int = 0
        self.size_multiplier: Decimal = Decimal("1.0")
        self.risk_state: RiskStateLiteral = "ACTIVE"
        self.cooldown_until: datetime | None = None
        self._bar_idx: int = 0
        self._current_session_date: date | None = None

    @property
    def reserved_cash(self) -> Decimal:
        return _r2(sum(self.reservations.values(), Decimal("0")))

    @property
    def spendable_cash(self) -> Decimal:
        return _r2(self.cash - self.reserved_cash - self.min_cash_reserve_inr)

    def _roll_session_if_needed(self, ts: datetime, equity: Decimal) -> None:
        ist_day = ensure_utc(ts).astimezone(IST).date()
        if self._current_session_date is None:
            self._current_session_date = ist_day
        elif ist_day > self._current_session_date:
            self._current_session_date = ist_day
            self.day_start_equity = equity
            self.realized_pnl_today = Decimal("0.00")
            self.trades_today = 0

    def reserve_for_order(self, order_id: UUID, cash_needed: PriceLike) -> bool:
        needed = _r2(to_decimal(cash_needed))
        if needed <= Decimal("0"):
            return False
        if order_id in self.reservations:
            return False
        remaining_after = self.cash - self.reserved_cash - needed
        if remaining_after < self.min_cash_reserve_inr or remaining_after < Decimal("0"):
            return False
        self.reservations[order_id] = needed
        return True

    def adjust_reservation_on_partial_fill(self, order_id: UUID, fill: FillEvent) -> None:
        if order_id not in self.reservations:
            return
        if fill.side == "BUY":
            consumed = _r2(Decimal(fill.qty) * fill.fill_price + fill.total_fee)
        else:
            consumed = _r2(fill.total_fee)
        remaining = _r2(self.reservations[order_id] - consumed)
        if remaining <= Decimal("0"):
            self.reservations.pop(order_id, None)
        else:
            self.reservations[order_id] = remaining

    def release_reservation(self, order_id: UUID) -> None:
        self.reservations.pop(order_id, None)

    def apply_fill(
        self,
        fill: FillEvent,
        *,
        stop_loss_price: Decimal | None = None,
        take_profit_price: Decimal | None = None,
        regime: RegimeState | None = None,
        exit_reason: str = "SIGNAL",
    ) -> RoundTripTradeRecord | None:
        if fill.broker_trade_id is not None:
            dedup_key = (fill.order_id, fill.broker_trade_id)
            if dedup_key in self._seen_trade_ids:
                return None
            self._seen_trade_ids.add(dedup_key)

        sym = fill.symbol.upper()
        fill_ts = ensure_utc(fill.ts)
        fill_date_ist = fill_ts.astimezone(IST).date()
        self._roll_session_if_needed(fill_ts, self._estimate_equity({}))
        self._bar_idx += 1

        if fill.side == "BUY":
            gross_debit = _r2(Decimal(fill.qty) * fill.fill_price + fill.total_fee)
            self.adjust_reservation_on_partial_fill(fill.order_id, fill)
            new_cash = _r2(self.cash - gross_debit)
            if new_cash < Decimal("0"):
                raise ValueError(
                    f"DEBT_INVARIANT violated on BUY fill: cash={self.cash}, debit={gross_debit}"
                )
            self.cash = new_cash

            existing = self.positions.get(sym)
            if existing is None:
                self.positions[sym] = PositionState(
                    symbol=sym,
                    product=fill.product,
                    qty=fill.qty,
                    avg_entry_price=fill.fill_price,
                    stop_loss_price=stop_loss_price,
                    take_profit_price=take_profit_price,
                    peak_price=fill.fill_price,
                    breakeven_locked=False,
                    opened_ts=fill_ts,
                    opened_bar_idx=self._bar_idx,
                )
            else:
                if existing.product != fill.product:
                    raise ValueError(f"Mixed product position unsupported for {sym}: {existing.product} vs {fill.product}")
                total_qty = existing.qty + fill.qty
                total_cost_basis = existing.avg_entry_price * Decimal(existing.qty) + fill.fill_price * Decimal(fill.qty)
                self.positions[sym] = PositionState(
                    symbol=sym,
                    product=existing.product,
                    qty=total_qty,
                    avg_entry_price=(total_cost_basis / Decimal(total_qty)).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP),
                    stop_loss_price=stop_loss_price if stop_loss_price is not None else existing.stop_loss_price,
                    take_profit_price=take_profit_price if take_profit_price is not None else existing.take_profit_price,
                    peak_price=max(existing.peak_price, fill.fill_price),
                    breakeven_locked=existing.breakeven_locked,
                    opened_ts=existing.opened_ts,
                    opened_bar_idx=existing.opened_bar_idx,
                )

            self._entry_lots.setdefault(sym, []).append(
                _EntryLot(
                    order_id=fill.order_id,
                    qty=fill.qty,
                    price=fill.fill_price,
                    fees_breakdown=dict(fill.fees_breakdown),
                    opened_ts=fill_ts,
                    opened_date_ist=fill_date_ist,
                )
            )
            return None

        # SELL side — long-only cash-equity invariant: never flip net short
        existing = self.positions.get(sym)
        if existing is None or fill.qty > existing.qty:
            held = 0 if existing is None else existing.qty
            raise ValueError(f"Net-short flip blocked for {sym}: sell_qty={fill.qty} > held={held}")

        self.adjust_reservation_on_partial_fill(fill.order_id, fill)
        proceeds = _r2(Decimal(fill.qty) * fill.fill_price - fill.total_fee)
        if self.cash + proceeds < Decimal("0"):
            raise ValueError(f"DEBT_INVARIANT violated on SELL fill: cash={self.cash}, proceeds={proceeds}")
        self.cash = _r2(self.cash + proceeds)

        lots = self._entry_lots.get(sym, [])
        remaining_to_close = fill.qty
        matched_notional = Decimal("0")
        matched_entry_fees = Decimal("0")
        same_day_refund = Decimal("0.00")
        first_entry_order_id = fill.order_id
        first_opened_ts = existing.opened_ts
        any_same_day_cnc = False
        any_overnight_cnc = False

        while remaining_to_close > 0 and lots:
            lot = lots[0]
            take = min(remaining_to_close, lot.qty)
            if first_entry_order_id == fill.order_id:
                first_entry_order_id = lot.order_id
                first_opened_ts = lot.opened_ts

            proportion = Decimal(take) / Decimal(lot.qty)
            matched_notional += Decimal(take) * lot.price
            lot_fee_total = sum(
                (to_decimal(v) for k, v in lot.fees_breakdown.items() if k != "total"),
                Decimal("0"),
            )
            matched_entry_fees += lot_fee_total * proportion

            # Automatic same-day CNC statutory tax reclassification & credit refund
            if fill.product == "CNC" and lot.opened_date_ist == fill_date_ist:
                any_same_day_cnc = True
                scaled_buy_fees = {
                    k: to_decimal(v) * proportion
                    for k, v in lot.fees_breakdown.items()
                    if k != "total"
                }
                rec = self.cost_model.reconcile_same_day_cnc(scaled_buy_fees, take, fill.fill_price)
                same_day_refund += rec["credit_refund"]
            elif fill.product == "CNC":
                any_overnight_cnc = True

            lot.qty -= take
            remaining_to_close -= take
            if lot.qty == 0:
                lots.pop(0)
            else:
                # Scale remaining lot fees proportionally so subsequent partial exits don't double-count
                rem_ratio = Decimal(1) - proportion
                lot.fees_breakdown = {
                    k: to_decimal(v) * rem_ratio for k, v in lot.fees_breakdown.items()
                }

        if same_day_refund > Decimal("0"):
            self.cash = _r2(self.cash + same_day_refund)

        leftover_qty = existing.qty - fill.qty
        if leftover_qty == 0:
            self.positions.pop(sym, None)
            self.release_reservation(fill.order_id)
        else:
            self.positions[sym] = PositionState(
                symbol=existing.symbol,
                product=existing.product,
                qty=leftover_qty,
                avg_entry_price=existing.avg_entry_price,
                stop_loss_price=existing.stop_loss_price,
                take_profit_price=existing.take_profit_price,
                peak_price=existing.peak_price,
                breakeven_locked=existing.breakeven_locked,
                opened_ts=existing.opened_ts,
                opened_bar_idx=existing.opened_bar_idx,
            )

        entry_avg = (matched_notional / Decimal(fill.qty)).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
        gross_pnl = _r2((fill.fill_price - entry_avg) * Decimal(fill.qty))
        total_cost = _r2(matched_entry_fees + fill.total_fee - same_day_refund)
        net_pnl = _r2(gross_pnl - total_cost)

        self.realized_pnl_today = _r2(self.realized_pnl_today + net_pnl)
        self.trades_today += 1
        if net_pnl < Decimal("0"):
            self.consecutive_losses += 1
        else:
            self.consecutive_losses = 0

        if fill.product == "MIS" or (any_same_day_cnc and not any_overnight_cnc):
            tax_bucket: Literal["SPECULATIVE_INTRADAY", "STCG_CNC", "LTCG_CNC"] = "SPECULATIVE_INTRADAY"
        else:
            hold_days = (fill_date_ist - first_opened_ts.astimezone(IST).date()).days
            tax_bucket = "LTCG_CNC" if hold_days > 365 else "STCG_CNC"

        record = RoundTripTradeRecord(
            trade_id=uuid4(),
            run_id=self.run_id,
            portfolio_id=self.portfolio_id,
            genome_id=self.genome_id,
            entry_order_id=first_entry_order_id,
            exit_order_id=fill.order_id,
            symbol=sym,
            product=fill.product,
            qty=fill.qty,
            entry_price=entry_avg,
            exit_price=fill.fill_price,
            gross_pnl=gross_pnl,
            total_cost=total_cost,
            net_pnl=net_pnl,
            regime=regime or self.default_regime,
            tax_bucket=tax_bucket,
            exit_reason=exit_reason,
            opened_ts=first_opened_ts,
            closed_ts=fill_ts,
        )
        self.roundtrip_trades.append(record)
        return record

    def _estimate_equity(self, prices: Mapping[str, PriceLike]) -> Decimal:
        market_val = Decimal("0")
        for sym, pos in self.positions.items():
            px = to_decimal(prices[sym]) if sym in prices else pos.avg_entry_price
            market_val += px * Decimal(pos.qty)
        return _r2(self.cash + market_val)

    def mark_to_market(self, prices: Mapping[str, PriceLike], ts: datetime) -> EquitySnapshot:
        ts_utc = ensure_utc(ts)
        market_val = Decimal("0")
        unrealized = Decimal("0")
        for sym, pos in self.positions.items():
            px = to_decimal(prices[sym]) if sym in prices else pos.avg_entry_price
            market_val += px * Decimal(pos.qty)
            unrealized += (px - pos.avg_entry_price) * Decimal(pos.qty)

        market_val = _r2(market_val)
        unrealized = _r2(unrealized)
        equity = _r2(self.cash + market_val)
        if equity < Decimal("0"):
            raise ValueError(f"DEBT_INVARIANT violated on mark_to_market: equity={equity}")

        self._roll_session_if_needed(ts_utc, equity)
        if equity > self.hwm:
            self.hwm = equity
        floor_candidate = max(_r2(self.initial_cash * self.cppi_floor_ratio), _r2(self.hwm * self.cppi_floor_ratio))
        if floor_candidate > self.cppi_floor:
            self.cppi_floor = floor_candidate
        cushion = _r2(max(Decimal("0"), equity - self.cppi_floor))

        return EquitySnapshot(
            ts=ts_utc,
            cash=self.cash,
            reserved_cash=self.reserved_cash,
            market_value=market_val,
            equity=equity,
            hwm=self.hwm,
            cppi_floor=self.cppi_floor,
            cushion=cushion,
            realized_pnl_today=self.realized_pnl_today,
            unrealized_pnl=unrealized,
        )

    def view(self, prices: Mapping[str, PriceLike] | None = None, ts: datetime | None = None) -> PortfolioView:
        snap = self.mark_to_market(prices or {}, ts or datetime.now().astimezone())
        return PortfolioView(
            run_id=self.run_id,
            portfolio_id=self.portfolio_id,
            bot_id=self.bot_id,
            genome_id=self.genome_id,
            cash=snap.cash,
            reserved_cash=snap.reserved_cash,
            equity=snap.equity,
            day_start_equity=self.day_start_equity,
            hwm=snap.hwm,
            cppi_floor=snap.cppi_floor,
            positions=dict(self.positions),
            open_order_ids=tuple(self.reservations.keys()),
            trades_today=self.trades_today,
            consecutive_losses=self.consecutive_losses,
            realized_pnl_today=snap.realized_pnl_today,
            unrealized_pnl=snap.unrealized_pnl,
            size_multiplier=self.size_multiplier,
            risk_state=self.risk_state,
            cooldown_until=self.cooldown_until,
        )
