from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import Dict, Literal, Mapping
from zoneinfo import ZoneInfo

from app.time_utils import ensure_utc

IST = ZoneInfo("Asia/Kolkata")

SessionPhase = Literal[
    "HOLIDAY_WEEKEND",
    "CLOSED_PRE",
    "PRE_OPEN_ALL",
    "PRE_OPEN_LIMIT",
    "PRE_OPEN_MATCH_BUF",
    "CONTINUOUS_ACTIVE",
    "NO_NEW_MIS",
    "MIS_FORCE_SQUAREOFF",
    "CONTINUOUS_CNC_ONLY",
    "CLOSING_AUCTION_CAS",
    "HALTED_FROZEN",
    "CLOSED_POST",
]

# SEBI/NSE CAS initial pilot window where F&O cash continuous trading ended at 15:15 IST.
CAS_PILOT_START = date(2026, 8, 3)
CAS_PILOT_END = date(2026, 12, 4)


@dataclass(frozen=True)
class MarketHoliday:
    session_date: date
    kind: Literal["HOLIDAY", "WEEKEND", "SPECIAL_SESSION"]
    description: str = ""
    open_time_ist: time | None = None
    close_time_ist: time | None = None
    mis_squareoff_time_ist: time | None = None


@dataclass(frozen=True)
class SessionState:
    phase: SessionPhase
    trading_date_ist: str
    is_holiday: bool
    mis_entry_allowed: bool
    cnc_entry_allowed: bool
    exits_allowed: bool
    next_transition_ts: datetime
    no_new_mis_ist: str = "15:05:00"
    mis_force_squareoff_ist: str = "15:15:00"
    cas_window_end_ist: str = "15:40:00"

    def to_redis_payload(self) -> Dict[str, object]:
        return {
            "phase": self.phase,
            "trading_date_ist": self.trading_date_ist,
            "is_holiday": self.is_holiday,
            "mis_entry_allowed": self.mis_entry_allowed,
            "cnc_entry_allowed": self.cnc_entry_allowed,
            "exits_allowed": self.exits_allowed,
            "next_transition_ts": self.next_transition_ts.astimezone(timezone.utc).isoformat(),
            "no_new_mis_ist": self.no_new_mis_ist,
            "mis_force_squareoff_ist": self.mis_force_squareoff_ist,
            "cas_window_end_ist": self.cas_window_end_ist,
        }


def mwcb_halt_duration_minutes(move_pct: float, ist_time: time) -> int:
    """Return NSE index Market-Wide Circuit Breaker halt duration in minutes.

    Returns ``0`` for no halt and ``-1`` for a rest-of-day halt.
    """
    abs_move = abs(move_pct)
    if abs_move >= 20.0:
        return -1
    if abs_move >= 15.0:
        if ist_time < time(13, 0):
            return 105
        if ist_time < time(14, 0):
            return 45
        return -1
    if abs_move >= 10.0:
        if ist_time < time(13, 0):
            return 45
        if ist_time < time(14, 30):
            return 15
        return 0
    return 0


def _combine_ist_utc(d: date, t: time) -> datetime:
    return datetime.combine(d, t, tzinfo=IST).astimezone(timezone.utc)


def _subtract_minutes(t: time, minutes: int) -> time:
    anchor = datetime.combine(date(2026, 1, 1), t) - timedelta(minutes=minutes)
    return anchor.time()


