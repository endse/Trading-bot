from __future__ import annotations

from collections import deque
from datetime import date, time
from decimal import Decimal
from statistics import median
from typing import Deque, Dict, Literal
from uuid import NAMESPACE_OID, uuid5
from zoneinfo import ZoneInfo

from app.harness.events import DecimalCandle, FeatureSnapshot, MarketEvent, OrderIntent, PortfolioView, RegimeSnapshot
from app.harness.genome import NicheTarget, Policy, StrategyGenome
from app.sim.tick_size import quantize_price, resolve_tick_size
from app.time_utils import ensure_utc

IST = ZoneInfo("Asia/Kolkata")
BPS_SCALE = Decimal("10000")
DEFAULT_TOKENS: Dict[str, int] = {
    "RELIANCE": 738561,
    "HDFCBANK": 341249,
    "ICICIBANK": 1270529,
    "INFY": 408065,
    "TCS": 2953217,
    "SBIN": 779521,
    "ITC": 424961,
    "LT": 2939649,
    "AXISBANK": 1510401,
    "BHARTIARTL": 2714625,
}


def _build_long_intent(
    *,
    bot_id: str,
    genome: StrategyGenome,
    features: FeatureSnapshot,
    token: int,
    reason: str,
    default_qty: int = 10,
) -> OrderIntent | None:
    ltp = features.ltp
    if ltp <= Decimal("0"):
        return None
    sym = features.symbol.upper()
    tick_sz = resolve_tick_size(sym, ltp)
    atr = features.atr_14.get("5m") or features.atr_14.get("1m") or (ltp * Decimal("0.005"))
    if atr <= Decimal("0"):
        atr = ltp * Decimal("0.005")

    max_sl_dist = ltp * Decimal("0.009")
    raw_sl_dist = max(tick_sz * Decimal("2"), atr * Decimal(str(genome.risk_overrides.sl_atr_mult)))
    sl_dist = min(max_sl_dist, raw_sl_dist)
    sl_px = quantize_price(max(tick_sz, ltp - sl_dist), tick_size=tick_sz, side="BUY")
    if sl_px >= ltp:
        return None

    tp_dist = max(sl_dist * Decimal("2.0"), atr * Decimal(str(genome.risk_overrides.tp_atr_mult)))
    tp_px = quantize_price(ltp + tp_dist, tick_size=tick_sz, side="SELL")
    edge_bps = (((tp_px - ltp) / ltp) * BPS_SCALE).quantize(Decimal("0.01"))
    entry_limit = quantize_price(ltp, tick_size=tick_sz, side="BUY")

    return OrderIntent(
        bot_id=bot_id,
        genome_id=genome.genome_id,
        symbol=sym,
        instrument_token=token,
        product=genome.product,
        side="BUY",
        order_type="LIMIT",
        tif="DAY",
        qty=default_qty,
        limit_price=entry_limit,
        trigger_price=None,
        stop_loss_price=sl_px,
        take_profit_price=tp_px,
        expected_edge_bps=edge_bps,
        reason=reason,
        ts=features.ts,
    )


class CashOnlyPolicy:
    """Permanent zero-trade CASH sentinel baseline."""

    def __init__(self, genome: StrategyGenome, bot_id: str = "cash-only") -> None:
        self.genome = genome
        self.bot_id = bot_id

    def on_event(
        self,
        event: MarketEvent,
        features: FeatureSnapshot,
        portfolio: PortfolioView,
        regime: RegimeSnapshot | None,
    ) -> list[OrderIntent]:
        del event, features, portfolio, regime
        return []


class VWAPReversionPolicy:
    """Mean-reversion long entry when intraday price dips below VWAP with oversold RSI."""

    def __init__(self, genome: StrategyGenome, bot_id: str = "vwap-rev") -> None:
        self.genome = genome
        self.bot_id = bot_id

    def on_event(
        self,
        event: MarketEvent,
        features: FeatureSnapshot,
        portfolio: PortfolioView,
        regime: RegimeSnapshot | None,
    ) -> list[OrderIntent]:
        del regime
        if event.kind != "BAR_CLOSE" or not isinstance(event.payload, DecimalCandle):
            return []
        sym = features.symbol.upper()
        if sym not in self.genome.symbols or sym in portfolio.positions:
            return []
        if features.vwap_zscore <= -self.genome.entry_threshold and features.rsi_norm <= -0.15:
            intent = _build_long_intent(
                bot_id=self.bot_id,
                genome=self.genome,
                features=features,
                token=event.payload.instrument_token,
                reason=f"vwap_reversion z={features.vwap_zscore:.2f} rsi={features.rsi_norm:.2f}",
            )
            return [intent] if intent is not None else []
        return []


