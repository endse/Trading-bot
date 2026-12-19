from __future__ import annotations

from datetime import date, datetime, time, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from app.sim import (
    DEFAULT_DP_CHARGE_FEMALE,
    DEFAULT_DP_CHARGE_MALE,
    MarketHoliday,
    RMS_AUTO_SQUAREOFF_CHARGE,
    SessionFSM,
    ZerodhaNSECostModel,
    is_valid_tick_price,
    mwcb_halt_duration_minutes,
    quantize_price,
    resolve_tick_size,
    tick_size_for_price,
    to_decimal,
)

IST = ZoneInfo("Asia/Kolkata")


def _ist(y: int, m: int, d: int, hh: int, mm: int, ss: int = 0) -> datetime:
    return datetime(y, m, d, hh, mm, ss, tzinfo=IST)


# ---------------------------------------------------------------------------
# 1. Tick Size & Decimal Quantization Tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("price", "expected_tick"),
    [
        ("49.99", "0.01"),
        ("249.99", "0.01"),
        ("250.00", "0.05"),
        ("850.00", "0.05"),
        ("1000.00", "0.05"),
        ("1000.05", "0.10"),
        ("2685.55", "0.10"),
        ("5000.00", "0.10"),
        ("5000.50", "0.50"),
        ("10000.00", "0.50"),
        ("10001.00", "1.00"),
        ("20000.00", "1.00"),
        ("20005.00", "5.00"),
    ],
)
def test_nse_equity_tick_size_tiers(price: str, expected_tick: str):
    assert tick_size_for_price(price) == Decimal(expected_tick)


def test_index_option_tick_and_override_resolution():
    assert tick_size_for_price("2685.55", instrument_type="OPTIDX") == Decimal("0.05")
    overrides = {"RELIANCE": Decimal("0.10"), "SBIN": "0.05"}
    assert resolve_tick_size("reliance", 2650.0, tick_overrides=overrides) == Decimal("0.10")
    assert resolve_tick_size("sbin", 820.0, tick_overrides=overrides) == Decimal("0.05")
    # Unlisted symbol falls back to price-band schedule
    assert resolve_tick_size("ITC", 450.0, tick_overrides=overrides) == Decimal("0.05")


def test_quantize_price_exact_decimal_no_float_drift():
    # Binary float 2685.55 must quantize cleanly to 0.10 grid
    assert quantize_price(Decimal("2685.55"), tick_size=Decimal("0.10"), side="BUY") == Decimal("2685.50")
    assert quantize_price(Decimal("2685.55"), tick_size=Decimal("0.10"), side="SELL") == Decimal("2685.60")
    assert quantize_price(2685.55, side="BUY") == Decimal("2685.50")
    assert quantize_price(2685.55, side="SELL") == Decimal("2685.60")
    assert quantize_price(Decimal("2685.55"), tick_size=Decimal("0.10"), side="NEAREST") == Decimal("2685.60")
    assert is_valid_tick_price(Decimal("2685.50"), Decimal("0.10")) is True
    assert is_valid_tick_price(Decimal("2685.55"), Decimal("0.10")) is False
    assert is_valid_tick_price(Decimal("0.00"), Decimal("0.10")) is False
    assert to_decimal(2685.5) == Decimal("2685.5")


@pytest.mark.parametrize("bad_price", [0, -10.5, float("nan"), float("inf"), True, "abc"])
def test_tick_helpers_reject_invalid_inputs(bad_price):
    with pytest.raises(ValueError):
        quantize_price(bad_price, tick_size=Decimal("0.10"))


# ---------------------------------------------------------------------------
# 2. ZerodhaNSECostModel Canonical 2026 Benchmarks
# ---------------------------------------------------------------------------


