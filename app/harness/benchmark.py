from __future__ import annotations

import csv
import math
import random
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List, Literal, Sequence, Tuple
from uuid import NAMESPACE_OID, uuid5
from zoneinfo import ZoneInfo

from app.harness.baselines import DEFAULT_TOKENS, default_mvp_baseline_genomes
from app.harness.events import DecimalCandle, MarketEvent
from app.harness.feeds import InMemoryEventFeed, PostgresBarFeed
from app.harness.runner import HarnessRunner, RunConfig, RunSummary
from app.risk.limits import HardRiskLimits
from app.sim.costs import ZerodhaNSECostModel
from app.sim.session_fsm import SessionFSM
from app.sim.tick_size import quantize_price, resolve_tick_size, to_decimal
from app.storage import PostgresHarnessStore
from app.time_utils import ensure_utc
from app.validation.cv import CombinatorialPurgedCV, WalkForwardOptimizer
from app.validation.stats import (
    PBOResult,
    SPAResult,
    circular_shift_permutation_test,
    cscv_pbo,
    deflated_sharpe_ratio,
    hansen_spa_test,
    per_period_sharpe,
)
from app.validation.stress import (
    ValidationReport,
    evaluate_7_stage_gate,
    monte_carlo_friction_stress,
)

IST = ZoneInfo("Asia/Kolkata")
ANNUALIZATION_FACTOR = 252.0


@dataclass(frozen=True)
class BenchmarkConfig:
    data_source: Literal["SYNTHETIC", "POSTGRES", "CSV"] = "SYNTHETIC"
    symbols: tuple[str, ...] = ("RELIANCE", "HDFCBANK", "ICICIBANK", "INFY", "TCS")
    products: tuple[Literal["MIS", "CNC"], ...] = ("MIS",)
    timeframe: Literal["1m", "5m", "15m"] = "5m"
    price_basis: Literal["ADJUSTED", "RAW"] = "ADJUSTED"
    sessions: int = 40
    bars_per_session: int = 26
    initial_cash: Decimal = Decimal("100000.00")
    seed: int = 42
    start_date: date | None = None
    end_date: date | None = None
    csv_path: str | None = None
    n_bootstrap: int = 400
    n_mc_draws: int = 400
    n_perms: int = 300
    min_observations: int = 1250
    min_cpcv_sharpe: float = 1.2
    explicit_cost_bps_mis: float = 8.27
    explicit_cost_bps_cnc: float = 23.78


@dataclass(frozen=True)
class BaselineBenchmarkRow:
    genome_id: str
    genome_name: str
    primary_family: str
    product: Literal["MIS", "CNC"]
    run_id: str
    status: str
    events_processed: int
    trades_count: int
    final_cash: str
    final_equity: str
    net_pnl: str
    total_costs_inr: str
    max_drawdown_pct: float
    win_rate: float
    sharpe_daily: float
    sharpe_annualized: float
    wfe: float
    wfo_positive_window_ratio: float
    cpcv_median_sharpe_15x: float
    cpcv_p10_sharpe_15x: float
    cpcv_losing_paths: int
    dsr: float
    min_trl: float | None
    t_obs: int
    pbo: float
    loss_given_is_winner: float
    spa_p_value: float
    perm_p_value: float
    stress_15x_sharpe: float
    stress_15x_profitable_ratio: float
    passed_7_stage_gate: bool
    stage_checks: Dict[str, bool]
    failed_stages: tuple[str, ...]
    daily_returns: tuple[float, ...] = field(default_factory=tuple)
    trade_returns_bps: tuple[float, ...] = field(default_factory=tuple)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "genome_id": self.genome_id,
            "genome_name": self.genome_name,
            "primary_family": self.primary_family,
            "product": self.product,
            "run_id": self.run_id,
            "status": self.status,
            "events_processed": self.events_processed,
            "trades_count": self.trades_count,
            "final_cash": self.final_cash,
            "final_equity": self.final_equity,
            "net_pnl": self.net_pnl,
            "total_costs_inr": self.total_costs_inr,
            "max_drawdown_pct": round(self.max_drawdown_pct, 6),
            "win_rate": round(self.win_rate, 6),
            "sharpe_daily": round(self.sharpe_daily, 6),
            "sharpe_annualized": round(self.sharpe_annualized, 6),
            "wfe": round(self.wfe, 6),
            "wfo_positive_window_ratio": round(self.wfo_positive_window_ratio, 6),
            "cpcv_median_sharpe_15x": round(self.cpcv_median_sharpe_15x, 6),
            "cpcv_p10_sharpe_15x": round(self.cpcv_p10_sharpe_15x, 6),
            "cpcv_losing_paths": self.cpcv_losing_paths,
            "dsr": round(self.dsr, 6),
            "min_trl": round(self.min_trl, 4) if (self.min_trl is not None and math.isfinite(self.min_trl)) else None,
            "t_obs": self.t_obs,
            "pbo": round(self.pbo, 6),
            "loss_given_is_winner": round(self.loss_given_is_winner, 6),
            "spa_p_value": round(self.spa_p_value, 6),
            "perm_p_value": round(self.perm_p_value, 6),
            "stress_15x_sharpe": round(self.stress_15x_sharpe, 6),
            "stress_15x_profitable_ratio": round(self.stress_15x_profitable_ratio, 6),
            "passed_7_stage_gate": self.passed_7_stage_gate,
            "stage_checks": dict(self.stage_checks),
            "failed_stages": list(self.failed_stages),
            "trade_returns_bps": [round(x, 4) for x in self.trade_returns_bps],
        }


