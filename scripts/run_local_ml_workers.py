from __future__ import annotations

import argparse
import json
import logging
import os
import signal
import sys
import time
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

# Ensure repo root is importable when invoked as `python scripts/run_local_ml_workers.py`
REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.harness.events import DecimalCandle
from app.ml.filing_veto import (
    CorporateFiling,
    FilingVetoConfig,
    FilingVetoProvider,
    HFFilingVetoProvider,
    RubricFilingVetoProvider,
    parse_strict_utc_timestamp,
)
from app.ml.kronos_prior import (
    BarClosePriorProvider,
    KronosConfig,
    KronosHFProvider,
    StubKronosPriorProvider,
)
from app.ml.overlays import OverlayStore, compute_filing_veto_ttl_seconds
from app.storage import RedisStateStore

logger = logging.getLogger("local_ml_workers")
DEFAULT_SYMBOLS = (
    "RELIANCE,HDFCBANK,ICICIBANK,INFY,TCS,SBIN,ITC,LT,AXISBANK,BHARTIARTL"
)


def _load_bars_json(path: Path, allowed_symbols: set[str]) -> dict[str, list[DecimalCandle]]:
    raw: dict[str, list[dict[str, Any]]] = json.loads(path.read_text(encoding="utf-8"))
    out: dict[str, list[DecimalCandle]] = {}
    for raw_sym, items in raw.items():
        sym = raw_sym.strip().upper()
        if allowed_symbols and sym not in allowed_symbols:
            continue
        candles: list[DecimalCandle] = []
        for row in items:
            candles.append(
                DecimalCandle(
                    symbol=sym,
                    instrument_token=int(row.get("instrument_token", 0)),
                    timeframe=str(row.get("timeframe", "5m")),
                    ts=parse_strict_utc_timestamp(row["ts"]),
                    open=Decimal(str(row["open"])),
                    high=Decimal(str(row["high"])),
                    low=Decimal(str(row["low"])),
                    close=Decimal(str(row["close"])),
                    volume=int(row.get("volume", 0)),
                    price_basis=row.get("price_basis", "ADJUSTED"),
                )
            )
        out[sym] = candles
    return out


def _load_filings_json(path: Path, allowed_symbols: set[str]) -> list[CorporateFiling]:
    raw_items: list[dict[str, Any]] = json.loads(path.read_text(encoding="utf-8"))
    filings: list[CorporateFiling] = []
    for row in raw_items:
        filing = CorporateFiling.from_dict(row)
        if allowed_symbols and filing.symbol not in allowed_symbols:
            continue
        filings.append(filing)
    return filings


