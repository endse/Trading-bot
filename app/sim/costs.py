from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from typing import Dict, Literal, Protocol

from app.sim.tick_size import PriceLike, to_decimal

ProductType = Literal["MIS", "CNC", "FUT", "OPT"]
SideType = Literal["BUY", "SELL"]
RoundingMode = Literal["exact", "contract_note"]

PAISE = Decimal("0.01")
RUPEE = Decimal("1")
BPS_SCALE = Decimal("10000")
GST_RATE = Decimal("0.18")
SEBI_RATE = Decimal("0.000001")  # Rs 10 per crore

DEFAULT_DP_CHARGE_MALE = Decimal("15.34")
DEFAULT_DP_CHARGE_FEMALE = Decimal("15.05")
RMS_AUTO_SQUAREOFF_CHARGE = Decimal("59.00")

BUDGET_2026_EFFECTIVE_DATE = date(2026, 4, 1)


def _r2(val: Decimal) -> Decimal:
    return val.quantize(PAISE, rounding=ROUND_HALF_UP)


def _r_rupee(val: Decimal) -> Decimal:
    return val.quantize(RUPEE, rounding=ROUND_HALF_UP)


@dataclass(frozen=True)
class FeeSchedule:
    brokerage_rate: Decimal
    brokerage_cap: Decimal | None
    brokerage_flat: Decimal | None
    stt_buy_rate: Decimal
    stt_sell_rate: Decimal
    exch_tx_rate: Decimal
    sebi_rate: Decimal
    stamp_buy_rate: Decimal
    gst_rate: Decimal


@dataclass(frozen=True)
class RoundTripCostEstimate:
    entry_cost: Decimal
    exit_cost: Decimal
    dp_charge: Decimal
    total_explicit_cost: Decimal
    est_spread_plus_slip: Decimal
    total_friction_inr: Decimal
    total_friction_bps: Decimal
    is_same_day_cnc: bool = False


class CostModel(Protocol):
    rounding_mode: RoundingMode

    def estimate_leg(
        self,
        symbol: str,
        product: ProductType,
        side: SideType,
        qty: int,
        price: PriceLike,
    ) -> Dict[str, Decimal]: ...

    def estimate_roundtrip(
        self,
        symbol: str,
        product: ProductType,
        qty: int,
        price: PriceLike,
        is_same_day_cnc: bool = False,
    ) -> RoundTripCostEstimate: ...

    def reconcile_same_day_cnc(
        self,
        buy_fees: Dict[str, Decimal],
        sell_qty: int,
        sell_price: PriceLike,
    ) -> Dict[str, Decimal]: ...


def _schedule_for(product: ProductType, effective_date: date, *, is_same_day_cnc: bool = False) -> FeeSchedule:
    post_budget_2026 = effective_date >= BUDGET_2026_EFFECTIVE_DATE

    if product == "MIS":
        return FeeSchedule(
            brokerage_rate=Decimal("0.0003"),
            brokerage_cap=Decimal("20"),
            brokerage_flat=None,
            stt_buy_rate=Decimal("0"),
            stt_sell_rate=Decimal("0.00025"),
            exch_tx_rate=Decimal("0.0000307"),
            sebi_rate=SEBI_RATE,
            stamp_buy_rate=Decimal("0.00003"),
            gst_rate=GST_RATE,
        )

    if product == "CNC":
        if is_same_day_cnc:
            # NSE taxes same-day CNC round-trips at intraday STT/stamp rates, Rs 0 brokerage, Rs 0 DP.
            return FeeSchedule(
                brokerage_rate=Decimal("0"),
                brokerage_cap=None,
                brokerage_flat=Decimal("0"),
                stt_buy_rate=Decimal("0"),
                stt_sell_rate=Decimal("0.00025"),
                exch_tx_rate=Decimal("0.0000307"),
                sebi_rate=SEBI_RATE,
                stamp_buy_rate=Decimal("0.00003"),
                gst_rate=GST_RATE,
            )
        return FeeSchedule(
            brokerage_rate=Decimal("0"),
            brokerage_cap=None,
            brokerage_flat=Decimal("0"),
            stt_buy_rate=Decimal("0.001"),
            stt_sell_rate=Decimal("0.001"),
            exch_tx_rate=Decimal("0.0000307"),
            sebi_rate=SEBI_RATE,
            stamp_buy_rate=Decimal("0.00015"),
            gst_rate=GST_RATE,
        )

    if product == "FUT":
        return FeeSchedule(
            brokerage_rate=Decimal("0.0003"),
            brokerage_cap=Decimal("20"),
            brokerage_flat=None,
            stt_buy_rate=Decimal("0"),
            stt_sell_rate=Decimal("0.0005") if post_budget_2026 else Decimal("0.0002"),
            exch_tx_rate=Decimal("0.0000183"),
            sebi_rate=SEBI_RATE,
            stamp_buy_rate=Decimal("0.00002"),
            gst_rate=GST_RATE,
        )

    if product == "OPT":
        return FeeSchedule(
            brokerage_rate=Decimal("0"),
            brokerage_cap=None,
            brokerage_flat=Decimal("20"),
            stt_buy_rate=Decimal("0"),
            stt_sell_rate=Decimal("0.0015") if post_budget_2026 else Decimal("0.001"),
            exch_tx_rate=Decimal("0.0003553"),
            sebi_rate=SEBI_RATE,
            stamp_buy_rate=Decimal("0.00003"),
            gst_rate=GST_RATE,
        )

    raise ValueError(f"Unsupported product type: {product!r}")