@dataclass(frozen=True)
class Stage1BenchmarkReport:
    benchmark_id: str
    data_source: str
    timeframe: str
    price_basis: str
    symbols: tuple[str, ...]
    products: tuple[str, ...]
    sessions_evaluated: int
    n_trials_logged: int
    recommended_genome_id: str | None
    recommended_product: str | None
    any_baseline_passed_gate: bool
    rows: tuple[BaselineBenchmarkRow, ...]
    promotion_evidence_template: Dict[str, Any]
    generated_at: datetime

    def to_dict(self) -> Dict[str, Any]:
        return {
            "benchmark_id": self.benchmark_id,
            "data_source": self.data_source,
            "timeframe": self.timeframe,
            "price_basis": self.price_basis,
            "symbols": list(self.symbols),
            "products": list(self.products),
            "sessions_evaluated": self.sessions_evaluated,
            "n_trials_logged": self.n_trials_logged,
            "recommended_genome_id": self.recommended_genome_id,
            "recommended_product": self.recommended_product,
            "any_baseline_passed_gate": self.any_baseline_passed_gate,
            "rows": [r.to_dict() for r in self.rows],
            "promotion_evidence_template": dict(self.promotion_evidence_template),
            "generated_at": self.generated_at.isoformat(),
        }


def _iter_trading_days(start: date, count: int) -> List[date]:
    days: List[date] = []
    cur = start
    while len(days) < count:
        if cur.weekday() < 5:
            days.append(cur)
        cur += timedelta(days=1)
    return days


