#!/usr/bin/env python3
"""Run the Stage 1 deterministic 5-baseline OHLCV alpha benchmark and 7-stage validation gate."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import List, Literal, Sequence

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.config import settings
from app.harness.benchmark import BenchmarkConfig, run_stage1_benchmark
from app.storage import PostgresHarnessStore


def _parse_products(raw: str) -> tuple[Literal["MIS", "CNC"], ...]:
    out: List[Literal["MIS", "CNC"]] = []
    for item in raw.split(","):
        p = item.strip().upper()
        if p == "MIS":
            out.append("MIS")
        elif p == "CNC":
            out.append("CNC")
        elif p:
            raise ValueError(f"Unsupported product: {p!r} (expected MIS or CNC)")
    return tuple(out) or ("MIS",)


def _print_table(report_dict: dict) -> None:
    print(
        f"Stage 1 Benchmark ({report_dict['data_source']}, {report_dict['timeframe']}, "
        f"{report_dict['sessions_evaluated']} sessions, {report_dict['n_trials_logged']} trials)"
    )
    print("-" * 114)
    print(
        f"{'FAMILY':<22} {'PROD':<4} {'TRD':>4} {'NET_PNL':>11} {'WFE':>7} "
        f"{'CPCV_1.5x':>9} {'DSR':>6} {'PBO':>6} {'SPA_P':>6} {'STRESS':>7} {'GATE':<6}"
    )
    print("-" * 114)
    for r in report_dict["rows"]:
        gate = "PASS" if r["passed_7_stage_gate"] else "FAIL"
        print(
            f"{r['primary_family']:<22} {r['product']:<4} {r['trades_count']:>4} "
            f"{r['net_pnl']:>11} {r['wfe']:>7.3f} {r['cpcv_median_sharpe_15x']:>9.3f} "
            f"{r['dsr']:>6.3f} {r['pbo']:>6.3f} {r['spa_p_value']:>6.3f} "
            f"{r['stress_15x_sharpe']:>7.3f} {gate:<6}"
        )
    print("-" * 114)
    rec = report_dict.get("recommended_genome_id") or "NONE"
    print(
        f"Recommended: {rec} ({report_dict.get('recommended_product') or '-'}) | "
        f"Any passed all 7 stages: {report_dict['any_baseline_passed_gate']}"
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run Stage 1 OHLCV baseline benchmark + 7-stage validation gate")
    parser.add_argument("--source", choices=["synthetic", "postgres", "csv"], default="synthetic")
    parser.add_argument("--csv-file", default=None, help="Path to CSV OHLCV file when --source=csv")
    parser.add_argument(
        "--symbols",
        default=",".join(settings.instruments[:5]),
        help="Comma-separated NSE symbols (default: first 5 configured instruments)",
    )
    parser.add_argument("--products", default="MIS", help="Comma-separated products: MIS,CNC (default: MIS)")
    parser.add_argument("--timeframe", choices=["1m", "5m", "15m"], default="5m")
    parser.add_argument("--price-basis", choices=["ADJUSTED", "RAW"], default="ADJUSTED")
    parser.add_argument("--sessions", type=int, default=40, help="Number of synthetic IST sessions")
    parser.add_argument("--bars-per-session", type=int, default=26)
    parser.add_argument("--start-date", default=None, help="ISO YYYY-MM-DD start date")
    parser.add_argument("--end-date", default=None, help="ISO YYYY-MM-DD end date")
    parser.add_argument("--initial-cash", type=float, default=100_000.0)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--n-bootstrap", type=int, default=400)
    parser.add_argument("--n-mc-draws", type=int, default=400)
    parser.add_argument("--json-out", default=None, help="Optional output path for JSON benchmark report")
    args = parser.parse_args(argv)

    symbols = tuple(s.strip().upper() for s in args.symbols.split(",") if s.strip())
    products = _parse_products(args.products)
    cfg = BenchmarkConfig(
        data_source=args.source.upper(),  # type: ignore[arg-type]
        symbols=symbols,
        products=products,
        timeframe=args.timeframe,
        price_basis=args.price_basis,
        sessions=args.sessions,
        bars_per_session=args.bars_per_session,
        initial_cash=Decimal(str(args.initial_cash)),
        seed=args.seed,
        start_date=date.fromisoformat(args.start_date) if args.start_date else None,
        end_date=date.fromisoformat(args.end_date) if args.end_date else None,
        csv_path=args.csv_file,
        n_bootstrap=args.n_bootstrap,
        n_mc_draws=args.n_mc_draws,
    )

    store: PostgresHarnessStore | None = None
    try:
        if cfg.data_source == "POSTGRES":
            store = PostgresHarnessStore(settings.postgres_url, open_pool=True)
        report = run_stage1_benchmark(cfg, harness_store=store)
    finally:
        if store is not None:
            store.close()

    data = report.to_dict()
    _print_table(data)
    if args.json_out:
        out_path = Path(args.json_out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(data, indent=2), encoding="utf-8")
        print(f"Wrote benchmark JSON report to {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
