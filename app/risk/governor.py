from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from typing import Deque, Dict, List, Mapping
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from app.harness.events import (
    ApprovedOrder,
    DecimalMarketState,
    FeatureSnapshot,
    OrderIntent,
    PortfolioView,
    PositionState,
    RegimeSnapshot,
    RiskAction,
    RiskDecision,
    SessionState,
)
from app.harness.genome import RegimeFilter, SoftRiskParams
from app.harness.ledger import PortfolioLedger
from app.risk.kill_switch import KillSwitchController
from app.risk.limits import EffectiveRiskLimits, HardRiskLimits
from app.sim.costs import RoundTripCostEstimate, ZerodhaNSECostModel
from app.sim.tick_size import PriceLike, quantize_price, resolve_tick_size, to_decimal
from app.time_utils import ensure_utc

IST = ZoneInfo("Asia/Kolkata")
BPS_SCALE = Decimal("10000")
PAISE = Decimal("0.01")


def _r2(val: Decimal) -> Decimal:
    return val.quantize(PAISE, rounding=ROUND_HALF_UP)


@dataclass(frozen=True)
class RiskEventRecord:
    ts: datetime
    symbol: str | None
    severity: str
    rule_code: str
    decision: str
    reason: str
    detail: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ts": self.ts.isoformat(),
            "symbol": self.symbol,
            "severity": self.severity,
            "rule_code": self.rule_code,
            "decision": self.decision,
            "reason": self.reason,
            "detail": {k: str(v) if isinstance(v, Decimal) else v for k, v in self.detail.items()},
        }