def build_synthetic_multisession_events(
    symbols: Sequence[str],
    *,
    sessions: int = 40,
    bars_per_session: int = 26,
    timeframe: str = "5m",
    seed: int = 42,
    start_day: date | None = None,
) -> Tuple[List[MarketEvent], Dict[date, float]]:
    """Generate deterministic multi-session NSE bars covering ORB, dip/revert, and 15:15 IST windows."""
    rng = random.Random(seed)
    step_min = {"1m": 1, "5m": 5, "15m": 15}.get(timeframe, 5)
    base_day = start_day or date(2026, 9, 1)
    trading_days = _iter_trading_days(base_day, max(1, sessions))
    bars_n = max(12, min(75, bars_per_session))

    events: List[MarketEvent] = []
    last_close: Dict[str, Decimal] = {}
    for sym in symbols:
        sym_u = sym.strip().upper()
        if sym_u == "RELIANCE":
            last_close[sym_u] = Decimal("1450.00")
        elif sym_u == "TCS":
            last_close[sym_u] = Decimal("3900.00")
        elif sym_u == "INFY":
            last_close[sym_u] = Decimal("1850.00")
        elif sym_u == "HDFCBANK":
            last_close[sym_u] = Decimal("1680.00")
        else:
            last_close[sym_u] = Decimal("1250.00")

    daily_asset_close: Dict[date, Dict[str, float]] = {}

    for day_idx, d in enumerate(trading_days):
        # Alternate mild trend, dip-reversion, and quiet chop regimes across sessions
        regime_mod = day_idx % 4
        session_start_ist = datetime.combine(d, time(9, 15), tzinfo=IST)
        for sym in symbols:
            sym_u = sym.strip().upper()
            token = DEFAULT_TOKENS.get(sym_u, 738561)
            px = last_close[sym_u]
            tick_sz = resolve_tick_size(sym_u, px)
            for b_idx in range(bars_n):
                if b_idx == bars_n - 1:
                    # Include a 15:15 IST bar so MIS force-flatten executes cleanly every session
                    bar_ist = datetime.combine(d, time(15, 15), tzinfo=IST)
                else:
                    bar_ist = session_start_ist + timedelta(minutes=step_min * b_idx)
                    if bar_ist.time() >= time(15, 15):
                        bar_ist = datetime.combine(d, time(15, 10), tzinfo=IST)

                bar_utc = bar_ist.astimezone(timezone.utc)
                noise = rng.gauss(0.0, 0.0022)
                if regime_mod == 0:
                    # Early dip followed by steady mean-reversion rally
                    drift = -0.0032 if b_idx in {3, 4, 5} else 0.0014 if b_idx >= 6 else 0.0005
                elif regime_mod == 1:
                    # Upside ORB breakout session
                    drift = 0.0020 if b_idx >= 3 else 0.0003
                elif regime_mod == 2:
                    # Mild pullback then compression breakout
                    drift = -0.0018 if b_idx < 8 else 0.0016
                else:
                    # Mean-reverting chop session
                    drift = -0.0012 if b_idx % 2 == 0 else 0.0011

                move_pct = drift + noise
                open_px = quantize_price(px, tick_size=tick_sz, side="BUY")
                raw_close = max(Decimal("50.00"), open_px * Decimal(str(1.0 + move_pct)))
                close_px = quantize_price(raw_close, tick_size=tick_sz, side="SELL")
                spread_pad = max(tick_sz * Decimal("2"), open_px * Decimal("0.0015"))
                high_px = quantize_price(max(open_px, close_px) + spread_pad, tick_size=tick_sz, side="SELL")
                low_px = quantize_price(max(tick_sz, min(open_px, close_px) - spread_pad), tick_size=tick_sz, side="BUY")
                vol = max(5_000, int(45_000 * (1.4 if (regime_mod == 1 and b_idx >= 3) else 0.9 + rng.random() * 0.5)))

                bar = DecimalCandle(
                    symbol=sym_u,
                    instrument_token=token,
                    timeframe=timeframe,
                    ts=bar_utc,
                    open=open_px,
                    high=high_px,
                    low=low_px,
                    close=close_px,
                    volume=vol,
                )
                events.append(MarketEvent(kind="BAR_CLOSE", ts=bar_utc, symbol=sym_u, payload=bar))
                px = close_px

            last_close[sym_u] = px
            daily_asset_close.setdefault(d, {})[sym_u] = float(px)

    events.sort(key=lambda e: (ensure_utc(e.ts), e.symbol or ""))

    # Compute equal-weight daily asset return proxy for circular-shift permutation check
    ordered_days = sorted(daily_asset_close.keys())
    daily_mkt_ret: Dict[date, float] = {}
    prev_avg: float | None = None
    for d in ordered_days:
        vals = list(daily_asset_close[d].values())
        avg = sum(vals) / len(vals) if vals else 0.0
        daily_mkt_ret[d] = ((avg - prev_avg) / prev_avg) if (prev_avg and prev_avg > 0) else 0.0
        prev_avg = avg

    return events, daily_mkt_ret