class SessionFSM:
    """Late-2026 NSE + Zerodha equity session state machine.

    Encodes:
      - Sep 7, 2026 split Pre-Open (09:00-09:05 ALL, 09:05-09:10 LIMIT, 09:10-09:15 MATCH_BUF)
      - Late-2026 / Dec 7, 2026 CAS schedule (15:05 NO_NEW_MIS, 15:15 flatten, 15:25 RMS, 15:30-15:45 CAS)
      - Aug 3 - Dec 4, 2026 F&O CAS pilot replay (14:55 NO_NEW_MIS, 15:05 flatten, 15:15-15:35 CAS)
      - Holidays, weekends, Muhurat SPECIAL_SESSION overrides, and MWCB halts.
    """

    def __init__(
        self,
        *,
        holidays: Mapping[date, MarketHoliday] | None = None,
        is_fno_eligible: bool = True,
        enable_cas_pilot_replay: bool = True,
    ) -> None:
        self._holidays: Dict[date, MarketHoliday] = dict(holidays or {})
        self.is_fno_eligible = is_fno_eligible
        self.enable_cas_pilot_replay = enable_cas_pilot_replay
        self._halted_until_utc: datetime | None = None
        self._rest_of_day_halt_date: date | None = None

    def trigger_mwcb_halt(self, move_pct: float, ts: datetime) -> int:
        """Activate an MWCB halt at ``ts`` and return duration in minutes (``0`` / ``-1``)."""
        utc_ts = ensure_utc(ts)
        ist_dt = utc_ts.astimezone(IST)
        duration = mwcb_halt_duration_minutes(move_pct, ist_dt.time())
        if duration == -1:
            self._rest_of_day_halt_date = ist_dt.date()
            self._halted_until_utc = None
        elif duration > 0:
            # Includes the 15-minute reopening call auction window after the cooling halt.
            self._halted_until_utc = utc_ts + timedelta(minutes=duration)
        return duration

    def clear_halt(self) -> None:
        self._halted_until_utc = None
        self._rest_of_day_halt_date = None

    def _schedule_for_date(self, d: date, special: MarketHoliday | None) -> Dict[str, time]:
        if special and special.kind == "SPECIAL_SESSION" and special.open_time_ist and special.close_time_ist:
            open_t = special.open_time_ist
            close_t = special.close_time_ist
            sq_t = special.mis_squareoff_time_ist or _subtract_minutes(close_t, 15)
            no_new_t = _subtract_minutes(sq_t, 10)
            return {
                "pre_open_all": _subtract_minutes(open_t, 15),
                "pre_open_limit": _subtract_minutes(open_t, 10),
                "pre_open_match": _subtract_minutes(open_t, 5),
                "continuous_open": open_t,
                "no_new_mis": no_new_t,
                "mis_squareoff": sq_t,
                "cnc_only": close_t,
                "cas_start": close_t,
                "cas_end": close_t,
                "closed_post": close_t,
            }

        if self.enable_cas_pilot_replay and self.is_fno_eligible and CAS_PILOT_START <= d <= CAS_PILOT_END:
            return {
                "pre_open_all": time(9, 0),
                "pre_open_limit": time(9, 5),
                "pre_open_match": time(9, 10),
                "continuous_open": time(9, 15),
                "no_new_mis": time(14, 55),
                "mis_squareoff": time(15, 5),
                "cnc_only": time(15, 15),
                "cas_start": time(15, 15),
                "cas_end": time(15, 35),
                "closed_post": time(15, 35),
            }

        return {
            "pre_open_all": time(9, 0),
            "pre_open_limit": time(9, 5),
            "pre_open_match": time(9, 10),
            "continuous_open": time(9, 15),
            "no_new_mis": time(15, 5),
            "mis_squareoff": time(15, 15),
            "cnc_only": time(15, 25),
            "cas_start": time(15, 30),
            "cas_end": time(15, 40),
            "closed_post": time(15, 45),
        }

    def evaluate(self, ts: datetime) -> SessionState:
        """Evaluate the exact NSE/Zerodha session state at timestamp ``ts`` (UTC or IST)."""
        utc_ts = ensure_utc(ts)
        ist_dt = utc_ts.astimezone(IST)
        d = ist_dt.date()
        t = ist_dt.time()
        date_str = d.isoformat()
        next_midnight_utc = _combine_ist_utc(d + timedelta(days=1), time(0, 0))

        holiday = self._holidays.get(d)
        is_special = holiday is not None and holiday.kind == "SPECIAL_SESSION"
        is_weekend_or_holiday = (
            (d.weekday() >= 5 and not is_special)
            or (holiday is not None and holiday.kind in {"HOLIDAY", "WEEKEND"})
        )
        if is_weekend_or_holiday:
            return SessionState(
                phase="HOLIDAY_WEEKEND",
                trading_date_ist=date_str,
                is_holiday=True,
                mis_entry_allowed=False,
                cnc_entry_allowed=False,
                exits_allowed=False,
                next_transition_ts=next_midnight_utc,
            )

        sched = self._schedule_for_date(d, holiday if is_special else None)
        no_new_str = sched["no_new_mis"].strftime("%H:%M:%S")
        sq_str = sched["mis_squareoff"].strftime("%H:%M:%S")
        cas_end_str = sched["cas_end"].strftime("%H:%M:%S")

        if self._rest_of_day_halt_date == d:
            return SessionState(
                phase="CLOSED_POST",
                trading_date_ist=date_str,
                is_holiday=False,
                mis_entry_allowed=False,
                cnc_entry_allowed=False,
                exits_allowed=False,
                next_transition_ts=next_midnight_utc,
                no_new_mis_ist=no_new_str,
                mis_force_squareoff_ist=sq_str,
                cas_window_end_ist=cas_end_str,
            )

        if self._halted_until_utc is not None and utc_ts < self._halted_until_utc:
            return SessionState(
                phase="HALTED_FROZEN",
                trading_date_ist=date_str,
                is_holiday=False,
                mis_entry_allowed=False,
                cnc_entry_allowed=False,
                exits_allowed=False,
                next_transition_ts=self._halted_until_utc,
                no_new_mis_ist=no_new_str,
                mis_force_squareoff_ist=sq_str,
                cas_window_end_ist=cas_end_str,
            )

        if t < sched["pre_open_all"]:
            phase: SessionPhase = "CLOSED_PRE"
            mis_in = cnc_in = exits = False
            next_ts = _combine_ist_utc(d, sched["pre_open_all"])
        elif t < sched["pre_open_limit"]:
            phase = "PRE_OPEN_ALL"
            mis_in = cnc_in = exits = False
            next_ts = _combine_ist_utc(d, sched["pre_open_limit"])
        elif t < sched["pre_open_match"]:
            phase = "PRE_OPEN_LIMIT"
            mis_in = cnc_in = exits = False
            next_ts = _combine_ist_utc(d, sched["pre_open_match"])
        elif t < sched["continuous_open"]:
            phase = "PRE_OPEN_MATCH_BUF"
            mis_in = cnc_in = exits = False
            next_ts = _combine_ist_utc(d, sched["continuous_open"])
        elif t < sched["no_new_mis"]:
            phase = "CONTINUOUS_ACTIVE"
            mis_in = cnc_in = exits = True
            next_ts = _combine_ist_utc(d, sched["no_new_mis"])
        elif t < sched["mis_squareoff"]:
            phase = "NO_NEW_MIS"
            mis_in = False
            cnc_in = exits = True
            next_ts = _combine_ist_utc(d, sched["mis_squareoff"])
        elif t < sched["cnc_only"]:
            phase = "MIS_FORCE_SQUAREOFF"
            mis_in = False
            cnc_in = False
            exits = True
            next_ts = _combine_ist_utc(d, sched["cnc_only"])
        elif t < sched["cas_start"]:
            phase = "CONTINUOUS_CNC_ONLY"
            mis_in = False
            cnc_in = exits = True
            next_ts = _combine_ist_utc(d, sched["cas_start"])
        elif t < sched["closed_post"]:
            phase = "CLOSING_AUCTION_CAS"
            mis_in = cnc_in = exits = False
            next_ts = _combine_ist_utc(d, sched["closed_post"])
        else:
            phase = "CLOSED_POST"
            mis_in = cnc_in = exits = False
            next_ts = next_midnight_utc

        return SessionState(
            phase=phase,
            trading_date_ist=date_str,
            is_holiday=False,
            mis_entry_allowed=mis_in,
            cnc_entry_allowed=cnc_in,
            exits_allowed=exits,
            next_transition_ts=next_ts,
            no_new_mis_ist=no_new_str,
            mis_force_squareoff_ist=sq_str,
            cas_window_end_ist=cas_end_str,
        )