def test_mis_canonical_benchmarks_exact_and_contract_note():
    exact = ZerodhaNSECostModel(rounding_mode="exact")
    cn = ZerodhaNSECostModel(rounding_mode="contract_note", per_line_rounding=False)
    cn_line = ZerodhaNSECostModel(rounding_mode="contract_note", per_line_rounding=True)

    # MIS @ Rs 25,000
    assert exact.estimate_roundtrip("RELIANCE", "MIS", 10, Decimal("2500")).total_explicit_cost == Decimal("26.57")
    assert cn.estimate_roundtrip("RELIANCE", "MIS", 10, Decimal("2500")).total_explicit_cost == Decimal("26.32")
    assert cn_line.estimate_roundtrip("RELIANCE", "MIS", 10, Decimal("2500")).total_explicit_cost == Decimal("26.33")

    # MIS @ Rs 1,00,000
    assert exact.estimate_roundtrip("RELIANCE", "MIS", 40, Decimal("2500")).total_explicit_cost == Decimal("82.68")
    assert cn.estimate_roundtrip("RELIANCE", "MIS", 40, Decimal("2500")).total_explicit_cost == Decimal("82.68")

    # MIS @ Rs 5,00,000
    assert exact.estimate_roundtrip("RELIANCE", "MIS", 200, Decimal("2500")).total_explicit_cost == Decimal("224.61")
    assert cn.estimate_roundtrip("RELIANCE", "MIS", 200, Decimal("2500")).total_explicit_cost == Decimal("224.61")


def test_cnc_canonical_benchmarks_and_same_day_reconciliation():
    exact_male = ZerodhaNSECostModel(rounding_mode="exact", dp_charge=DEFAULT_DP_CHARGE_MALE)
    cn_male = ZerodhaNSECostModel(rounding_mode="contract_note", per_line_rounding=True, dp_charge=DEFAULT_DP_CHARGE_MALE)
    exact_fem = ZerodhaNSECostModel(rounding_mode="exact", dp_charge=DEFAULT_DP_CHARGE_FEMALE)
    cn_fem = ZerodhaNSECostModel(rounding_mode="contract_note", per_line_rounding=True, dp_charge=DEFAULT_DP_CHARGE_FEMALE)

    # Overnight CNC @ Rs 25,000
    assert exact_male.estimate_roundtrip("RELIANCE", "CNC", 10, Decimal("2500")).total_explicit_cost == Decimal("70.96")
    assert cn_male.estimate_roundtrip("RELIANCE", "CNC", 10, Decimal("2500")).total_explicit_cost == Decimal("70.97")
    assert exact_fem.estimate_roundtrip("RELIANCE", "CNC", 10, Decimal("2500")).total_explicit_cost == Decimal("70.67")
    assert cn_fem.estimate_roundtrip("RELIANCE", "CNC", 10, Decimal("2500")).total_explicit_cost == Decimal("70.68")

    # Overnight CNC @ Rs 1,00,000
    assert exact_male.estimate_roundtrip("RELIANCE", "CNC", 40, Decimal("2500")).total_explicit_cost == Decimal("237.82")
    assert cn_male.estimate_roundtrip("RELIANCE", "CNC", 40, Decimal("2500")).total_explicit_cost == Decimal("237.82")

    # Same-day CNC reclassification: Rs 0 brokerage, Rs 0 DP, 0.025% sell STT, 0.003% buy stamp
    buy_leg = exact_male.estimate_leg("RELIANCE", "CNC", "BUY", 40, Decimal("2500"))
    rec = exact_male.reconcile_same_day_cnc(buy_leg, 40, Decimal("2500"))
    assert rec["dp"] == Decimal("0.00")
    assert rec["brokerage"] == Decimal("0.00")
    assert rec["stt"] == Decimal("25.00")
    assert rec["stamp"] == Decimal("3.00")
    # Refund = (100 - 0) STT + (15 - 3) stamp = Rs 112.00
    assert rec["credit_refund"] == Decimal("112.00")

    same_day_est = exact_male.estimate_roundtrip("RELIANCE", "CNC", 40, Decimal("2500"), is_same_day_cnc=True)
    assert same_day_est.is_same_day_cnc is True
    assert same_day_est.dp_charge == Decimal("0.00")
    assert rec["total"] == same_day_est.total_explicit_cost