def _load_csv_events(
    csv_path: str | Path,
    *,
    symbols: Sequence[str],
    timeframe: str,
    price_basis: Literal["ADJUSTED", "RAW"],
) -> Tuple[List[MarketEvent], Dict[date, float]]:
    sym_filter = {s.strip().upper() for s in symbols if s.strip()}
    events: List[MarketEvent] = []
    daily_close: Dict[date, Dict[str, float]] = {}
    with Path(csv_path).open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        for raw in reader:
            row = {str(k).strip().lower(): (str(v).strip() if v is not None else "") for k, v in raw.items()}
            sym = (row.get("symbol") or row.get("tradingsymbol") or "").upper()
            if not sym or (sym_filter and sym not in sym_filter):
                continue
            ts_raw = row.get("timestamp") or row.get("datetime") or row.get("date")
            if not ts_raw:
                continue
            ts_utc = ensure_utc(ts_raw)
            token = int(float(row.get("instrument_token") or DEFAULT_TOKENS.get(sym, 738561)))
            open_px = to_decimal(row["open"])
            high_px = to_decimal(row["high"])
            low_px = to_decimal(row["low"])
            close_px = to_decimal(row["close"])
            vol = max(0, int(float(row.get("volume") or 0)))
            bar = DecimalCandle(
                symbol=sym,
                instrument_token=token,
                timeframe=timeframe,
                ts=ts_utc,
                open=open_px,
                high=high_px,
                low=low_px,
                close=close_px,
                volume=vol,
                price_basis=price_basis,
            )
            events.append(MarketEvent(kind="BAR_CLOSE", ts=ts_utc, symbol=sym, payload=bar))
            daily_close.setdefault(ts_utc.astimezone(IST).date(), {})[sym] = float(close_px)

    events.sort(key=lambda e: (ensure_utc(e.ts), e.symbol or ""))
    daily_mkt_ret: Dict[date, float] = {}
    prev_avg: float | None = None
    for d in sorted(daily_close.keys()):
        vals = list(daily_close[d].values())
        avg = sum(vals) / len(vals) if vals else 0.0
        daily_mkt_ret[d] = ((avg - prev_avg) / prev_avg) if (prev_avg and prev_avg > 0) else 0.0
        prev_avg = avg
    return events, daily_mkt_ret


def _load_postgres_events(
    harness_store: PostgresHarnessStore,
    *,
    symbols: Sequence[str],
    timeframe: str,
    price_basis: Literal["ADJUSTED", "RAW"],
    start_date: date | None,
    end_date: date | None,
) -> Tuple[List[MarketEvent], Dict[date, float]]:
    end_dt = (
        datetime.combine(end_date, time(23, 59, 59), tzinfo=IST).astimezone(timezone.utc)
        if end_date is not None
        else datetime.now(timezone.utc)
    )
    start_dt = (
        datetime.combine(start_date, time(0, 0, 0), tzinfo=IST).astimezone(timezone.utc)
        if start_date is not None
        else end_dt - timedelta(days=365)
    )
    feed = PostgresBarFeed(
        harness_store,
        symbols=symbols,
        timeframes=(timeframe,),
        start=start_dt,
        end=end_dt,
        price_basis=price_basis,
        session_fsm=SessionFSM(),
    )
    events: List[MarketEvent] = []
    daily_close: Dict[date, Dict[str, float]] = {}
    for evt in feed.iter_events():
        if evt.kind == "BAR_CLOSE" and isinstance(evt.payload, DecimalCandle):
            events.append(evt)
            daily_close.setdefault(ensure_utc(evt.ts).astimezone(IST).date(), {})[evt.payload.symbol.upper()] = float(
                evt.payload.close
            )
    daily_mkt_ret: Dict[date, float] = {}
    prev_avg: float | None = None
    for d in sorted(daily_close.keys()):
        vals = list(daily_close[d].values())
        avg = sum(vals) / len(vals) if vals else 0.0
        daily_mkt_ret[d] = ((avg - prev_avg) / prev_avg) if (prev_avg and prev_avg > 0) else 0.0
        prev_avg = avg
    return events, daily_mkt_ret


def _trade_returns_bps(runner: HarnessRunner) -> Tuple[float, ...]:
    out: List[float] = []
    for t in runner.ledger.roundtrip_trades:
        notional = float(t.entry_price * Decimal(t.qty))
        if notional > 0.0:
            out.append((float(t.net_pnl) / notional) * 10_000.0)
    return tuple(out)


def _align_returns(dates: Sequence[str], rets: Sequence[float], all_dates: Sequence[str]) -> List[float]:
    lookup = dict(zip(dates, rets))
    return [float(lookup.get(d, 0.0)) for d in all_dates]


def _run_15x_cost_adjusted_daily(
    daily_rets: Sequence[float],
    total_costs_inr: Decimal,
    initial_cash: Decimal,
    trades_count: int,
) -> List[float]:
    if not daily_rets or trades_count <= 0 or initial_cash <= Decimal("0"):
        return list(daily_rets)
    extra_cost_frac = 0.5 * (float(total_costs_inr) / float(initial_cash))
    active_days = sum(1 for r in daily_rets if abs(r) > 1e-12)
    per_active = extra_cost_frac / max(1, active_days)
    return [r - (per_active if abs(r) > 1e-12 else 0.0) for r in daily_rets]