class ORBBreakoutPolicy:
    """Opening-range breakout over the first 15m (09:15-09:30 IST) per symbol/day."""

    def __init__(self, genome: StrategyGenome, bot_id: str = "orb-break") -> None:
        self.genome = genome
        self.bot_id = bot_id
        self._orb_date: Dict[str, date] = {}
        self._orb_high: Dict[str, Decimal] = {}
        self._orb_low: Dict[str, Decimal] = {}
        self._broken_today: set[tuple[str, date]] = set()

    def on_event(
        self,
        event: MarketEvent,
        features: FeatureSnapshot,
        portfolio: PortfolioView,
        regime: RegimeSnapshot | None,
    ) -> list[OrderIntent]:
        del regime
        if event.kind != "BAR_CLOSE" or not isinstance(event.payload, DecimalCandle):
            return []
        bar = event.payload
        sym = bar.symbol.upper()
        if sym not in self.genome.symbols:
            return []
        ist_dt = ensure_utc(bar.ts).astimezone(IST)
        ist_day = ist_dt.date()
        if self._orb_date.get(sym) != ist_day:
            self._orb_date[sym] = ist_day
            self._orb_high[sym] = bar.high
            self._orb_low[sym] = bar.low
            return []
        if ist_dt.time() < time(9, 30):
            self._orb_high[sym] = max(self._orb_high[sym], bar.high)
            self._orb_low[sym] = min(self._orb_low[sym], bar.low)
            return []
        if sym in portfolio.positions or (sym, ist_day) in self._broken_today:
            return []
        if bar.close > self._orb_high[sym] and features.rel_vol >= 1.1:
            self._broken_today.add((sym, ist_day))
            intent = _build_long_intent(
                bot_id=self.bot_id,
                genome=self.genome,
                features=features,
                token=bar.instrument_token,
                reason=f"orb_breakout close={bar.close} orb_high={self._orb_high[sym]}",
            )
            return [intent] if intent is not None else []
        return []


class EMAPullbackPolicy:
    """Causal EMA-9 / EMA-21 trend pullback long policy."""

    def __init__(self, genome: StrategyGenome, bot_id: str = "ema-pullback") -> None:
        self.genome = genome
        self.bot_id = bot_id
        self._ema9: Dict[str, float] = {}
        self._ema21: Dict[str, float] = {}

    def on_event(
        self,
        event: MarketEvent,
        features: FeatureSnapshot,
        portfolio: PortfolioView,
        regime: RegimeSnapshot | None,
    ) -> list[OrderIntent]:
        del regime
        if event.kind != "BAR_CLOSE" or not isinstance(event.payload, DecimalCandle):
            return []
        bar = event.payload
        sym = bar.symbol.upper()
        if sym not in self.genome.symbols:
            return []
        price = float(bar.close)
        if sym not in self._ema9:
            self._ema9[sym] = price
            self._ema21[sym] = price
            return []
        ema9 = (2.0 / 10.0) * price + (1.0 - 2.0 / 10.0) * self._ema9[sym]
        ema21 = (2.0 / 22.0) * price + (1.0 - 2.0 / 22.0) * self._ema21[sym]
        self._ema9[sym] = ema9
        self._ema21[sym] = ema21

        if sym in portfolio.positions:
            return []
        if ema9 > ema21 and float(bar.low) <= ema9 <= price and features.rsi_norm > -0.1:
            intent = _build_long_intent(
                bot_id=self.bot_id,
                genome=self.genome,
                features=features,
                token=bar.instrument_token,
                reason=f"ema_pullback ema9={ema9:.2f} ema21={ema21:.2f}",
            )
            return [intent] if intent is not None else []
        return []