def test_budget_2026_fno_versioning_and_stress_multiplier():
    pre = ZerodhaNSECostModel(rounding_mode="exact", effective_date=date(2026, 3, 31))
    post = ZerodhaNSECostModel(rounding_mode="exact", effective_date=date(2026, 4, 1))

    # Post-Apr 2026 FUT @ Rs 5,00,000 and OPT @ Rs 1,00,000
    assert post.estimate_roundtrip("NIFTYFUT", "FUT", 200, Decimal("2500")).total_explicit_cost == Decimal("329.97")
    assert post.estimate_roundtrip("NIFTYOPT", "OPT", 100, Decimal("1000")).total_explicit_cost == Decimal("284.29")
    # Pre-Apr 2026 STT was lower (0.02% vs 0.05% FUT; 0.10% vs 0.15% OPT)
    assert pre.estimate_roundtrip("NIFTYFUT", "FUT", 200, Decimal("2500")).total_explicit_cost < Decimal("329.97")
    assert pre.estimate_roundtrip("NIFTYOPT", "OPT", 100, Decimal("1000")).total_explicit_cost < Decimal("284.29")

    # Stress multiplier scales total friction and BPS linearly
    stressed = ZerodhaNSECostModel(rounding_mode="exact", stress_multiplier="1.5", est_spread_plus_slip_bps="4")
    base = ZerodhaNSECostModel(rounding_mode="exact", stress_multiplier="1.0", est_spread_plus_slip_bps="4")
    s_est = stressed.estimate_roundtrip("RELIANCE", "MIS", 40, Decimal("2500"))
    b_est = base.estimate_roundtrip("RELIANCE", "MIS", 40, Decimal("2500"))
    assert s_est.total_friction_inr == Decimal("184.02")
    assert s_est.total_friction_inr > b_est.total_friction_inr
    assert RMS_AUTO_SQUAREOFF_CHARGE == Decimal("59.00")


# ---------------------------------------------------------------------------
# 3. Late-2026 NSE SessionFSM Tests
# ---------------------------------------------------------------------------


def test_session_fsm_standard_dec_2026_weekday_transitions():
    fsm = SessionFSM()
    # Monday, Dec 21, 2026 (post-Dec 7 CAS schedule)
    cases = [
        (_ist(2026, 12, 21, 8, 30), "CLOSED_PRE", False, False, False),
        (_ist(2026, 12, 21, 9, 0), "PRE_OPEN_ALL", False, False, False),
        (_ist(2026, 12, 21, 9, 5), "PRE_OPEN_LIMIT", False, False, False),
        (_ist(2026, 12, 21, 9, 10), "PRE_OPEN_MATCH_BUF", False, False, False),
        (_ist(2026, 12, 21, 9, 15), "CONTINUOUS_ACTIVE", True, True, True),
        (_ist(2026, 12, 21, 15, 5), "NO_NEW_MIS", False, True, True),
        (_ist(2026, 12, 21, 15, 15), "MIS_FORCE_SQUAREOFF", False, False, True),
        (_ist(2026, 12, 21, 15, 25), "CONTINUOUS_CNC_ONLY", False, True, True),
        (_ist(2026, 12, 21, 15, 30), "CLOSING_AUCTION_CAS", False, False, False),
        (_ist(2026, 12, 21, 15, 45), "CLOSED_POST", False, False, False),
    ]
    for ts, expected_phase, mis_ok, cnc_ok, exit_ok in cases:
        st = fsm.evaluate(ts)
        assert st.phase == expected_phase, f"Mismatch at {ts.isoformat()}"
        assert st.mis_entry_allowed is mis_ok
        assert st.cnc_entry_allowed is cnc_ok
        assert st.exits_allowed is exit_ok
        assert st.next_transition_ts.tzinfo == timezone.utc
        assert st.to_redis_payload()["phase"] == expected_phase