def run_stage1_benchmark(
    config: BenchmarkConfig,
    *,
    harness_store: PostgresHarnessStore | None = None,
    hard_limits: HardRiskLimits | None = None,
) -> Stage1BenchmarkReport:
    """Evaluate all 5 Stage 1 OHLCV baselines across MIS/CNC and run the 7-stage validation gate."""
    symbols = tuple(s.strip().upper() for s in config.symbols if s.strip())
    if not symbols:
        raise ValueError("Benchmark requires at least one symbol")

    if config.data_source == "POSTGRES":
        if harness_store is None:
            raise ValueError("harness_store is required when data_source='POSTGRES'")
        events, daily_mkt_ret = _load_postgres_events(
            harness_store,
            symbols=symbols,
            timeframe=config.timeframe,
            price_basis=config.price_basis,
            start_date=config.start_date,
            end_date=config.end_date,
        )
    elif config.data_source == "CSV":
        if not config.csv_path:
            raise ValueError("csv_path is required when data_source='CSV'")
        events, daily_mkt_ret = _load_csv_events(
            config.csv_path,
            symbols=symbols,
            timeframe=config.timeframe,
            price_basis=config.price_basis,
        )
    else:
        events, daily_mkt_ret = build_synthetic_multisession_events(
            symbols,
            sessions=config.sessions,
            bars_per_session=config.bars_per_session,
            timeframe=config.timeframe,
            seed=config.seed,
            start_day=config.start_date,
        )

    limits = hard_limits or HardRiskLimits()
    cost_model = ZerodhaNSECostModel(rounding_mode="exact")
    raw_runs: List[Tuple[Literal["MIS", "CNC"], RunSummary, Tuple[float, ...], Dict[str, float]]] = []

    all_date_set: set[str] = {d.isoformat() for d in daily_mkt_ret.keys()}
    for product in config.products:
        genomes = default_mvp_baseline_genomes(symbols=symbols, product=product)
        for genome in genomes:
            run_id = uuid5(
                NAMESPACE_OID,
                f"tb:bench:{config.data_source}:{config.seed}:{product}:{genome.primary_family}",
            )
            portfolio_id = uuid5(NAMESPACE_OID, f"tb:bench:port:{run_id}")
            cfg = RunConfig(
                run_id=run_id,
                portfolio_id=portfolio_id,
                bot_id=f"{genome.primary_family}_{product.lower()}",
                genome=genome,
                initial_cash=config.initial_cash,
                seed=config.seed,
                primary_timeframe=config.timeframe,
                hard_limits=limits,
                cost_model=cost_model,
                mode="BACKTEST",
                data_source=config.data_source,
            )
            runner = HarnessRunner(cfg, session_fsm=SessionFSM())
            summary = runner.run(InMemoryEventFeed(events))
            trade_bps = _trade_returns_bps(runner)
            active_days = {
                ensure_utc(t.closed_ts).astimezone(IST).date().isoformat(): 1.0
                for t in runner.ledger.roundtrip_trades
            }
            all_date_set.update(summary.daily_dates)
            raw_runs.append((product, summary, trade_bps, active_days))

    all_dates = sorted(all_date_set)
    t_len = len(all_dates)
    aligned_matrix = [
        _align_returns(summary.daily_dates, summary.daily_returns, all_dates)
        for _, summary, _, _ in raw_runs
    ]
    n_trials = len(aligned_matrix)

    # Cross-trial Sharpe variance for honest multiple-testing DSR deflation (zero hidden trials)
    trial_srs = [per_period_sharpe(row) for row in aligned_matrix]
    if len(trial_srs) >= 2:
        mu_sr = sum(trial_srs) / len(trial_srs)
        cross_trial_sr_var = sum((s - mu_sr) ** 2 for s in trial_srs) / (len(trial_srs) - 1)
    else:
        cross_trial_sr_var = 0.0

    # Stage 5: CSCV PBO over full M x T matrix
    if n_trials >= 2 and t_len >= 4:
        pbo_blocks = 8 if t_len >= 8 else (6 if t_len >= 6 else 4)
        pbo_res = cscv_pbo(aligned_matrix, n_blocks=pbo_blocks, max_combinations=200, seed=config.seed)
    else:
        pbo_res = PBOResult(pbo=1.0, loss_given_is_winner=1.0, n_combinations=0, logits=())

    # Stage 6: Hansen SPA across all evaluated strategies vs CASH (0.0)
    if n_trials >= 1 and t_len >= 5:
        spa_res = hansen_spa_test(aligned_matrix, n_bootstrap=config.n_bootstrap, seed=config.seed)
    else:
        spa_res = SPAResult(
            t_stat=0.0,
            p_value=1.0,
            rw_adjusted_p_values=tuple(1.0 for _ in range(n_trials)),
            n_bootstrap=0,
            avg_block_len=1.0,
        )

    mkt_series = [float(daily_mkt_ret.get(date.fromisoformat(d), 0.0)) for d in all_dates]

    rows: List[BaselineBenchmarkRow] = []
    for idx, (product, summary, trade_bps, active_days) in enumerate(raw_runs):
        daily_vec = aligned_matrix[idx]
        daily_15x = _run_15x_cost_adjusted_daily(
            daily_vec,
            summary.total_costs_inr,
            config.initial_cash,
            summary.trades_count,
        )

        # Stage 2: CPCV (N=10, k=2 when >= 10 sessions)
        if t_len >= 2:
            n_blk = min(10, t_len)
            k_tst = 2 if n_blk >= 4 else 1
            cpcv = CombinatorialPurgedCV(n_blocks=n_blk, k_test=k_tst, annualization_factor=ANNUALIZATION_FACTOR)
            cpcv_res = cpcv.evaluate_returns(daily_15x)
        else:
            cpcv_res = CombinatorialPurgedCV(n_blocks=2, k_test=1).evaluate_returns([0.0, 0.0])

        # Stage 3: Anchored WFO (use canonical 126/21 once >= 147 sessions exist)
        if t_len >= 147:
            wfo_eval = WalkForwardOptimizer(is_window=126, oos_window=21, anchored=True)
            wfo_res = wfo_eval.evaluate(daily_vec)
        elif t_len >= 10:
            is_w = max(5, t_len // 2)
            oos_w = max(1, (t_len - is_w) // 3)
            wfo_res = WalkForwardOptimizer(is_window=is_w, oos_window=oos_w, anchored=True).evaluate(daily_vec)
        else:
            wfo_res = WalkForwardOptimizer(is_window=5, oos_window=1).evaluate([0.0] * 5)

        # Stage 4: Deflated Sharpe Ratio & MinTRL
        dsr_res = deflated_sharpe_ratio(
            daily_vec,
            n_eff=max(1, n_trials),
            cross_trial_sr_var=cross_trial_sr_var,
        )

        # Stage 6b: Circular-shift permutation timing test
        if summary.trades_count > 0 and len(all_dates) >= 3:
            pos_vec = [active_days.get(d, 0.0) for d in all_dates]
            perm_p = circular_shift_permutation_test(pos_vec, mkt_series, n_perms=config.n_perms, seed=config.seed)
        else:
            perm_p = 1.0

        # Stage 7: Monte Carlo 1.5x friction + queue dropout stress
        explicit_bps = config.explicit_cost_bps_mis if product == "MIS" else config.explicit_cost_bps_cnc
        stress_res = monte_carlo_friction_stress(
            trade_bps,
            explicit_cost_bps=explicit_bps,
            cost_mult=1.5,
            n_draws=config.n_mc_draws,
            seed=config.seed,
        )

        # Determine primary family slug from bot_id
        primary_family = summary.bot_id.rsplit("_", 1)[0]
        is_cash = primary_family == "cash_only"
        purged_ok = (summary.trades_count > 0 and t_len >= 10) if not is_cash else False
        row_spa_p = spa_res.rw_adjusted_p_values[idx] if idx < len(spa_res.rw_adjusted_p_values) else spa_res.p_value
        row_spa = SPAResult(
            t_stat=spa_res.t_stat,
            p_value=row_spa_p,
            rw_adjusted_p_values=spa_res.rw_adjusted_p_values,
            n_bootstrap=spa_res.n_bootstrap,
            avg_block_len=spa_res.avg_block_len,
        )

        val_report: ValidationReport = evaluate_7_stage_gate(
            purged_kfold_passed=purged_ok,
            cpcv=cpcv_res,
            wfo=wfo_res,
            dsr=dsr_res,
            pbo=pbo_res,
            spa=row_spa,
            perm_p_value=perm_p,
            stress_15x=stress_res,
            min_observations=config.min_observations,
            min_cpcv_sharpe=config.min_cpcv_sharpe,
        )

        sr_daily = per_period_sharpe(daily_vec)
        rows.append(
            BaselineBenchmarkRow(
                genome_id=str(summary.genome_id),
                genome_name=summary.genome_name,
                primary_family=primary_family,
                product=product,
                run_id=str(summary.run_id),
                status=summary.status,
                events_processed=summary.events_processed,
                trades_count=summary.trades_count,
                final_cash=str(summary.final_cash),
                final_equity=str(summary.final_equity),
                net_pnl=str(summary.net_pnl),
                total_costs_inr=str(summary.total_costs_inr),
                max_drawdown_pct=summary.max_drawdown_pct,
                win_rate=summary.win_rate,
                sharpe_daily=sr_daily,
                sharpe_annualized=sr_daily * math.sqrt(ANNUALIZATION_FACTOR),
                wfe=wfo_res.wfe,
                wfo_positive_window_ratio=wfo_res.positive_window_ratio,
                cpcv_median_sharpe_15x=cpcv_res.median_sharpe_annualized,
                cpcv_p10_sharpe_15x=cpcv_res.p10_sharpe_annualized,
                cpcv_losing_paths=cpcv_res.losing_paths,
                dsr=dsr_res.dsr,
                min_trl=dsr_res.min_trl if math.isfinite(dsr_res.min_trl) else None,
                t_obs=dsr_res.t_obs,
                pbo=pbo_res.pbo,
                loss_given_is_winner=pbo_res.loss_given_is_winner,
                spa_p_value=row_spa_p,
                perm_p_value=perm_p,
                stress_15x_sharpe=stress_res.sharpe_stress,
                stress_15x_profitable_ratio=stress_res.profitable_ratio,
                passed_7_stage_gate=val_report.passed_all_7_stages,
                stage_checks=val_report.stage_checks,
                failed_stages=val_report.failed_stages,
                daily_returns=tuple(daily_vec),
                trade_returns_bps=trade_bps,
            )
        )

    non_cash = [r for r in rows if r.primary_family != "cash_only"]
    best: BaselineBenchmarkRow | None = None
    if non_cash:
        best = max(
            non_cash,
            key=lambda r: (r.passed_7_stage_gate, r.cpcv_median_sharpe_15x, float(Decimal(r.net_pnl))),
        )
    any_passed = any(r.passed_7_stage_gate for r in rows)

    promo_template: Dict[str, Any] = {}
    if best is not None:
        promo_template = {
            "genome_id": best.genome_id,
            "backtest_run_id": best.run_id,
            "paper_run_ids": [],
            "cpcv_median_sharpe_15x": round(best.cpcv_median_sharpe_15x, 4),
            "cpcv_losing_paths": best.cpcv_losing_paths,
            "dsr": round(best.dsr, 4),
            "pbo": round(best.pbo, 4),
            "spa_p_value": round(best.spa_p_value, 4),
            "wfe": round(best.wfe, 4),
            "shadow_data_sources": [],
            "shadow_sessions": 0,
            "shadow_trades_count": 0,
            "shadow_distinct_regimes": 0,
            "shadow_hard_breaches": 0,
            "shadow_net_pnl_inr": 0.0,
            "shadow_max_dd_pct": 0.0,
            "shadow_avg_slippage_bps": 0.0,
            "backtest_modeled_slippage_bps": 2.0,
            "shadow_trade_returns_bps": [],
            "backtest_trade_returns_bps": [round(x, 4) for x in best.trade_returns_bps],
        }

    bench_id = str(
        uuid5(
            NAMESPACE_OID,
            f"tb:benchmark:{config.data_source}:{config.seed}:{','.join(symbols)}:{','.join(config.products)}:{t_len}",
        )
    )
    return Stage1BenchmarkReport(
        benchmark_id=bench_id,
        data_source=config.data_source,
        timeframe=config.timeframe,
        price_basis=config.price_basis,
        symbols=symbols,
        products=tuple(config.products),
        sessions_evaluated=t_len,
        n_trials_logged=n_trials,
        recommended_genome_id=best.genome_id if best is not None else None,
        recommended_product=best.product if best is not None else None,
        any_baseline_passed_gate=any_passed,
        rows=tuple(rows),
        promotion_evidence_template=promo_template,
        generated_at=datetime.now(timezone.utc),
    )