class VolCompressionBreakPolicy:
    """Buys upside breakouts following ATR volatility compression."""

    def __init__(self, genome: StrategyGenome, bot_id: str = "vol-comp-break") -> None:
        self.genome = genome
        self.bot_id = bot_id
        self._atr_hist: Dict[str, Deque[float]] = {}
        self._prev_high: Dict[str, Decimal] = {}

    def on_event(
        self,
        event: MarketEvent,
        features: FeatureSnapshot,
        portfolio: PortfolioView,
        regime: RegimeSnapshot | None,
    ) -> list[OrderIntent]:
        del regime
        if event.kind != "BAR_CLOSE" or not isinstance(event.payload, DecimalCandle):
            return []
        bar = event.payload
        sym = bar.symbol.upper()
        if sym not in self.genome.symbols:
            return []
        atr_dec = features.atr_14.get(bar.timeframe) or Decimal("0")
        atr_f = float(atr_dec)
        hist = self._atr_hist.setdefault(sym, deque(maxlen=30))
        prev_high = self._prev_high.get(sym)
        self._prev_high[sym] = bar.high
        if atr_f <= 0.0 or prev_high is None or len(hist) < 5:
            if atr_f > 0.0:
                hist.append(atr_f)
            return []
        med_atr = median(hist)
        hist.append(atr_f)
        if sym in portfolio.positions:
            return []
        if med_atr > 0.0 and (atr_f / med_atr) < 0.85 and bar.close > prev_high and features.rel_vol >= 1.0:
            intent = _build_long_intent(
                bot_id=self.bot_id,
                genome=self.genome,
                features=features,
                token=bar.instrument_token,
                reason=f"vol_compression_break atr_ratio={atr_f/med_atr:.2f}",
            )
            return [intent] if intent is not None else []
        return []


def build_baseline_policy(genome: StrategyGenome, bot_id: str = "bot-1") -> Policy:
    fam = genome.primary_family
    if fam == "vwap_reversion":
        return VWAPReversionPolicy(genome, bot_id=bot_id)
    if fam == "orb_breakout":
        return ORBBreakoutPolicy(genome, bot_id=bot_id)
    if fam == "ema_pullback":
        return EMAPullbackPolicy(genome, bot_id=bot_id)
    if fam == "vol_compression_break":
        return VolCompressionBreakPolicy(genome, bot_id=bot_id)
    return CashOnlyPolicy(genome, bot_id=bot_id)


def default_mvp_baseline_genomes(
    symbols: tuple[str, ...] = ("RELIANCE", "HDFCBANK", "ICICIBANK", "INFY", "TCS"),
    product: Literal["MIS", "CNC"] = "MIS",
) -> list[StrategyGenome]:
    horizon = "MIS_5M" if product == "MIS" else "CNC_SWING"
    specs: list[tuple[str, str, str, dict[str, float], float]] = [
        ("vwap_reversion", "VWAP Reversion Baseline", "MEANREV_LOWVOL", {"vwap_zscore": -0.6, "rsi_norm": -0.4}, 1.0),
        ("orb_breakout", "ORB 15m Breakout Baseline", "TREND_LOWVOL", {"orb_z": 0.7, "rel_vol": 0.3}, 1.0),
        ("ema_pullback", "EMA 9/21 Pullback Baseline", "TREND_LOWVOL", {"ema_diff": 0.6, "rsi_norm": 0.4}, 0.8),
        ("vol_compression_break", "Volatility Compression Break", "TREND_HIGHVOL", {"atr_ratio": -0.5, "rel_vol": 0.5}, 1.0),
        ("cash_only", "CASH_ONLY Sentinel Baseline", "CHOP_FLAT", {}, 1.0),
    ]
    genomes: list[StrategyGenome] = []
    for fam, name, regime, weights, entry_th in specs:
        gid = uuid5(NAMESPACE_OID, f"tb:mvp:baseline:{fam}:{product}")
        genomes.append(
            StrategyGenome(
                genome_id=gid,
                name=name,
                generation=0,
                compiled_policy_version="v1_ohlcv",
                niche_target=NicheTarget(
                    regime=regime,  # type: ignore[arg-type]
                    horizon_class=horizon,  # type: ignore[arg-type]
                    turnover_bin="LOW" if fam == "cash_only" else "MEDIUM",
                ),
                product=product,
                symbols=symbols,
                primary_family=fam,  # type: ignore[arg-type]
                feature_weights=weights,
                entry_threshold=entry_th,
            )
        )
    return genomes
