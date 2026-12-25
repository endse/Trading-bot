from __future__ import annotations

import math
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal, Sequence

from app.harness.events import DecimalCandle
from app.sim.costs import ProductType, ZerodhaNSECostModel

EntryPriceMode = Literal["next_open", "close"]


@dataclass(frozen=True)
class TripleBarrierConfig:
    """Configuration for cost-adjusted Triple-Barrier labeling (Lopez de Prado, 2018)."""

    pt_mult: float = 2.0
    sl_mult: float = 1.0
    max_hold_bars: int = 12
    min_cost_mult: float = 3.0
    product: ProductType = "MIS"
    notional_inr: Decimal = Decimal("100000")
    est_spread_plus_slip_bps: Decimal = Decimal("6.0")
    entry_mode: EntryPriceMode = "next_open"
    vol_lookback: int = 12
    min_vol_floor: float = 0.001

    def __post_init__(self) -> None:
        if self.pt_mult <= 0.0 or self.sl_mult <= 0.0:
            raise ValueError("pt_mult and sl_mult must be strictly positive")
        if self.max_hold_bars < 1:
            raise ValueError("max_hold_bars must be >= 1")
        if self.min_cost_mult < 3.0:
            raise ValueError(f"min_cost_mult must be >= 3.0 per D1 cost hurdle, got {self.min_cost_mult}")
        if self.notional_inr <= 0:
            raise ValueError("notional_inr must be strictly positive")
        if self.vol_lookback < 1:
            raise ValueError("vol_lookback must be >= 1")


@dataclass(frozen=True)
class TripleBarrierDataset:
    """Chronologically ordered Triple-Barrier labels and uniqueness weights."""

    signal_indices: tuple[int, ...]
    event_spans: tuple[tuple[int, int], ...]
    labels: tuple[int, ...]
    meta_labels: tuple[int, ...]
    touch_reasons: tuple[Literal["TP", "SL", "TIME"], ...]
    gross_returns_bps: tuple[float, ...]
    net_returns_bps: tuple[float, ...]
    rt_cost_bps: tuple[float, ...]
    upper_barrier_bps: tuple[float, ...]
    lower_barrier_bps: tuple[float, ...]
    sample_weights: tuple[float, ...]


def compute_causal_ewma_vol(
    bars: Sequence[DecimalCandle],
    *,
    span: int = 12,
    min_vol: float = 0.001,
) -> list[float]:
    """Causal Parkinson EWMA per-bar volatility series (zero future lookahead)."""
    if not bars:
        return []
    alpha = 2.0 / (max(1, span) + 1.0)
    log4_2 = 4.0 * math.log(2.0)
    ema_var: float | None = None
    out: list[float] = []
    for bar in bars:
        if bar.high > 0 and bar.low > 0 and bar.high >= bar.low:
            hl = math.log(float(bar.high) / float(bar.low))
            bar_var = (hl * hl) / log4_2
        else:
            bar_var = 0.0
        if ema_var is None:
            ema_var = bar_var
        else:
            ema_var = alpha * bar_var + (1.0 - alpha) * ema_var
        out.append(max(min_vol, math.sqrt(max(0.0, ema_var))))
    return out


def compute_sample_uniqueness_weights(
    event_spans: Sequence[tuple[int, int]],
    *,
    n_bars: int | None = None,
) -> tuple[float, ...]:
    """Compute normalized average sample uniqueness weights (Lopez de Prado, Ch. 4).

    For each event spanning ``[start_idx, end_idx]``, uniqueness at bar ``t`` is
    ``1 / concurrency[t]``. The event weight is the mean uniqueness across its span,
    rescaled so the average weight across all events equals ``1.0``.
    """
    if not event_spans:
        return ()
    max_end = max(end for _, end in event_spans)
    length = max(max_end + 1, n_bars or 0)
    concurrency = [0] * length
    for s, e in event_spans:
        if s < 0 or e < s:
            raise ValueError(f"Invalid event span ({s}, {e})")
        for t in range(s, e + 1):
            concurrency[t] += 1

    raw_weights: list[float] = []
    for s, e in event_spans:
        span_len = e - s + 1
        uniq = sum(1.0 / concurrency[t] for t in range(s, e + 1)) / span_len
        raw_weights.append(uniq)

    mean_w = sum(raw_weights) / len(raw_weights)
    if mean_w <= 1e-12:
        return tuple(1.0 for _ in raw_weights)
    return tuple(w / mean_w for w in raw_weights)


def _roundtrip_cost_bps(
    symbol: str,
    price: float,
    config: TripleBarrierConfig,
    cost_model: ZerodhaNSECostModel,
) -> float:
    if price <= 0.0:
        return 0.0
    qty = max(1, int(float(config.notional_inr) / price))
    est = cost_model.estimate_roundtrip(
        symbol=symbol,
        product=config.product,
        qty=qty,
        price=Decimal(str(round(price, 2))),
        is_same_day_cnc=False,
    )
    return float(est.total_friction_bps)


