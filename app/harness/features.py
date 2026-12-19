from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from statistics import median
from typing import Deque, Dict, Mapping, Protocol
from zoneinfo import ZoneInfo

from app.harness.events import DecimalCandle, FeatureSnapshot, MarketEvent
from app.models import Tick
from app.sim.tick_size import PriceLike, resolve_tick_size, to_decimal
from app.time_utils import ensure_utc

IST = ZoneInfo("Asia/Kolkata")
BPS_SCALE = Decimal("10000")
FOUR_DP = Decimal("0.0001")
TWO_DP = Decimal("0.01")


class FeatureEngine(Protocol):
    """Single shared stateful ring-buffer feature computer per run."""

    def update(self, event: MarketEvent) -> FeatureSnapshot | None: ...


@dataclass
class _SymbolState:
    bars: Dict[str, Deque[DecimalCandle]] = field(default_factory=dict)
    spread_history: Deque[Decimal] = field(default_factory=lambda: deque(maxlen=200))
    ltp: Decimal = Decimal("0")
    bid: Decimal = Decimal("0")
    ask: Decimal = Decimal("0")
    session_date_ist: date | None = None
    cum_pv: Decimal = Decimal("0")
    cum_pv2: Decimal = Decimal("0")
    cum_vol: int = 0


def _compute_atr_14(bars: Deque[DecimalCandle]) -> Decimal:
    if not bars:
        return Decimal("0")
    window = list(bars)[-15:]
    trs: list[Decimal] = []
    for idx, bar in enumerate(window):
        if idx == 0:
            tr = bar.high - bar.low
        else:
            prev_close = window[idx - 1].close
            tr = max(bar.high - bar.low, abs(bar.high - prev_close), abs(bar.low - prev_close))
        trs.append(tr)
    return (sum(trs, Decimal("0")) / Decimal(len(trs))).quantize(FOUR_DP, rounding=ROUND_HALF_UP)


def _compute_rsi_norm(bars: Deque[DecimalCandle], period: int = 14) -> float:
    if len(bars) < 2:
        return 0.0
    closes = [float(b.close) for b in list(bars)[-(period + 1) :]]
    gains = 0.0
    losses = 0.0
    for prev, curr in zip(closes[:-1], closes[1:]):
        diff = curr - prev
        if diff >= 0.0:
            gains += diff
        else:
            losses += -diff
    if gains == 0.0 and losses == 0.0:
        return 0.0
    if losses == 0.0:
        return 1.0
    rs = gains / losses
    rsi = 100.0 - (100.0 / (1.0 + rs))
    return max(-1.0, min(1.0, (rsi - 50.0) / 50.0))


def _compute_rel_vol(bars: Deque[DecimalCandle], lookback: int = 20) -> float:
    if len(bars) < 2:
        return 1.0
    recent = list(bars)[-lookback:]
    baseline = [b.volume for b in recent[:-1] if b.volume > 0]
    if not baseline:
        return 1.0
    avg_vol = sum(baseline) / len(baseline)
    return float(recent[-1].volume / avg_vol) if avg_vol > 0 else 1.0


def _compute_vols(bars: Deque[DecimalCandle]) -> tuple[float, float, float]:
    """Return (realized_vol_30m, sigma_ann, vol_zscore) from log returns."""
    if len(bars) < 3:
        return 0.0, 0.0, 0.0
    closes = [float(b.close) for b in list(bars)[-60:] if b.close > 0]
    rets = [math.log(c2 / c1) for c1, c2 in zip(closes[:-1], closes[1:]) if c1 > 0 and c2 > 0]
    if not rets:
        return 0.0, 0.0, 0.0
    recent_6 = rets[-6:]
    mean_r = sum(recent_6) / len(recent_6)
    var_6 = sum((r - mean_r) ** 2 for r in recent_6) / len(recent_6)
    realized_30m = math.sqrt(var_6)

    mean_all = sum(rets) / len(rets)
    var_all = sum((r - mean_all) ** 2 for r in rets) / len(rets)
    std_all = math.sqrt(var_all)
    # 75 five-minute bars/session * 252 NSE trading days
    sigma_ann = std_all * math.sqrt(75.0 * 252.0)

    if std_all <= 1e-12:
        vol_z = 0.0
    else:
        vol_z = (abs(rets[-1]) - (sum(abs(r) for r in rets) / len(rets))) / std_all
    return realized_30m, sigma_ann, vol_z