class RiskGovernor:
    """Non-bypassable, pure synchronous Decimal 10-layer deterministic RiskGovernor."""

    def __init__(
        self,
        *,
        hard_limits: HardRiskLimits | None = None,
        cost_model: ZerodhaNSECostModel | None = None,
        kill_switch: KillSwitchController | None = None,
        algo_id: str = "TB-MVP-01",
        tick_overrides: Mapping[str, PriceLike] | None = None,
        max_event_history: int = 5000,
    ) -> None:
        self.hard_limits = hard_limits or HardRiskLimits()
        self.cost_model = cost_model or ZerodhaNSECostModel(rounding_mode="exact")
        self.kill_switch = kill_switch
        self.algo_id = algo_id
        self.tick_overrides = dict(tick_overrides or {})
        self.risk_events: Deque[RiskEventRecord] = deque(maxlen=max(100, max_event_history))

        self._order_timestamps: Deque[datetime] = deque()
        self._daily_order_count: int = 0
        self._rate_session_date: date | None = None
        self._mod_counts: Dict[UUID, int] = {}

        self._symbol_consec_rejects: Dict[str, int] = {}
        self.disabled_symbols: set[str] = set()
        self._global_reject_ts: Deque[datetime] = deque()

        self._initial_risk_per_share: Dict[tuple[str, datetime], Decimal] = {}
        self._bar_counters: Dict[str, int] = {}

    def _log(
        self,
        *,
        ts: datetime,
        symbol: str | None,
        severity: str,
        rule_code: str,
        decision: str,
        reason: str,
        detail: Dict[str, Any] | None = None,
    ) -> None:
        self.risk_events.append(
            RiskEventRecord(
                ts=ensure_utc(ts),
                symbol=symbol.upper() if symbol else None,
                severity=severity,
                rule_code=rule_code,
                decision=decision,
                reason=reason,
                detail=dict(detail or {}),
            )
        )

    def _roll_rate_day(self, ts_utc: datetime) -> None:
        ist_day = ts_utc.astimezone(IST).date()
        if self._rate_session_date != ist_day:
            self._rate_session_date = ist_day
            self._daily_order_count = 0
            self._symbol_consec_rejects.clear()
            self.disabled_symbols.clear()
            self._order_timestamps.clear()
            self._global_reject_ts.clear()

    def _check_rate_limit(self, ts_utc: datetime, *, is_exit: bool) -> tuple[bool, str]:
        self._roll_rate_day(ts_utc)
        cutoff_1m = ts_utc - timedelta(seconds=60)
        cutoff_1s = ts_utc - timedelta(seconds=1)
        while self._order_timestamps and self._order_timestamps[0] < cutoff_1m:
            self._order_timestamps.popleft()

        ops_1s = sum(1 for t in self._order_timestamps if t >= cutoff_1s)
        opm_1m = len(self._order_timestamps)

        ops_cap = self.hard_limits.exit_max_orders_per_sec if is_exit else self.hard_limits.max_orders_per_sec
        if ops_1s >= ops_cap:
            return False, f"OPS limit reached ({ops_1s}/{ops_cap} per sec)"
        if not is_exit:
            if opm_1m >= self.hard_limits.max_orders_per_min:
                return False, f"OPM limit reached ({opm_1m}/{self.hard_limits.max_orders_per_min} per min)"
            if self._daily_order_count >= self.hard_limits.max_orders_per_day:
                return False, f"Daily order cap reached ({self._daily_order_count}/{self.hard_limits.max_orders_per_day})"
        return True, ""

    def _record_dispatch(self, ts_utc: datetime) -> None:
        self._roll_rate_day(ts_utc)
        self._order_timestamps.append(ts_utc)
        self._daily_order_count += 1

    def record_modification(self, order_id: UUID, *, ts: datetime | None = None) -> bool:
        """Return True iff order modification stays within Kite's <=20 mods/order safety cap."""
        count = self._mod_counts.get(order_id, 0)
        if count >= self.hard_limits.max_modifications_per_order:
            self._log(
                ts=ts or datetime.now(IST),
                symbol=None,
                severity="WARN",
                rule_code="STREAK_OR_RATE",
                decision="REJECTED",
                reason=f"Max modifications reached ({count}/{self.hard_limits.max_modifications_per_order})",
                detail={"order_id": str(order_id)},
            )
            return False
        self._mod_counts[order_id] = count + 1
        return True

    def record_broker_rejection(self, symbol: str, ts: datetime) -> str | None:
        """Track broker rejections; return 'HARD_HALT', 'SYMBOL_DISABLED', or None."""
        ts_utc = ensure_utc(ts)
        self._roll_rate_day(ts_utc)
        sym = symbol.strip().upper()
        self._symbol_consec_rejects[sym] = self._symbol_consec_rejects.get(sym, 0) + 1
        self._global_reject_ts.append(ts_utc)
        cutoff = ts_utc - timedelta(seconds=self.hard_limits.global_reject_window_sec)
        while self._global_reject_ts and self._global_reject_ts[0] < cutoff:
            self._global_reject_ts.popleft()

        if len(self._global_reject_ts) >= self.hard_limits.global_reject_halt_count:
            reason = f"{len(self._global_reject_ts)} broker rejections in {self.hard_limits.global_reject_window_sec}s"
            if self.kill_switch is not None:
                self.kill_switch.activate(reason, triggered_by="reject_circuit_breaker", ts=ts_utc)
            self._log(
                ts=ts_utc,
                symbol=sym,
                severity="CRITICAL_HALT",
                rule_code="STREAK_OR_RATE",
                decision="HARD_HALT",
                reason=reason,
            )
            return "HARD_HALT"

        if self._symbol_consec_rejects[sym] >= self.hard_limits.symbol_reject_disable_count:
            self.disabled_symbols.add(sym)
            self._log(
                ts=ts_utc,
                symbol=sym,
                severity="WARN",
                rule_code="STREAK_OR_RATE",
                decision="SYMBOL_DISABLED",
                reason=f"{self._symbol_consec_rejects[sym]} consecutive rejections on {sym}",
            )
            return "SYMBOL_DISABLED"
        return None

    def record_broker_acceptance(self, symbol: str) -> None:
        self._symbol_consec_rejects.pop(symbol.strip().upper(), None)

    def _reject(self, ts: datetime, symbol: str, rule_code: str, reason: str, *, status: str = "REJECTED", severity: str = "INFO", detail: Dict[str, Any] | None = None) -> RiskDecision:
        self._log(ts=ts, symbol=symbol, severity=severity, rule_code=rule_code, decision=status, reason=reason, detail=detail)
        return RiskDecision(status=status, rule_code=rule_code, reason=reason, detail=dict(detail or {}))  # type: ignore[arg-type]

    def _client_tag(self, order_id: UUID) -> str:
        return f"TB{order_id.hex[:16]}"

    def evaluate(
        self,
        *,
        intent: OrderIntent,
        market: DecimalMarketState,
        features: FeatureSnapshot,
        session: SessionState,
        portfolio: PortfolioView,
        regime: RegimeSnapshot | None = None,
        cost_est: RoundTripCostEstimate | None = None,
        genome_limits: SoftRiskParams | None = None,
        regime_filter: RegimeFilter | None = None,
        open_sell_qty_by_symbol: Mapping[str, int] | None = None,
        q_t: float | None = None,
        order_id: UUID | None = None,
    ) -> RiskDecision:
        ts_utc = ensure_utc(intent.ts)
        sym = intent.symbol.upper()
        eff: EffectiveRiskLimits = self.hard_limits.effective_for_genome(genome_limits, regime_filter)
        oid = order_id or uuid4()

        # L1 structural checks common to both BUY and SELL
        if intent.product not in self.hard_limits.allowed_products:
            return self._reject(ts_utc, sym, "DEBT_INVARIANT", f"Disallowed product {intent.product!r}", severity="WARN")
        if intent.order_type not in self.hard_limits.allowed_order_types:
            return self._reject(ts_utc, sym, "DEBT_INVARIANT", f"Disallowed order_type {intent.order_type!r}", severity="WARN")

        ref_price = market.ltp if market.ltp > 0 else (intent.limit_price or Decimal("0"))
        if ref_price <= Decimal("0"):
            return self._reject(ts_utc, sym, "SESSION_OR_STALE", f"Invalid non-positive reference price for {sym}", severity="WARN")
        tick_sz = resolve_tick_size(sym, ref_price, tick_overrides=self.tick_overrides)

        # ---- SELL EXIT PATH (bypasses entry-only gates L3-L6 and trade-count cap) ----
        if intent.side == "SELL":
            held_pos = portfolio.positions.get(sym)
            held_qty = held_pos.qty if held_pos is not None else 0
            open_sell_qty = int((open_sell_qty_by_symbol or {}).get(sym, 0))
            avail_to_sell = held_qty - open_sell_qty
            if avail_to_sell <= 0 or intent.qty > avail_to_sell:
                return self._reject(
                    ts_utc,
                    sym,
                    "DEBT_INVARIANT",
                    f"Net-short flip blocked: sell_qty={intent.qty} > available={avail_to_sell} (held={held_qty}, open_sell={open_sell_qty})",
                    severity="WARN",
                )
            if session.phase == "HALTED_FROZEN" or not session.exits_allowed:
                return self._reject(ts_utc, sym, "SESSION_OR_STALE", f"Exits not permitted during phase {session.phase}")

            if intent.order_type == "MARKET_COLLAR":
                base_px = market.bid if market.bid > 0 else ref_price
                raw_collar = base_px * (Decimal("1") - self.hard_limits.marketable_collar_bps / BPS_SCALE)
                collared = quantize_price(max(tick_sz, raw_collar), tick_size=tick_sz, side="SELL")
                mkt_prot: int | None = -1
            else:
                if intent.limit_price is None or intent.limit_price <= 0:
                    return self._reject(ts_utc, sym, "DEBT_INVARIANT", "LIMIT/SL_LMT SELL requires positive limit_price")
                collared = quantize_price(intent.limit_price, tick_size=tick_sz, side="SELL")
                mkt_prot = None

            rate_ok, rate_msg = self._check_rate_limit(ts_utc, is_exit=True)
            if not rate_ok:
                return self._reject(ts_utc, sym, "STREAK_OR_RATE", rate_msg, severity="WARN")

            exit_fees = self.cost_model.estimate_leg(sym, intent.product, "SELL", intent.qty, collared)["total"]
            approved = ApprovedOrder(
                order_id=oid,
                client_order_tag=self._client_tag(oid),
                intent=intent,
                approved_qty=intent.qty,
                collared_limit_price=collared,
                trigger_price=(
                    quantize_price(intent.trigger_price, tick_size=tick_sz, side="SELL")
                    if intent.trigger_price is not None
                    else None
                ),
                stop_loss_price=None,
                reserved_cash=exit_fees,
                market_protection_pct=mkt_prot,
                algo_id=self.algo_id,
            )
            self._record_dispatch(ts_utc)
            self._log(ts=ts_utc, symbol=sym, severity="INFO", rule_code="APPROVED", decision="APPROVED", reason="Exit order approved", detail={"qty": intent.qty, "price": collared})
            return RiskDecision(status="APPROVED", rule_code="APPROVED", reason="Exit order approved", approved_order=approved)

        # ---- BUY ENTRY PATH (strict sequential L1 -> L2 -> L3 -> L4 -> L5 -> L6 -> L8/L9 -> L10) ----
        if self.kill_switch is not None and self.kill_switch.is_active():
            return self._reject(ts_utc, sym, "GLOBAL_KILL_SWITCH", "Global kill-switch is armed; new entries blocked", severity="CRITICAL_HALT")

        # L1: Zero-Debt Gate & Mandatory Stop-Loss Bounds
        if intent.stop_loss_price is None or intent.stop_loss_price <= 0:
            return self._reject(ts_utc, sym, "DEBT_INVARIANT", "Entry BUY requires mandatory positive stop_loss_price", severity="WARN")

        if intent.order_type == "MARKET_COLLAR":
            base_px = market.ask if market.ask > 0 else ref_price
            raw_collar = base_px * (Decimal("1") + self.hard_limits.marketable_collar_bps / BPS_SCALE)
            collared = quantize_price(raw_collar, tick_size=tick_sz, side="BUY")
            mkt_prot = -1
        else:
            if intent.limit_price is None or intent.limit_price <= 0:
                return self._reject(ts_utc, sym, "DEBT_INVARIANT", "LIMIT/SL_LMT BUY requires positive limit_price", severity="WARN")
            collared = quantize_price(intent.limit_price, tick_size=tick_sz, side="BUY")
            mkt_prot = None

        sl_px = quantize_price(intent.stop_loss_price, tick_size=tick_sz, side="BUY")
        if sl_px >= collared:
            return self._reject(ts_utc, sym, "DEBT_INVARIANT", f"Stop-loss ({sl_px}) must be strictly below entry ({collared})", severity="WARN")

        sl_dist_bps = ((collared - sl_px) / collared) * BPS_SCALE
        if sl_dist_bps > self.hard_limits.max_trade_loss_bps:
            return self._reject(
                ts_utc,
                sym,
                "DEBT_INVARIANT",
                f"Stop distance {sl_dist_bps:.1f} bps exceeds max {self.hard_limits.max_trade_loss_bps} bps",
                severity="WARN",
            )

        # L2: Session, Feed Freshness & Circuit Proximity Gate
        if session.phase == "HALTED_FROZEN":
            return self._reject(ts_utc, sym, "SESSION_OR_STALE", "Exchange MWCB halt active")
        entry_allowed = session.mis_entry_allowed if intent.product == "MIS" else session.cnc_entry_allowed
        if not entry_allowed:
            return self._reject(ts_utc, sym, "SESSION_OR_STALE", f"{intent.product} entries blocked in phase {session.phase}")
        if market.market_data_status != "FRESH":
            return self._reject(ts_utc, sym, "SESSION_OR_STALE", f"Feed status {market.market_data_status} != FRESH", severity="WARN")

        prox = self.hard_limits.circuit_proximity_pct
        if market.upper_circuit_limit is not None and market.upper_circuit_limit > 0:
            if market.ltp >= market.upper_circuit_limit * (Decimal("1") - prox):
                return self._reject(ts_utc, sym, "SESSION_OR_STALE", f"{sym} within {prox*100:.1f}% of upper circuit", severity="WARN")
        if market.lower_circuit_limit is not None and market.lower_circuit_limit > 0:
            if market.ltp <= market.lower_circuit_limit * (Decimal("1") + prox):
                return self._reject(ts_utc, sym, "SESSION_OR_STALE", f"{sym} within {prox*100:.1f}% of lower circuit", severity="WARN")

        # L3: Default-to-CASH Abstain (local quant guards always on; expired/missing Tier-2 fails open)
        if features.vol_zscore > self.hard_limits.max_vol_zscore:
            return self._reject(ts_utc, sym, "LOW_CONFIDENCE", f"vol_zscore {features.vol_zscore:.2f} > {self.hard_limits.max_vol_zscore}")
        if features.median_spread_bps > 0 and features.spread_bps > features.median_spread_bps * to_decimal(self.hard_limits.max_spread_ratio):
            return self._reject(
                ts_utc,
                sym,
                "LOW_CONFIDENCE",
                f"spread_bps {features.spread_bps} > {self.hard_limits.max_spread_ratio}x median ({features.median_spread_bps})",
            )

        regime_active = regime is not None and ensure_utc(regime.valid_until) >= ts_utc
        regime_risk_scale = Decimal("1.0")
        if regime_active and regime is not None:
            if regime.veto_active:
                return self._reject(ts_utc, sym, "LOW_CONFIDENCE", "Active regime veto blocked entry")
            if regime.confidence < eff.min_regime_confidence:
                return self._reject(
                    ts_utc,
                    sym,
                    "LOW_CONFIDENCE",
                    f"regime confidence {regime.confidence:.2f} < {eff.min_regime_confidence:.2f}",
                )
            if eff.allowed_regimes is not None and regime.regime not in eff.allowed_regimes:
                return self._reject(ts_utc, sym, "LOW_CONFIDENCE", f"Regime {regime.regime} not in allowed regimes")
            regime_risk_scale = to_decimal(regime.risk_scale)
            if regime_risk_scale <= Decimal("0"):
                return self._reject(ts_utc, sym, "LOW_CONFIDENCE", "Regime risk_scale is 0.0")

        # L4: Fee-Aware Minimum Expected Edge Gate
        rt_est = cost_est or self.cost_model.estimate_roundtrip(sym, intent.product, intent.qty, collared)
        base_notional = Decimal(intent.qty) * collared
        explicit_bps = ((rt_est.total_explicit_cost / base_notional) * BPS_SCALE) if base_notional > 0 else Decimal("0")
        friction_bps = max(rt_est.total_friction_bps, explicit_bps + features.spread_bps)
        min_edge_required = eff.min_edge_cost_ratio * friction_bps
        if to_decimal(intent.expected_edge_bps) < min_edge_required:
            return self._reject(
                ts_utc,
                sym,
                "INSUFFICIENT_EDGE",
                f"expected_edge_bps {intent.expected_edge_bps} < {eff.min_edge_cost_ratio}x friction ({min_edge_required:.2f} bps)",
                detail={"friction_bps": friction_bps, "required_bps": min_edge_required},
            )

        # L5: Sleeve Exposure Cap / Optional Continuous CPPI
        current_mv = Decimal("0")
        for p_sym, pos in portfolio.positions.items():
            px = market.ltp if p_sym == sym else pos.avg_entry_price
            current_mv += px * Decimal(pos.qty)
        gross_exposure = current_mv + portfolio.reserved_cash
        cushion = max(Decimal("0"), portfolio.equity - portfolio.cppi_floor)
        if self.hard_limits.cppi_enabled:
            if cushion <= Decimal("0"):
                return self._reject(ts_utc, sym, "CPPI_FLOOR_CAP", "CPPI cushion exhausted; halting entries", status="HALT", severity="CRITICAL_HALT")
            max_gross = min(portfolio.equity * self.hard_limits.max_leverage, self.hard_limits.cppi_multiplier * cushion)
        else:
            max_gross = portfolio.equity * self.hard_limits.max_leverage

        exposure_headroom = max(Decimal("0"), max_gross - gross_exposure)
        if exposure_headroom <= Decimal("0"):
            return self._reject(ts_utc, sym, "CPPI_FLOOR_CAP", "No gross exposure headroom left under 1x/CPPI cap")

        # L6: Fractional Kelly + Vol + Risk Budget + Concentration + Cash Reserve Sizer
        if sym not in portfolio.positions:
            target_sector = self.hard_limits.sector_map.get(sym)
            if target_sector is not None:
                sector_count = sum(
                    1 for p_sym in portfolio.positions if self.hard_limits.sector_map.get(p_sym) == target_sector
                )
                if sector_count >= self.hard_limits.max_sector_positions:
                    return self._reject(
                        ts_utc,
                        sym,
                        "POSITION_SIZER",
                        f"Sector {target_sector} concentration cap reached ({sector_count}/{self.hard_limits.max_sector_positions})",
                    )

        if q_t is not None and intent.take_profit_price is not None and intent.take_profit_price > collared:
            b_ratio = (intent.take_profit_price - collared) / max(Decimal("0.01"), collared - sl_px)
            if b_ratio > 0:
                f_kelly = max(0.0, float(q_t) - (1.0 - float(q_t)) / float(b_ratio))
                kelly_frac = min(self.hard_limits.max_kelly_fraction, Decimal("0.25") * to_decimal(f_kelly))
            else:
                kelly_frac = Decimal("0")
        else:
            kelly_frac = self.hard_limits.max_kelly_fraction

        kelly_cap = portfolio.equity * kelly_frac
        if features.sigma_ann > 0.0:
            vol_cap = portfolio.equity * to_decimal(self.hard_limits.vol_target_ann) / to_decimal(max(features.sigma_ann, 0.05))
        else:
            vol_cap = portfolio.equity * self.hard_limits.max_symbol_pct

        sym_cap = portfolio.equity * self.hard_limits.max_symbol_pct
        if self.hard_limits.max_single_notional_inr is not None:
            sym_cap = min(sym_cap, self.hard_limits.max_single_notional_inr)

        scale = max(Decimal("0"), portfolio.size_multiplier * regime_risk_scale)
        notional_cap = min(kelly_cap, vol_cap, sym_cap) * scale
        notional_cap = min(notional_cap, exposure_headroom)

        risk_budget = portfolio.equity * self.hard_limits.risk_budget_pct * scale
        if self.hard_limits.cppi_enabled:
            risk_budget = min(risk_budget, Decimal("0.20") * cushion)
        risk_per_share = max(Decimal("0.01"), collared - sl_px)
        risk_qty_cap = int(risk_budget // risk_per_share)
        notional_qty_cap = int(notional_cap // collared)
        max_qty_by_size = min(intent.qty, notional_qty_cap, risk_qty_cap)

        if max_qty_by_size <= 0:
            return self._reject(ts_utc, sym, "POSITION_SIZER", "Sized quantity < 1 under Kelly/vol/risk/exposure caps")

        # Clamp strictly to spendable cash above account-wide Rs 500 reserve + RT explicit costs
        spendable_cash = portfolio.cash - portfolio.reserved_cash - self.hard_limits.min_cash_reserve_inr
        if spendable_cash <= Decimal("0"):
            return self._reject(
                ts_utc,
                sym,
                "DEBT_INVARIANT",
                f"Spendable cash ({spendable_cash:.2f}) <= 0 after Rs {self.hard_limits.min_cash_reserve_inr} reserve floor",
                severity="WARN",
            )

        approved_qty = min(max_qty_by_size, int(spendable_cash // collared))
        reserved_cash = Decimal("0")
        while approved_qty > 0:
            qty_rt_est = self.cost_model.estimate_roundtrip(sym, intent.product, approved_qty, collared)
            needed = _r2(Decimal(approved_qty) * collared + qty_rt_est.total_explicit_cost)
            if needed <= spendable_cash and (portfolio.cash - portfolio.reserved_cash - needed) >= self.hard_limits.min_cash_reserve_inr:
                reserved_cash = needed
                break
            approved_qty -= 1

        if approved_qty <= 0:
            return self._reject(
                ts_utc,
                sym,
                "DEBT_INVARIANT",
                f"Insufficient cash after fees and Rs {self.hard_limits.min_cash_reserve_inr} reserve floor",
                severity="WARN",
            )

        # L8/L9 Pre-Check: Daily Loss & Drawdown Halts
        if portfolio.risk_state == "DAILY_HALT":
            return self._reject(ts_utc, sym, "DAILY_LOSS_HALT", "Portfolio is in DAILY_HALT", severity="WARN")
        if portfolio.risk_state == "HARD_HALT":
            return self._reject(ts_utc, sym, "DRAWDOWN_HALT", "Portfolio is in HARD_HALT", severity="CRITICAL_HALT")

        day_pnl = portfolio.realized_pnl_today + portfolio.unrealized_pnl
        daily_loss_cap = portfolio.day_start_equity * self.hard_limits.daily_loss_limit_pct
        if self.hard_limits.daily_loss_limit_inr is not None:
            daily_loss_cap = min(daily_loss_cap, self.hard_limits.daily_loss_limit_inr)
        if portfolio.day_start_equity > 0 and day_pnl <= -daily_loss_cap:
            return self._reject(ts_utc, sym, "DAILY_LOSS_HALT", f"Daily PnL {day_pnl:.2f} breached cap {-daily_loss_cap:.2f}", severity="CRITICAL_HALT")

        if portfolio.hwm > 0 and portfolio.equity <= portfolio.hwm * (Decimal("1") - self.hard_limits.hard_drawdown_pct):
            return self._reject(ts_utc, sym, "DRAWDOWN_HALT", f"Equity {portfolio.equity:.2f} breached -5% HWM halt", severity="CRITICAL_HALT")

        # L10: Symbol Disable, Cooldown, Trade Cap & Rate Throttle
        if sym in self.disabled_symbols:
            return self._reject(ts_utc, sym, "STREAK_OR_RATE", f"Symbol {sym} disabled after repeated broker rejections", severity="WARN")
        if portfolio.risk_state == "COOLDOWN" and portfolio.cooldown_until is not None and ts_utc < ensure_utc(portfolio.cooldown_until):
            return self._reject(ts_utc, sym, "STREAK_OR_RATE", f"Portfolio in cooldown until {portfolio.cooldown_until.isoformat()}")
        if portfolio.trades_today >= eff.max_trades_per_day:
            return self._reject(ts_utc, sym, "STREAK_OR_RATE", f"Daily trade budget exhausted ({portfolio.trades_today}/{eff.max_trades_per_day})")

        rate_ok, rate_msg = self._check_rate_limit(ts_utc, is_exit=False)
        if not rate_ok:
            return self._reject(ts_utc, sym, "STREAK_OR_RATE", rate_msg, severity="WARN")

        approved = ApprovedOrder(
            order_id=oid,
            client_order_tag=self._client_tag(oid),
            intent=intent,
            approved_qty=approved_qty,
            collared_limit_price=collared,
            trigger_price=(
                quantize_price(intent.trigger_price, tick_size=tick_sz, side="BUY")
                if intent.trigger_price is not None
                else None
            ),
            stop_loss_price=sl_px,
            reserved_cash=reserved_cash,
            market_protection_pct=mkt_prot,
            algo_id=self.algo_id,
        )
        self._record_dispatch(ts_utc)
        decision_status = "CLIPPED" if approved_qty < intent.qty else "APPROVED"
        self._log(
            ts=ts_utc,
            symbol=sym,
            severity="INFO",
            rule_code="APPROVED" if decision_status == "APPROVED" else "POSITION_SIZER",
            decision=decision_status,
            reason=f"Entry {decision_status.lower()}: qty={approved_qty} @ {collared}",
            detail={"qty": approved_qty, "reserved_cash": reserved_cash, "sl": sl_px},
        )
        return RiskDecision(
            status=decision_status,  # type: ignore[arg-type]
            rule_code="APPROVED" if decision_status == "APPROVED" else "POSITION_SIZER",
            reason=f"Entry {decision_status.lower()}: qty={approved_qty} @ {collared}",
            approved_order=approved,
        )

    def on_market_event(
        self,
        *,
        ts: datetime,
        ledger: PortfolioLedger,
        prices: Mapping[str, PriceLike],
        session: SessionState,
        atr_by_symbol: Mapping[str, Decimal] | None = None,
        resting_stop_order_ids: Mapping[str, UUID] | None = None,
        genome_limits: SoftRiskParams | None = None,
        is_bar_close: bool = False,
        bar_symbol: str | None = None,
    ) -> List[RiskAction]:
        """Autonomous tick/bar hook enforcing L7 (SL/BE/trail/time-stop/15:15), L8, L9, L10."""
        ts_utc = ensure_utc(ts)
        prev_day = ledger._current_session_date
        snap = ledger.mark_to_market(prices, ts_utc)
        eff = self.hard_limits.effective_for_genome(genome_limits)
        actions: List[RiskAction] = []
        stop_ids = resting_stop_order_ids or {}

        # Reset daily non-permanent risk state on new IST trading day (never clears HARD_HALT)
        if prev_day is not None and ledger._current_session_date is not None and ledger._current_session_date > prev_day:
            ledger.consecutive_losses = 0
            if ledger.risk_state in {"DAILY_HALT", "COOLDOWN"}:
                ledger.risk_state = "ACTIVE"
                ledger.cooldown_until = None
            if snap.hwm > 0 and snap.equity > snap.hwm * (Decimal("1") - self.hard_limits.degrade_drawdown_pct):
                ledger.size_multiplier = Decimal("1.0")

        if is_bar_close:
            if bar_symbol:
                bs = bar_symbol.upper()
                self._bar_counters[bs] = self._bar_counters.get(bs, 0) + 1
            else:
                for p_sym in ledger.positions:
                    self._bar_counters[p_sym] = self._bar_counters.get(p_sym, 0) + 1

        # L9: -5% HARD_HALT / -3% half-size degrade
        if snap.hwm > 0:
            if snap.equity <= snap.hwm * (Decimal("1") - self.hard_limits.hard_drawdown_pct):
                if ledger.risk_state != "HARD_HALT":
                    ledger.risk_state = "HARD_HALT"
                    ledger.size_multiplier = Decimal("0.0")
                    if self.kill_switch is not None:
                        self.kill_switch.activate("Hard -5% HWM drawdown halt", triggered_by="risk_l9", ts=ts_utc)
                    self._log(ts=ts_utc, symbol=None, severity="CRITICAL_HALT", rule_code="DRAWDOWN_HALT", decision="HARD_HALT", reason=f"Equity {snap.equity} <= 95% HWM {snap.hwm}")
                    for sym in list(ledger.positions.keys()):
                        actions.append(RiskAction(action="CANCEL_AND_FLATTEN", rule_code="DRAWDOWN_HALT", symbol=sym, order_id=stop_ids.get(sym), reason="HARD_HALT -5% drawdown"))
                    actions.append(RiskAction(action="HARD_HALT", rule_code="DRAWDOWN_HALT", symbol=None, reason="HARD_HALT -5% drawdown"))
                return actions
            if snap.equity <= snap.hwm * (Decimal("1") - self.hard_limits.degrade_drawdown_pct):
                if ledger.size_multiplier > Decimal("0.5"):
                    ledger.size_multiplier = Decimal("0.5")
                    self._log(ts=ts_utc, symbol=None, severity="WARN", rule_code="DRAWDOWN_HALT", decision="DEGRADE", reason=f"Equity {snap.equity} <= 97% HWM {snap.hwm}; size halved to 0.5x")

        # L8: -1.0% Daily Loss Kill-Switch (or INR cap for Canary Stage 1)
        day_pnl = snap.realized_pnl_today + snap.unrealized_pnl
        daily_loss_cap = ledger.day_start_equity * self.hard_limits.daily_loss_limit_pct
        if self.hard_limits.daily_loss_limit_inr is not None:
            daily_loss_cap = min(daily_loss_cap, self.hard_limits.daily_loss_limit_inr)
        if ledger.day_start_equity > 0 and day_pnl <= -daily_loss_cap:
            if ledger.risk_state not in {"DAILY_HALT", "HARD_HALT"}:
                ledger.risk_state = "DAILY_HALT"
                if self.kill_switch is not None:
                    self.kill_switch.activate(f"Daily loss halt: {day_pnl:.2f}", triggered_by="risk_l8", ts=ts_utc)
                self._log(ts=ts_utc, symbol=None, severity="CRITICAL_HALT", rule_code="DAILY_LOSS_HALT", decision="FLATTEN_ALL", reason=f"Daily PnL {day_pnl:.2f} <= {-daily_loss_cap:.2f}")
                for sym, pos in list(ledger.positions.items()):
                    if pos.product == "MIS":
                        actions.append(RiskAction(action="CANCEL_AND_FLATTEN", rule_code="DAILY_LOSS_HALT", symbol=sym, order_id=stop_ids.get(sym), reason="DAILY_LOSS_HALT"))
                actions.append(RiskAction(action="HALT_SESSION", rule_code="DAILY_LOSS_HALT", symbol=None, reason=f"Daily PnL {day_pnl:.2f} breached halt"))
            return actions

        # L10: Consecutive loss cooldown
        if ledger.risk_state == "ACTIVE" and ledger.consecutive_losses >= self.hard_limits.consec_loss_cooldown_count:
            ledger.risk_state = "COOLDOWN"
            ledger.cooldown_until = ts_utc + timedelta(minutes=self.hard_limits.cooldown_minutes)
            ledger.size_multiplier = min(ledger.size_multiplier, Decimal("0.5"))
            self._log(ts=ts_utc, symbol=None, severity="WARN", rule_code="STREAK_OR_RATE", decision="COOLDOWN", reason=f"{ledger.consecutive_losses} consecutive losses; 45m cooldown at 0.5x")
        elif ledger.risk_state == "COOLDOWN" and ledger.cooldown_until is not None and ts_utc >= ensure_utc(ledger.cooldown_until):
            ledger.risk_state = "ACTIVE"
            ledger.cooldown_until = None

        # L7: Per-position Stop-Loss, +0.5R Breakeven Lock, +1.0R ATR Trail, Time-Stop & 15:15 IST Flatten
        for sym, pos in list(ledger.positions.items()):
            px = to_decimal(prices[sym]) if sym in prices else pos.avg_entry_price
            tick_sz = resolve_tick_size(sym, px if px > 0 else pos.avg_entry_price, tick_overrides=self.tick_overrides)

            if pos.product == "MIS" and session.phase in {"MIS_FORCE_SQUAREOFF", "CONTINUOUS_CNC_ONLY"}:
                actions.append(RiskAction(action="CANCEL_AND_FLATTEN", rule_code="STOP_AND_LOCK", symbol=sym, order_id=stop_ids.get(sym), reason=f"MIS force squareoff ({session.phase})"))
                continue

            peak_px = max(pos.peak_price, px)
            if peak_px != pos.peak_price:
                pos = PositionState(
                    symbol=pos.symbol,
                    product=pos.product,
                    qty=pos.qty,
                    avg_entry_price=pos.avg_entry_price,
                    stop_loss_price=pos.stop_loss_price,
                    take_profit_price=pos.take_profit_price,
                    peak_price=peak_px,
                    breakeven_locked=pos.breakeven_locked,
                    opened_ts=pos.opened_ts,
                    opened_bar_idx=pos.opened_bar_idx,
                )
                ledger.positions[sym] = pos

            if pos.stop_loss_price is not None and px <= pos.stop_loss_price:
                actions.append(RiskAction(action="CANCEL_AND_FLATTEN", rule_code="STOP_AND_LOCK", symbol=sym, order_id=stop_ids.get(sym), reason=f"Stop-loss breached ({px} <= {pos.stop_loss_price})"))
                continue

            if pos.take_profit_price is not None and px >= pos.take_profit_price:
                actions.append(RiskAction(action="CANCEL_AND_FLATTEN", rule_code="STOP_AND_LOCK", symbol=sym, order_id=stop_ids.get(sym), reason=f"Take-profit reached ({px} >= {pos.take_profit_price})"))
                continue

            # Vertical time-stop check
            if self._bar_counters.get(sym, 0) - pos.opened_bar_idx >= eff.max_hold_bars and is_bar_close:
                if bar_symbol is None or bar_symbol.upper() == sym:
                    actions.append(RiskAction(action="CANCEL_AND_FLATTEN", rule_code="STOP_AND_LOCK", symbol=sym, order_id=stop_ids.get(sym), reason=f"Time-stop exceeded ({eff.max_hold_bars} bars)"))
                    continue

            # Track initial per-share risk R so ratcheting never shrinks R
            r_key = (sym, pos.opened_ts)
            if r_key not in self._initial_risk_per_share:
                init_sl = pos.stop_loss_price if pos.stop_loss_price is not None else pos.avg_entry_price * (Decimal("1") - self.hard_limits.max_trade_loss_bps / BPS_SCALE)
                self._initial_risk_per_share[r_key] = max(tick_sz, pos.avg_entry_price - init_sl)
            r_share = self._initial_risk_per_share[r_key]

            unrealized_gross = (px - pos.avg_entry_price) * Decimal(pos.qty)
            rt_est = self.cost_model.estimate_roundtrip(sym, pos.product, pos.qty, pos.avg_entry_price)
            current_sl = pos.stop_loss_price or Decimal("0")

            # +0.5R AND >= 2x RT_cost breakeven lock -> entry + rt_cost/qty + 1 tick (rounded UP)
            if (
                not pos.breakeven_locked
                and unrealized_gross >= eff.breakeven_trigger_r * r_share * Decimal(pos.qty)
                and unrealized_gross >= self.hard_limits.breakeven_min_cost_mult * rt_est.total_explicit_cost
            ):
                raw_be = pos.avg_entry_price + (rt_est.total_explicit_cost / Decimal(pos.qty)) + tick_sz
                new_be = quantize_price(raw_be, tick_size=tick_sz, side="SELL")
                if new_be > current_sl and new_be < px:
                    ledger.positions[sym] = PositionState(
                        symbol=pos.symbol,
                        product=pos.product,
                        qty=pos.qty,
                        avg_entry_price=pos.avg_entry_price,
                        stop_loss_price=new_be,
                        take_profit_price=pos.take_profit_price,
                        peak_price=pos.peak_price,
                        breakeven_locked=True,
                        opened_ts=pos.opened_ts,
                        opened_bar_idx=pos.opened_bar_idx,
                    )
                    current_sl = new_be
                    self._log(ts=ts_utc, symbol=sym, severity="INFO", rule_code="STOP_AND_LOCK", decision="MODIFY_STOP", reason="BREAKEVEN_LOCK_0_5R", detail={"new_stop": new_be})
                    actions.append(RiskAction(action="MODIFY_STOP", rule_code="STOP_AND_LOCK", symbol=sym, order_id=stop_ids.get(sym), new_stop_price=new_be, reason="BREAKEVEN_LOCK_0_5R"))

            # +1.0R ATR trailing stop / 65% peak profit lock
            if unrealized_gross >= self.hard_limits.atr_trail_trigger_r * r_share * Decimal(pos.qty):
                atr_val = to_decimal((atr_by_symbol or {}).get(sym, Decimal("0")))
                candidates = []
                if atr_val > 0:
                    candidates.append(peak_px - self.hard_limits.atr_trail_mult * atr_val)
                candidates.append(pos.avg_entry_price + (peak_px - pos.avg_entry_price) * self.hard_limits.peak_profit_lock_pct)
                raw_trail = max(candidates)
                if raw_trail > 0:
                    trail_px = quantize_price(raw_trail, tick_size=tick_sz, side="SELL")
                    if trail_px > current_sl and trail_px < px:
                        updated_pos = ledger.positions[sym]
                        ledger.positions[sym] = PositionState(
                            symbol=updated_pos.symbol,
                            product=updated_pos.product,
                            qty=updated_pos.qty,
                            avg_entry_price=updated_pos.avg_entry_price,
                            stop_loss_price=trail_px,
                            take_profit_price=updated_pos.take_profit_price,
                            peak_price=updated_pos.peak_price,
                            breakeven_locked=True,
                            opened_ts=updated_pos.opened_ts,
                            opened_bar_idx=updated_pos.opened_bar_idx,
                        )
                        actions.append(RiskAction(action="MODIFY_STOP", rule_code="STOP_AND_LOCK", symbol=sym, order_id=stop_ids.get(sym), new_stop_price=trail_px, reason="ATR_TRAIL_LOCK"))

        return actions