def _calc_brokerage(notional: Decimal, sched: FeeSchedule) -> Decimal:
    if sched.brokerage_flat is not None:
        return sched.brokerage_flat
    raw = notional * sched.brokerage_rate
    if sched.brokerage_cap is not None:
        return min(raw, sched.brokerage_cap)
    return raw


class ZerodhaNSECostModel:
    """Exact 2026 Zerodha / NSE statutory tax and brokerage engine.

    Supports both ``rounding_mode="exact"`` (unrounded component summation) and
    ``rounding_mode="contract_note"`` (integer-rupee STT rounding, with optional
    per-line ``0.01`` rounding via ``per_line_rounding=True``).
    """

    def __init__(
        self,
        *,
        rounding_mode: RoundingMode = "contract_note",
        per_line_rounding: bool = False,
        effective_date: date = date(2026, 12, 19),
        dp_charge: Decimal = DEFAULT_DP_CHARGE_MALE,
        stress_multiplier: PriceLike = Decimal("1.0"),
        est_spread_plus_slip_bps: PriceLike = Decimal("0"),
    ) -> None:
        if rounding_mode not in {"exact", "contract_note"}:
            raise ValueError(f"Unsupported rounding_mode: {rounding_mode!r}")
        mult = to_decimal(stress_multiplier)
        if mult <= Decimal("0"):
            raise ValueError(f"stress_multiplier must be positive, got {mult}")

        self.rounding_mode: RoundingMode = rounding_mode
        self.per_line_rounding = per_line_rounding
        self.effective_date = effective_date
        self.dp_charge = to_decimal(dp_charge)
        self.stress_multiplier = mult
        self.est_spread_plus_slip_bps = to_decimal(est_spread_plus_slip_bps)

    def _compute_leg_components(
        self,
        product: ProductType,
        side: SideType,
        notional: Decimal,
        *,
        is_same_day_cnc: bool = False,
    ) -> Dict[str, Decimal]:
        sched = _schedule_for(product, self.effective_date, is_same_day_cnc=is_same_day_cnc)
        brokerage = _calc_brokerage(notional, sched)
        stt = notional * (sched.stt_buy_rate if side == "BUY" else sched.stt_sell_rate)
        exch_tx = notional * sched.exch_tx_rate
        sebi = notional * sched.sebi_rate
        stamp = notional * sched.stamp_buy_rate if side == "BUY" else Decimal("0")
        gst = (brokerage + exch_tx + sebi) * sched.gst_rate
        dp = self.dp_charge if (product == "CNC" and side == "SELL" and not is_same_day_cnc) else Decimal("0")
        return {
            "brokerage": brokerage,
            "stt": stt,
            "exchange_tx": exch_tx,
            "sebi": sebi,
            "stamp": stamp,
            "gst": gst,
            "dp": dp,
        }

    def _finalize_components(self, raw: Dict[str, Decimal]) -> Dict[str, Decimal]:
        out = dict(raw)
        if self.rounding_mode == "contract_note":
            out["stt"] = _r_rupee(out["stt"])
            if self.per_line_rounding:
                for key in ("brokerage", "exchange_tx", "sebi", "stamp", "gst", "dp"):
                    out[key] = _r2(out[key])

        total = sum(out.values(), Decimal("0"))
        if self.stress_multiplier != Decimal("1.0"):
            for key in tuple(out.keys()):
                out[key] = out[key] * self.stress_multiplier
            total = total * self.stress_multiplier

        out["total"] = _r2(total)
        return out

    def estimate_leg(
        self,
        symbol: str,
        product: ProductType,
        side: SideType,
        qty: int,
        price: PriceLike,
        *,
        is_same_day_cnc: bool = False,
    ) -> Dict[str, Decimal]:
        del symbol
        if qty <= 0:
            raise ValueError(f"Quantity must be positive, got {qty}")
        dec_price = to_decimal(price)
        if dec_price <= Decimal("0"):
            raise ValueError(f"Price must be positive, got {dec_price}")
        notional = Decimal(qty) * dec_price
        raw = self._compute_leg_components(product, side, notional, is_same_day_cnc=is_same_day_cnc)
        return self._finalize_components(raw)

    def estimate_roundtrip(
        self,
        symbol: str,
        product: ProductType,
        qty: int,
        price: PriceLike,
        is_same_day_cnc: bool = False,
    ) -> RoundTripCostEstimate:
        del symbol
        if qty <= 0:
            raise ValueError(f"Quantity must be positive, got {qty}")
        dec_price = to_decimal(price)
        if dec_price <= Decimal("0"):
            raise ValueError(f"Price must be positive, got {dec_price}")

        notional = Decimal(qty) * dec_price
        buy_raw = self._compute_leg_components(product, "BUY", notional, is_same_day_cnc=is_same_day_cnc)
        sell_raw = self._compute_leg_components(product, "SELL", notional, is_same_day_cnc=is_same_day_cnc)

        combined_raw = {k: buy_raw[k] + sell_raw[k] for k in buy_raw}
        dp_component = combined_raw["dp"]

        if self.rounding_mode == "contract_note":
            combined_raw["stt"] = _r_rupee(combined_raw["stt"])
            if self.per_line_rounding:
                for key in ("brokerage", "exchange_tx", "sebi", "stamp", "gst", "dp"):
                    combined_raw[key] = _r2(combined_raw[key])
                dp_component = combined_raw["dp"]

        explicit_unscaled = sum(combined_raw.values(), Decimal("0"))
        buy_cost_unscaled = sum(buy_raw.values(), Decimal("0"))
        sell_cost_unscaled = sum(sell_raw.values(), Decimal("0"))

        total_explicit = _r2(explicit_unscaled * self.stress_multiplier)
        entry_cost = _r2(buy_cost_unscaled * self.stress_multiplier)
        exit_cost = _r2((sell_cost_unscaled - sell_raw["dp"]) * self.stress_multiplier)
        dp_scaled = _r2(dp_component * self.stress_multiplier)

        slip_inr = _r2((notional * self.est_spread_plus_slip_bps / BPS_SCALE) * self.stress_multiplier)
        total_friction = _r2(total_explicit + slip_inr)
        total_bps = ((total_friction / notional) * BPS_SCALE).quantize(PAISE, rounding=ROUND_HALF_UP)

        return RoundTripCostEstimate(
            entry_cost=entry_cost,
            exit_cost=exit_cost,
            dp_charge=dp_scaled,
            total_explicit_cost=total_explicit,
            est_spread_plus_slip=slip_inr,
            total_friction_inr=total_friction,
            total_friction_bps=total_bps,
            is_same_day_cnc=(product == "CNC" and is_same_day_cnc),
        )

    def reconcile_same_day_cnc(
        self,
        buy_fees: Dict[str, Decimal],
        sell_qty: int,
        sell_price: PriceLike,
    ) -> Dict[str, Decimal]:
        """Reclassify a same-day CNC buy+sell round-trip to intraday statutory rates.

        Returns the adjusted round-trip components (Rs 0 brokerage, Rs 0 DP, 0.025% sell STT,
        0.003% buy stamp) plus ``credit_refund`` for any excess buy-leg CNC STT/stamp reserved.
        """
        if sell_qty <= 0:
            raise ValueError(f"sell_qty must be positive, got {sell_qty}")
        dec_price = to_decimal(sell_price)
        if dec_price <= Decimal("0"):
            raise ValueError(f"sell_price must be positive, got {dec_price}")

        notional = Decimal(sell_qty) * dec_price
        intra_buy = self._compute_leg_components("CNC", "BUY", notional, is_same_day_cnc=True)
        intra_sell = self._compute_leg_components("CNC", "SELL", notional, is_same_day_cnc=True)

        adjusted = {k: intra_buy[k] + intra_sell[k] for k in intra_buy}
        if self.rounding_mode == "contract_note":
            adjusted["stt"] = _r_rupee(adjusted["stt"])
            if self.per_line_rounding:
                for key in ("brokerage", "exchange_tx", "sebi", "stamp", "gst", "dp"):
                    adjusted[key] = _r2(adjusted[key])

        total_adjusted = _r2(sum(adjusted.values(), Decimal("0")) * self.stress_multiplier)

        # Excess already accrued on the provisional delivery BUY leg (0.10% STT + 0.015% stamp).
        provisional_buy_stt = to_decimal(buy_fees.get("stt", Decimal("0")))
        provisional_buy_stamp = to_decimal(buy_fees.get("stamp", Decimal("0")))
        stt_refund = max(Decimal("0"), provisional_buy_stt - intra_buy["stt"])
        stamp_refund = max(Decimal("0"), provisional_buy_stamp - intra_buy["stamp"])
        credit_refund = _r2((stt_refund + stamp_refund) * self.stress_multiplier)

        result = {k: _r2(v * self.stress_multiplier) for k, v in adjusted.items()}
        result["dp"] = Decimal("0.00")
        result["brokerage"] = Decimal("0.00")
        result["total"] = total_adjusted
        result["credit_refund"] = credit_refund
        return result