def test_session_fsm_aug_dec_2026_cas_pilot_replay():
    fsm = SessionFSM(is_fno_eligible=True, enable_cas_pilot_replay=True)
    # Tuesday, Oct 20, 2026 falls inside Aug 3 – Dec 4, 2026 F&O CAS pilot
    st_active = fsm.evaluate(_ist(2026, 10, 20, 14, 54))
    assert st_active.phase == "CONTINUOUS_ACTIVE"
    assert st_active.no_new_mis_ist == "14:55:00"
    assert st_active.mis_force_squareoff_ist == "15:05:00"
    assert st_active.cas_window_end_ist == "15:35:00"

    assert fsm.evaluate(_ist(2026, 10, 20, 14, 55)).phase == "NO_NEW_MIS"
    assert fsm.evaluate(_ist(2026, 10, 20, 15, 5)).phase == "MIS_FORCE_SQUAREOFF"
    assert fsm.evaluate(_ist(2026, 10, 20, 15, 15)).phase == "CLOSING_AUCTION_CAS"
    assert fsm.evaluate(_ist(2026, 10, 20, 15, 35)).phase == "CLOSED_POST"

    # Non-F&O symbol stays on standard continuous schedule
    non_fno = SessionFSM(is_fno_eligible=False, enable_cas_pilot_replay=True)
    assert non_fno.evaluate(_ist(2026, 10, 20, 15, 0)).phase == "CONTINUOUS_ACTIVE"


def test_session_fsm_weekend_holiday_muhurat_and_mwcb():
    holidays = {
        date(2026, 12, 25): MarketHoliday(date(2026, 12, 25), "HOLIDAY", "Christmas"),
        date(2026, 11, 8): MarketHoliday(
            date(2026, 11, 8),
            "SPECIAL_SESSION",
            "Diwali Muhurat",
            open_time_ist=time(18, 0),
            close_time_ist=time(19, 0),
            mis_squareoff_time_ist=time(18, 45),
        ),
    }
    fsm = SessionFSM(holidays=holidays)

    # Saturday Dec 19, 2026
    sat = fsm.evaluate(_ist(2026, 12, 19, 11, 0))
    assert sat.phase == "HOLIDAY_WEEKEND"
    assert sat.is_holiday is True

    # Christmas holiday (Friday)
    xmas = fsm.evaluate(_ist(2026, 12, 25, 10, 0))
    assert xmas.phase == "HOLIDAY_WEEKEND"
    assert xmas.is_holiday is True

    # Sunday Muhurat special session overrides weekend rule
    assert fsm.evaluate(_ist(2026, 11, 8, 17, 45)).phase == "PRE_OPEN_ALL"
    assert fsm.evaluate(_ist(2026, 11, 8, 18, 10)).phase == "CONTINUOUS_ACTIVE"
    assert fsm.evaluate(_ist(2026, 11, 8, 18, 35)).phase == "NO_NEW_MIS"
    assert fsm.evaluate(_ist(2026, 11, 8, 18, 45)).phase == "MIS_FORCE_SQUAREOFF"
    assert fsm.evaluate(_ist(2026, 11, 8, 19, 0)).phase == "CLOSED_POST"

    # MWCB duration table
    assert mwcb_halt_duration_minutes(10.0, time(11, 0)) == 45
    assert mwcb_halt_duration_minutes(10.0, time(13, 30)) == 15
    assert mwcb_halt_duration_minutes(10.0, time(14, 30)) == 0
    assert mwcb_halt_duration_minutes(-15.0, time(11, 0)) == 105
    assert mwcb_halt_duration_minutes(-15.0, time(13, 30)) == 45
    assert mwcb_halt_duration_minutes(-15.0, time(14, 0)) == -1
    assert mwcb_halt_duration_minutes(20.0, time(10, 0)) == -1

    # Active MWCB halt freezes trading and clears cleanly
    assert fsm.trigger_mwcb_halt(10.2, _ist(2026, 12, 21, 11, 0)) == 45
    assert fsm.evaluate(_ist(2026, 12, 21, 11, 20)).phase == "HALTED_FROZEN"
    assert fsm.evaluate(_ist(2026, 12, 21, 11, 45)).phase == "CONTINUOUS_ACTIVE"
    fsm.clear_halt()
    assert fsm.trigger_mwcb_halt(-20.1, _ist(2026, 12, 21, 10, 0)) == -1
    assert fsm.evaluate(_ist(2026, 12, 21, 12, 0)).phase == "CLOSED_POST"