class OHLCVFeatureEngine:
    """Causal v1_ohlcv feature engine (strictly zero-lookahead, L2 fields None)."""

    def __init__(
        self,
        *,
        max_bars: int = 200,
        primary_timeframe: str = "5m",
        tick_overrides: Mapping[str, PriceLike] | None = None,
    ) -> None:
        self.max_bars = max(20, max_bars)
        self.primary_timeframe = primary_timeframe
        self.tick_overrides = dict(tick_overrides or {})
        self._states: Dict[str, _SymbolState] = {}

    def _state_for(self, symbol: str) -> _SymbolState:
        sym = symbol.strip().upper()
        st = self._states.get(sym)
        if st is None:
            st = _SymbolState()
            self._states[sym] = st
        return st

    def _reset_vwap_if_new_session(self, st: _SymbolState, ts_utc) -> None:
        ist_day = ensure_utc(ts_utc).astimezone(IST).date()
        if st.session_date_ist != ist_day:
            st.session_date_ist = ist_day
            st.cum_pv = Decimal("0")
            st.cum_pv2 = Decimal("0")
            st.cum_vol = 0

    def _spread_bps(self, bid: Decimal, ask: Decimal, ltp: Decimal) -> Decimal:
        if bid <= 0 or ask <= 0 or ltp <= 0:
            return Decimal("0")
        mid = (bid + ask) / Decimal("2")
        if mid <= 0:
            return Decimal("0")
        return (((ask - bid) / mid) * BPS_SCALE).quantize(TWO_DP, rounding=ROUND_HALF_UP)

    def _build_snapshot(self, symbol: str, st: _SymbolState, ts_utc) -> FeatureSnapshot:
        bars_ready = {tf: dq[-1] for tf, dq in st.bars.items() if dq}
        atr_14 = {tf: _compute_atr_14(dq) for tf, dq in st.bars.items() if dq}

        primary_dq = st.bars.get(self.primary_timeframe)
        if not primary_dq and st.bars:
            primary_dq = next(iter(st.bars.values()))

        if primary_dq:
            realized_30m, sigma_ann, vol_z = _compute_vols(primary_dq)
            rsi_norm = _compute_rsi_norm(primary_dq)
            rel_vol = _compute_rel_vol(primary_dq)
        else:
            realized_30m = sigma_ann = vol_z = rsi_norm = 0.0
            rel_vol = 1.0

        spread_bps = self._spread_bps(st.bid, st.ask, st.ltp)
        median_spread = (
            Decimal(str(median(st.spread_history))).quantize(TWO_DP, rounding=ROUND_HALF_UP)
            if st.spread_history
            else spread_bps
        )

        if st.cum_vol > 0:
            vwap = (st.cum_pv / Decimal(st.cum_vol)).quantize(FOUR_DP, rounding=ROUND_HALF_UP)
            mean_sq = st.cum_pv2 / Decimal(st.cum_vol)
            var_dec = max(Decimal("0"), mean_sq - (vwap * vwap))
            std_val = math.sqrt(float(var_dec))
            vwap_z = float((st.ltp - vwap) / Decimal(str(std_val))) if std_val > 1e-9 else 0.0
        else:
            vwap = st.ltp
            vwap_z = 0.0

        tick = resolve_tick_size(symbol, st.ltp if st.ltp > 0 else Decimal("100"), tick_overrides=self.tick_overrides)

        return FeatureSnapshot(
            feature_schema="v1_ohlcv",
            ts=ensure_utc(ts_utc),
            symbol=symbol,
            ltp=st.ltp,
            bid=st.bid,
            ask=st.ask,
            spread_bps=spread_bps,
            median_spread_bps=median_spread,
            tick_size=tick,
            bars_ready=bars_ready,
            atr_14=atr_14,
            sigma_ann=sigma_ann,
            realized_vol_30m=realized_30m,
            vol_zscore=vol_z,
            vwap_intraday=vwap,
            vwap_zscore=vwap_z,
            rsi_norm=rsi_norm,
            rel_vol=rel_vol,
        )

    def update(self, event: MarketEvent) -> FeatureSnapshot | None:
        if event.kind == "TICK" and isinstance(event.payload, Tick):
            tick = event.payload
            sym = tick.symbol.strip().upper()
            st = self._state_for(sym)
            self._reset_vwap_if_new_session(st, event.ts)

            st.ltp = to_decimal(tick.ltp)
            if tick.bid is not None:
                st.bid = to_decimal(tick.bid)
            if tick.ask is not None:
                st.ask = to_decimal(tick.ask)

            sp = self._spread_bps(st.bid, st.ask, st.ltp)
            if st.bid > 0 and st.ask > 0:
                st.spread_history.append(sp)

            vol_delta = tick.volume_delta if tick.volume_delta is not None else 0
            if vol_delta > 0 and st.ltp > 0:
                st.cum_pv += st.ltp * Decimal(vol_delta)
                st.cum_pv2 += (st.ltp * st.ltp) * Decimal(vol_delta)
                st.cum_vol += vol_delta
            return self._build_snapshot(sym, st, event.ts)

        if event.kind == "BAR_CLOSE" and isinstance(event.payload, DecimalCandle):
            bar = event.payload
            sym = bar.symbol.strip().upper()
            st = self._state_for(sym)
            self._reset_vwap_if_new_session(st, bar.ts)

            dq = st.bars.setdefault(bar.timeframe, deque(maxlen=self.max_bars))
            dq.append(bar)
            st.ltp = bar.close
            # Update session VWAP from primary timeframe (or single available timeframe) to prevent double-counting.
            if bar.timeframe == self.primary_timeframe or self.primary_timeframe not in st.bars:
                typical = (bar.high + bar.low + bar.close) / Decimal("3")
                if bar.volume > 0:
                    st.cum_pv += typical * Decimal(bar.volume)
                    st.cum_pv2 += (typical * typical) * Decimal(bar.volume)
                    st.cum_vol += bar.volume
            return self._build_snapshot(sym, st, bar.ts)

        return None