def build_triple_barrier_labels(
    bars: Sequence[DecimalCandle],
    *,
    signal_indices: Sequence[int] | None = None,
    vol_series: Sequence[float] | None = None,
    cost_model: ZerodhaNSECostModel | None = None,
    config: TripleBarrierConfig | None = None,
) -> TripleBarrierDataset:
    """Build strictly causal, cost-adjusted Triple-Barrier labels for long-only equities.

    Key anti-leakage and capital-preservation guarantees:
    - Volatility used to size barriers at bar ``i`` only reads bars ``<= i``.
    - Entry defaults to ``open[i + 1]`` (zero same-bar close lookahead).
    - Upper barrier enforces ``>= min_cost_mult * Zerodha RT friction`` (``>= 3.0x``).
    - Intra-bar tie-breaks are strictly pessimistic: **SL before TP** when both touch.
    - Returns ``event_spans`` compatible directly with ``PurgedKFold`` / ``CombinatorialPurgedCV``.
    """
    cfg = config or TripleBarrierConfig()
    n = len(bars)
    if n < 2:
        return TripleBarrierDataset((), (), (), (), (), (), (), (), (), (), ())

    cm = cost_model or ZerodhaNSECostModel(
        rounding_mode="exact",
        est_spread_plus_slip_bps=cfg.est_spread_plus_slip_bps,
    )

    if vol_series is not None:
        if len(vol_series) != n:
            raise ValueError(f"vol_series length ({len(vol_series)}) != bars length ({n})")
        vols = [max(cfg.min_vol_floor, float(v)) for v in vol_series]
    else:
        vols = compute_causal_ewma_vol(bars, span=cfg.vol_lookback, min_vol=cfg.min_vol_floor)

    last_valid_signal = n - 2 if cfg.entry_mode == "next_open" else n - 2
    if signal_indices is None:
        candidates = list(range(0, max(0, last_valid_signal + 1)))
    else:
        candidates = sorted(idx for idx in signal_indices if 0 <= idx <= last_valid_signal)

    sig_out: list[int] = []
    spans: list[tuple[int, int]] = []
    labels: list[int] = []
    meta_labels: list[int] = []
    reasons: list[Literal["TP", "SL", "TIME"]] = []
    gross_bps_list: list[float] = []
    net_bps_list: list[float] = []
    rt_cost_list: list[float] = []
    upper_bps_list: list[float] = []
    lower_bps_list: list[float] = []

    for i in candidates:
        entry_idx = i + 1 if cfg.entry_mode == "next_open" else i
        entry_bar = bars[entry_idx]
        entry_px = float(entry_bar.open) if cfg.entry_mode == "next_open" else float(entry_bar.close)
        if entry_px <= 0.0:
            continue

        rt_bps = _roundtrip_cost_bps(entry_bar.symbol, entry_px, cfg, cm)
        min_tp_frac = (cfg.min_cost_mult * rt_bps) / 10000.0
        vol_i = vols[i]
        upper_frac = max(cfg.pt_mult * vol_i, min_tp_frac)
        lower_frac = max(cfg.min_vol_floor * 0.5, cfg.sl_mult * vol_i)

        upper_px = entry_px * (1.0 + upper_frac)
        lower_px = entry_px * max(1e-6, 1.0 - lower_frac)
        end_idx = min(entry_idx + cfg.max_hold_bars, n - 1)

        exit_idx = end_idx
        exit_px = float(bars[end_idx].close)
        touch: Literal["TP", "SL", "TIME"] = "TIME"
        label = 0

        for t in range(entry_idx, end_idx + 1):
            if cfg.entry_mode == "close" and t == entry_idx:
                continue
            b = bars[t]
            b_low = float(b.low)
            b_high = float(b.high)
            hit_sl = b_low <= lower_px
            hit_tp = b_high >= upper_px
            # Strictly pessimistic tie-break: SL triggers before TP if both touched on same bar.
            if hit_sl:
                exit_idx = t
                exit_px = lower_px
                touch = "SL"
                label = -1
                break
            if hit_tp:
                exit_idx = t
                exit_px = upper_px
                touch = "TP"
                label = 1
                break

        gross_bps = ((exit_px - entry_px) / entry_px) * 10000.0
        net_bps = gross_bps - rt_bps
        meta_y = 1 if (touch == "TP" and net_bps > 0.0) or (touch == "TIME" and net_bps > 0.0) else 0

        sig_out.append(i)
        spans.append((entry_idx, exit_idx))
        labels.append(label)
        meta_labels.append(meta_y)
        reasons.append(touch)
        gross_bps_list.append(gross_bps)
        net_bps_list.append(net_bps)
        rt_cost_list.append(rt_bps)
        upper_bps_list.append(upper_frac * 10000.0)
        lower_bps_list.append(lower_frac * 10000.0)

    weights = compute_sample_uniqueness_weights(spans, n_bars=n)
    return TripleBarrierDataset(
        signal_indices=tuple(sig_out),
        event_spans=tuple(spans),
        labels=tuple(labels),
        meta_labels=tuple(meta_labels),
        touch_reasons=tuple(reasons),
        gross_returns_bps=tuple(gross_bps_list),
        net_returns_bps=tuple(net_bps_list),
        rt_cost_bps=tuple(rt_cost_list),
        upper_barrier_bps=tuple(upper_bps_list),
        lower_barrier_bps=tuple(lower_bps_list),
        sample_weights=weights,
    )


__all__ = [
    "EntryPriceMode",
    "TripleBarrierConfig",
    "TripleBarrierDataset",
    "build_triple_barrier_labels",
    "compute_causal_ewma_vol",
    "compute_sample_uniqueness_weights",
]