def _run_pass(
    *,
    prior_provider: BarClosePriorProvider,
    veto_provider: FilingVetoProvider,
    overlay_store: OverlayStore | None,
    bars_by_symbol: dict[str, list[DecimalCandle]],
    filings: list[CorporateFiling],
    as_of_ts: datetime,
    bar_interval_seconds: int,
    intraday_veto_ttl_seconds: int,
    dry_run: bool,
) -> dict[str, Any]:
    priors = prior_provider.predict_batch(bars_by_symbol, as_of_ts=as_of_ts) if bars_by_symbol else {}
    written_priors = 0
    for prior in priors.values():
        if not dry_run and overlay_store is not None:
            if overlay_store.write_prior(prior, bar_interval_seconds=bar_interval_seconds):
                written_priors += 1

    overlays = []
    written_overlays = 0
    skipped_future_filings = 0
    for filing in filings:
        if not filing.is_point_in_time_valid(as_of_ts):
            skipped_future_filings += 1
            continue
        overlay = veto_provider.score_filing(filing, as_of_ts=as_of_ts)
        overlays.append(overlay)
        if not dry_run and overlay_store is not None:
            ttl_sec = compute_filing_veto_ttl_seconds(
                filing.published_ts_utc,
                as_of_ts,
                default_intraday_ttl_seconds=intraday_veto_ttl_seconds,
            )
            if overlay_store.write_veto(overlay, ttl_seconds=ttl_sec):
                written_overlays += 1

    return {
        "as_of_ts": as_of_ts.isoformat(),
        "dry_run": dry_run,
        "prior_model_id": prior_provider.model_id,
        "veto_model_id": veto_provider.model_id,
        "priors_computed": len(priors),
        "priors_written": written_priors,
        "overlays_computed": len(overlays),
        "overlays_written": written_overlays,
        "vetoes_active": sum(1 for o in overlays if o.veto_active),
        "skipped_future_filings": skipped_future_filings,
        "priors": {sym: p.to_dict() for sym, p in priors.items()},
        "overlays": [o.to_dict() for o in overlays],
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Isolated Stage 2 PR-8b local async ML worker (bar-close prior + Indian filing veto)."
    )
    parser.add_argument("--provider", choices=("stub", "hf"), default="stub")
    parser.add_argument("--kronos-model", default="NeoQuasar/Kronos-small")
    parser.add_argument("--nlp-model", default="answerdotai/ModernBERT-base")
    parser.add_argument("--allow-non-commercial", action="store_true")
    parser.add_argument("--symbols", default=DEFAULT_SYMBOLS)
    parser.add_argument("--bar-interval-seconds", type=int, default=300)
    parser.add_argument("--intraday-veto-ttl-seconds", type=int, default=1800)
    parser.add_argument("--bars-json", type=Path, default=None)
    parser.add_argument("--filings-json", type=Path, default=None)
    parser.add_argument("--as-of-ts", default=None, help="Optional strict UTC ISO timestamp for deterministic replay.")
    parser.add_argument("--redis-url", default=os.getenv("REDIS_URL", "redis://127.0.0.1:6379/0"))
    parser.add_argument("--interval-seconds", type=float, default=60.0)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    args = build_parser().parse_args(argv)

    allowed_symbols = {s.strip().upper() for s in args.symbols.split(",") if s.strip()}
    kronos_cfg = KronosConfig(
        model_id=args.kronos_model,
        bar_interval_seconds=args.bar_interval_seconds,
    )
    veto_cfg = FilingVetoConfig(
        model_id=args.nlp_model,
        allow_non_commercial=args.allow_non_commercial,
        intraday_veto_ttl_seconds=args.intraday_veto_ttl_seconds,
    )

    if args.provider == "hf":
        prior_provider: BarClosePriorProvider = KronosHFProvider(kronos_cfg)
        veto_provider: FilingVetoProvider = HFFilingVetoProvider(veto_cfg, fallback_to_rubric=True)
    else:
        prior_provider = StubKronosPriorProvider(kronos_cfg)
        veto_provider = RubricFilingVetoProvider(veto_cfg)

    overlay_store: OverlayStore | None = None
    if not args.dry_run:
        overlay_store = OverlayStore(RedisStateStore(args.redis_url))

    stop_requested = False

    def _handle_stop(signum: int, _frame: Any) -> None:
        nonlocal stop_requested
        logger.info("Received signal %s; stopping worker loop cleanly.", signum)
        stop_requested = True

    signal.signal(signal.SIGINT, _handle_stop)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _handle_stop)

    while True:
        as_of_ts = parse_strict_utc_timestamp(args.as_of_ts) if args.as_of_ts else datetime.now(timezone.utc)
        bars_by_symbol = _load_bars_json(args.bars_json, allowed_symbols) if args.bars_json else {}
        filings = _load_filings_json(args.filings_json, allowed_symbols) if args.filings_json else []
        summary = _run_pass(
            prior_provider=prior_provider,
            veto_provider=veto_provider,
            overlay_store=overlay_store,
            bars_by_symbol=bars_by_symbol,
            filings=filings,
            as_of_ts=as_of_ts,
            bar_interval_seconds=args.bar_interval_seconds,
            intraday_veto_ttl_seconds=args.intraday_veto_ttl_seconds,
            dry_run=args.dry_run,
        )
        print(json.dumps(summary, indent=2))
        if args.once or stop_requested:
            return 0
        time.sleep(max(1.0, float(args.interval_seconds)))


if __name__ == "__main__":
    raise SystemExit(main())
